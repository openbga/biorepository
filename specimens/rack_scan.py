"""Preview and apply a normalized scanner CSV without retaining the upload."""

import hashlib
from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event
from storage import services as storage
from storage.models import Box, MoveMember
from storage.queries import locations
from storage.scanner_csv import MAX_UPLOAD_BYTES, parse_scan

from . import services
from .models import Specimen, SpecimenIdentifier
from .queries import normalize_accession

STORE = "Store"
CHECK_IN = "Check in"
RECORDED = "Already recorded here"
EMPTY = "Empty"
CHANGES = {STORE, CHECK_IN}


@dataclass(frozen=True)
class ScanRow:
    number: int
    label: str
    code: str
    specimen: Specimen | None
    outcome: str
    detail: str
    revision: list

    @property
    def checking_in(self):
        return self.outcome == CHECK_IN


def _matches(codes):
    accessions = {
        specimen.accession: specimen
        for specimen in Specimen.objects.filter(
            accession__in={normalize_accession(code) for code in codes}
        ).select_related("occupancy")
    }
    alternatives = defaultdict(dict)
    unresolved = {code for code in codes if normalize_accession(code) not in accessions}
    for identifier in SpecimenIdentifier.objects.filter(
        value__in=unresolved, unique_values=True, ended__isnull=True
    ).select_related("specimen__occupancy"):
        alternatives[identifier.value][identifier.specimen_id] = identifier.specimen
    return {
        code: [accessions[normalize_accession(code)]]
        if normalize_accession(code) in accessions
        else list(alternatives[code].values())
        for code in codes
    }


def _outcome(position, holder, code, matches, paths, moved):
    if not code:
        return ("Recorded specimen missing", "") if holder else (EMPTY, "")
    if len(matches) > 1:
        return "Ambiguous code", "More than one specimen has this code."
    if not matches:
        return "Unknown code", ""
    specimen = matches[0]
    if specimen.occupancy.position_id == position.pk:
        return RECORDED, ""
    if specimen.occupancy.position_id:
        return "Recorded elsewhere", paths[specimen.occupancy_id]["display"]
    if holder:
        return "Position occupied", ""
    if position.blocked:
        return "Position blocked", position.block_reason
    try:
        if specimen.open_checkout_id:
            services.require_in_custody(specimen)
            return CHECK_IN, ""
        services.require_placement_eligible(specimen)
    except ValidationError as exc:
        return "Not eligible", " ".join(exc.messages)
    if specimen.occupancy_id in moved:
        return "Not eligible", "This specimen has a previous storage movement. Review its history."
    return STORE, ""


def _rows(actor, positions, observations):
    matches = _matches({code for _, code in observations if code})
    found = {s.pk: s for candidates in matches.values() for s in candidates}
    paths = locations(
        actor=actor,
        occupancy_ids=[s.occupancy_id for s in found.values() if s.occupancy.position_id],
    )
    moved = set(
        MoveMember.objects.filter(
            occupancy_id__in=[
                s.occupancy_id
                for s in found.values()
                if not s.occupancy.position_id and not s.open_checkout_id
            ]
        )
        .values_list("occupancy_id", flat=True)
        .distinct()
    )
    rows, seen = [], {}
    for number, (label, code) in enumerate(observations, start=2):
        position = positions[label]
        holder = getattr(position, "occupancy", None)
        candidates = matches.get(code, [])
        specimen = candidates[0] if len(candidates) == 1 else None
        if specimen and specimen.pk in seen:
            raise ValidationError(
                f"Row {number}: {specimen.accession} also matches row {seen[specimen.pk]}."
            )
        if specimen:
            seen[specimen.pk] = number
        outcome, detail = _outcome(position, holder, code, candidates, paths, moved)
        revision = [
            str(position.pk),
            position.revision,
            str(holder.pk) if holder else None,
            sorted([str(s.pk), s.revision, s.occupancy.revision] for s in candidates),
            outcome,
            detail,
        ]
        rows.append(ScanRow(number, label, code, specimen, outcome, detail, revision))
    return rows


def _box(box_id):
    box = Box.objects.get(pk=box_id)
    if not box.is_active:
        raise ValidationError(f"Box {box.code} is retired.")
    return box


def _positions(box):
    return {p.label: p for p in box.positions.select_related("occupancy")}


@storage.operation()
def preview(*, actor, box_id, upload):
    require_role(actor, *services.OPERATE_ROLES)
    content = upload.read(MAX_UPLOAD_BYTES + 1)
    filename = upload.name
    if not filename or not filename.isprintable() or len(filename) > 255:
        raise ValidationError("Use a file name of at most 255 printable characters.")
    storage.lock_gate()
    box = _box(box_id)
    positions = _positions(box)
    observations = list(parse_scan(content, box_code=box.code, labels=positions).items())
    rows = _rows(actor, positions, observations)
    count = sum(row.outcome in CHANGES for row in rows)
    if count > services.MAX_BATCH:
        raise ValidationError(
            f"This scan would change {count} specimens. At most {services.MAX_BATCH} can change."
        )
    return rows, {
        "box_revision": box.revision,
        "box_path": storage.container_location(box),
        "previewed_at": timezone.now().isoformat(),
        "file_name": filename,
        "sha256": hashlib.sha256(content).hexdigest(),
        "observations": observations,
        "revisions": [row.revision for row in rows],
    }


def _review_locked(actor, box_id, review):
    box = _box(box_id)
    if (
        box.revision != review["box_revision"]
        or storage.container_location(box) != review["box_path"]
    ):
        raise ValidationError(f"Box {box.code} changed. Upload the scan again and review it.")
    positions = _positions(box)
    observations = review["observations"]
    if set(positions) != {label for label, _ in observations}:
        raise ValidationError(f"The grid of box {box.code} changed. Upload the scan again.")
    rows = _rows(actor, positions, observations)
    for row, before in zip(rows, review["revisions"], strict=True):
        if before != row.revision:
            specimen = f" ({row.specimen.accession})" if row.specimen else ""
            raise ValidationError(
                f"Row {row.number}, position {row.label}{specimen}, changed since the preview. "
                "Upload the scan again and review it."
            )
    # Compare movements as well as current claims. A claim that was taken and released
    # after preview leaves the same current position state.
    moves = MoveMember.objects.filter(event__recorded_at__gte=review["previewed_at"]).filter(
        Q(from_position__box=box) | Q(to_position__box=box)
    )
    for source, target in moves.order_by("event__recorded_at", "pk").values_list(
        "from_position_id", "to_position_id"
    )[:1]:
        for row in rows:
            if positions[row.label].pk in (source, target):
                raise ValidationError(
                    f"Row {row.number}, position {row.label}, had a recorded move since the "
                    "preview. Upload the scan again and review it."
                )
    return box, positions, rows


@storage.operation()
def reviewed_rows(*, actor, box_id, review):
    require_role(actor, *services.OPERATE_ROLES)
    storage.lock_gate()
    return _review_locked(actor, box_id, review)[2]


@storage.operation()
def save(*, actor, box_id, review, recipient_id, thaw_answers):
    require_role(actor, *services.OPERATE_ROLES)
    storage.lock_gate()
    box, positions, rows = _review_locked(actor, box_id, review)
    store, check_in = [], []
    reason = f"Scanner CSV {review['file_name']}"
    for row in rows:
        if row.outcome not in CHANGES:
            continue
        specimen = row.specimen
        fields = {
            "specimen_id": specimen.pk,
            "expected_revision": specimen.revision,
            "expected_occupancy_revision": specimen.occupancy.revision,
            "position_id": positions[row.label].pk,
            "reason": f"{reason}, row {row.number}.",
        }
        if row.checking_in:
            if row.number not in thaw_answers:
                raise ValidationError(
                    f"Row {row.number}: give a thaw answer for {specimen.accession}."
                )
            check_in.append(services.CheckInRow(**fields, thaw_observed=thaw_answers[row.number]))
        else:
            store.append(services.StoreRow(**fields))
    count = len(store) + len(check_in)
    if not 0 < count <= services.MAX_BATCH:
        raise ValidationError(f"Choose a scan with 1 to {services.MAX_BATCH} changes.")
    common = {"actor": actor, "box_id": box.pk, "occurred_at": timezone.now(), "reason": reason}
    if store:
        services.store_specimens(rows=store, **common)
    if check_in:
        services.check_in_specimens(rows=check_in, recipient_id=recipient_id, **common)
    record_event(
        actor=actor,
        action="specimens.rack_scan_applied",
        obj=box,
        after={
            "file_name": review["file_name"],
            "sha256": review["sha256"],
            "row_count": len(rows),
            "stored": len(store),
            "checked_in": len(check_in),
        },
        reason=reason,
    )
    return len(store), len(check_in)
