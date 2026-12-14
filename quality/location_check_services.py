"""Random location checks: draw a sample of stored specimens and freeze where each should be,
then record what staff found and complete the check.

Records evidence only: nothing here changes specimens, custody or storage.

The draw. Under the storage gate (so no movement commits between reading the pool and freezing
the locations), the pool is every specimen that currently holds a storage position, has no open
check-out and is neither disposed of nor distributed, within the chosen storage units (none
chosen: all storage) and registered on or after the earliest registration date (local midnight
in the repository time zone). The pool's specimen ids are sorted ascending and
`random.SystemRandom().sample` (the operating system's random source, not seedable) picks the
requested number without replacement. Tests pass their own seeded `random.Random` as `rng`; the
pages never do. The check records the scope, the pool size, a SHA-256 digest of the sorted pool
ids and the method name, so a later reader can see which pool the sample came from.

Completion. Under the storage gate, then the check's row lock (the same order as cancelling),
every sampled specimen's expected location is rechecked (`affected_specimens`). A location change
recorded since the draw refuses completion and names the specimens: staff cancel and draw again.
Changes that leave the specimen in place (a hold, a disposal request) do not. All results are
saved together with their audit event, in one transaction.
"""

import hashlib
import random
import uuid
from collections import Counter
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event
from specimens.models import Specimen
from storage import queries as storage_queries
from storage import services as storage
from storage.models import MoveMember, Occupancy, Position, StorageUnit

from .models import MAX_LOCATION_CHECK_SPECIMENS, LocationCheck, LocationCheckFinalization
from .services import TEXT_LIMIT, text

READ_ROLES = storage.READ_ROLES
OPERATE_ROLES = storage.OPERATE_ROLES
METHOD = "SystemRandom.sample over specimen ids, ascending"
RESULTS = {
    "found": "Found at its position, label matches",
    "elsewhere": "Found at another position",
    "not_found": "Not found",
    "label": "Label unreadable or not matching",
}
DISCREPANCIES = ("elsewhere", "not_found", "label")
OBSERVED_LIMIT = 200
_SYSTEM_RANDOM = random.SystemRandom()


def location_checks(*, actor):
    require_role(actor, *READ_ROLES)
    return LocationCheck.objects.select_related("created_by", "finalization__actor")


def get_location_check(*, actor, check_id):
    return location_checks(actor=actor).get(pk=check_id)


def scope_units(*, actor):
    """Storage units a check can be scoped to: the active ones."""
    require_role(actor, *OPERATE_ROLES)
    return StorageUnit.objects.filter(is_active=True).order_by("code")


def _start_of(day):
    return timezone.make_aware(datetime.combine(day, time.min))


def stored_pool(units, registered_from):
    """The specimens a check with this scope draws from (no role check; callers authorize)."""
    rows = Specimen.objects.filter(
        occupancy__position__isnull=False, open_checkout__isnull=True
    ).exclude(status__in=[Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED])
    if units:
        rows = rows.filter(occupancy__position__box__node__unit__in=units)
    if registered_from is not None:
        rows = rows.filter(registered_at__gte=_start_of(registered_from))
    return rows


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError({"requested": "Enter a whole number of specimens."})
    if not 1 <= value <= MAX_LOCATION_CHECK_SPECIMENS:
        raise ValidationError(
            {"requested": f"Choose 1 to {MAX_LOCATION_CHECK_SPECIMENS} specimens."}
        )
    return value


def _units(unit_ids):
    try:
        wanted = {uuid.UUID(str(pk)) for pk in unit_ids}
    except ValueError:
        raise ValidationError({"units": "Choose storage units that exist."}) from None
    units = list(StorageUnit.objects.filter(pk__in=wanted).order_by("code"))
    if len(units) != len(wanted):
        raise ValidationError({"units": "Choose storage units that exist."})
    if any(not unit.is_active for unit in units):
        raise ValidationError({"units": "Choose active storage units."})
    return units


def _scope(units, registered_from):
    return {
        "units": [{"id": str(u.pk), "code": u.code, "name": u.name} for u in units],
        "registered_from": registered_from.isoformat() if registered_from else None,
        "registered_from_at": _start_of(registered_from).isoformat() if registered_from else None,
    }


def _digest(ids):
    return hashlib.sha256("\n".join(str(pk) for pk in ids).encode()).hexdigest()


def location_sort_key(path):
    """Walking order: site, room, unit, rack and shelf slots, box slot and code, position."""
    nodes = tuple((node.get("slot") or 0) for node in path.get("nodes", []))
    box = path.get("box") or {}
    position = path.get("position") or {}
    return (
        path["site"]["code"],
        path["room"]["code"],
        path["unit"]["code"],
        nodes,
        box.get("slot") or 0,
        box.get("code") or "",
        position.get("ordinal") or 0,
    )


def _freeze(actor, specimen_ids):
    """Expected location of each sampled specimen, with the storage key, position and box
    revisions at the draw (kept as evidence; completion does not compare them), sorted by
    location."""
    specimens = list(
        Specimen.objects.filter(pk__in=specimen_ids).only("pk", "accession", "occupancy_id")
    )
    claims = {
        o.pk: o
        for o in Occupancy.objects.filter(pk__in=[s.occupancy_id for s in specimens]).only(
            "pk", "revision", "position_id"
        )
    }
    paths = storage_queries.locations(actor=actor, occupancy_ids=list(claims))
    positions = {
        p.pk: p
        for p in Position.objects.filter(
            pk__in=[c.position_id for c in claims.values()]
        ).select_related("box")
    }
    rows = []
    for specimen in specimens:
        claim = claims[specimen.occupancy_id]
        position = positions[claim.position_id]
        rows.append(
            {
                "specimen_id": str(specimen.pk),
                "accession": specimen.accession,
                "occupancy_id": str(claim.pk),
                "occupancy_revision": claim.revision,
                "position_id": str(position.pk),
                "position_label": position.label,
                "position_revision": position.revision,
                "box_id": str(position.box_id),
                "box_code": position.box.code,
                "box_revision": position.box.revision,
                "location": paths[claim.pk],
            }
        )
    rows.sort(key=lambda row: (location_sort_key(row["location"]), row["accession"]))
    return rows


@storage.operation()
def create_location_check(*, actor, requested, reason, unit_ids=(), registered_from=None, rng=None):
    require_role(actor, *OPERATE_ROLES)
    reason = text(reason)
    requested = _count(requested)
    if registered_from is not None and (
        not isinstance(registered_from, date) or isinstance(registered_from, datetime)
    ):
        raise ValidationError({"registered_from": "Enter a date."})
    storage.lock_gate()
    units = _units(unit_ids)
    pool = list(stored_pool(units, registered_from).order_by("pk").values_list("pk", flat=True))
    if not pool:
        raise ValidationError(
            {"requested": "No specimens are stored in this scope. Widen the scope."},
            code="pool_too_small",
        )
    if len(pool) < requested:
        raise ValidationError(
            {
                "requested": (
                    f"Only {len(pool):,} specimen{'s are' if len(pool) != 1 else ' is'} stored in "
                    f"this scope. Choose at most {len(pool):,} or widen the scope."
                )
            },
            code="pool_too_small",
        )
    sample = (rng or _SYSTEM_RANDOM).sample(pool, requested)
    scope = _scope(units, registered_from)
    check = LocationCheck.objects.create(
        requested=requested,
        pool_size=len(pool),
        pool_digest=_digest(pool),
        method=METHOD,
        scope=scope,
        specimens=_freeze(actor, sample),
        created_at=timezone.now(),
        created_by=actor,
        reason=reason,
    )
    record_event(
        actor=actor,
        action="quality.location_check_created",
        obj=check,
        after={
            "requested": requested,
            "pool_size": len(pool),
            "pool_digest": check.pool_digest,
            "scope": scope,
            "specimens": [row["accession"] for row in check.specimens],
        },
        reason=reason,
    )
    return check


def _open_locked(check_id):
    check = LocationCheck.objects.select_for_update().get(pk=check_id)
    if LocationCheckFinalization.objects.filter(location_check=check).exists():
        raise ValidationError(
            "This location check is already finalized. Start a new check.",
            code="invalid_transition",
        )
    return check


def _place(path):
    """What a person walks to: site, room, unit, rack and shelf slots, box and position, by
    identity, code and slot. Names and temperatures describe a unit and are not compared."""
    if not path:
        return None
    box = path.get("box") or {}
    position = path.get("position") or {}
    return (
        path["site"]["id"],
        path["site"]["code"],
        path["room"]["id"],
        path["room"]["code"],
        path["unit"]["id"],
        path["unit"]["code"],
        tuple((node["id"], node["code"], node.get("slot")) for node in path.get("nodes", [])),
        (box.get("id"), box.get("code"), box.get("slot")),
        (position.get("id"), position.get("label")),
    )


def affected_specimens(*, actor, check):
    """Accessions of the sampled specimens whose expected location a change recorded since the
    draw affects, in the check's location order. Completion calls it under the storage gate.

    A specimen is affected when its storage key no longer holds the frozen position (it was
    relocated, checked out or disposed of), when its current path differs from the frozen one by
    identity, code or slot (its box or a container above it moved), or when any movement of it
    was recorded at or after the draw. Every location change writes a `MoveMember` for the
    storage key, in `storage.services.change_occupancy` or `move_container`, with the server's
    recorded time taken under the storage gate, as the draw's time is. The time a move occurred
    can be backdated, so the last rule is what catches a specimen or box moved away and back.

    The storage key's revision is not compared: holds, disposal requests, custody transfers,
    record corrections and quantity changes raise it too (`storage.services.touch_occupancy`)
    and leave the specimen where it is. Movements of other specimens, including in the same box,
    do not affect the check.
    """
    require_role(actor, *READ_ROLES)
    rows = check.specimens
    claims = {
        str(claim.pk): claim
        for claim in Occupancy.objects.filter(pk__in=[row["occupancy_id"] for row in rows]).only(
            "pk", "position_id"
        )
    }
    paths = {
        str(pk): path
        for pk, path in storage_queries.locations(actor=actor, occupancy_ids=list(claims)).items()
    }
    moved = {
        str(pk)
        for pk in MoveMember.objects.filter(
            occupancy_id__in=list(claims), event__recorded_at__gte=check.created_at
        ).values_list("occupancy_id", flat=True)
    }
    affected = []
    for row in rows:
        claim = claims.get(row["occupancy_id"])
        if (
            claim is None
            or str(claim.position_id) != row["position_id"]
            or row["occupancy_id"] in moved
            or _place(paths.get(row["occupancy_id"])) != _place(row["location"])
        ):
            affected.append(row["accession"])
    return affected


class StaleCheck(ValidationError):
    """Completion refused: storage changed for these sampled specimens since the draw."""

    def __init__(self, affected):
        self.affected = list(affected)
        count = len(self.affected)
        super().__init__(
            f"Storage changed for {count} sampled specimen{'s' if count != 1 else ''} since "
            f"the draw: {', '.join(self.affected)}. Cancel this check and start a new one; its "
            "draw stays on record.",
            code="stale_snapshot",
        )


def _result_text(value, field, limit):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError({field: "Enter text."})
    value = value.strip()
    if len(value) > limit:
        raise ValidationError({field: f"Use at most {limit:,} characters."})
    return value


def _results(check, results):
    """Validate one result for every sampled specimen; rows in the check's location order."""
    expected = [row["specimen_id"] for row in check.specimens]
    if not isinstance(results, dict) or set(results) != set(expected):
        raise ValidationError("Record a result for every sampled specimen exactly once.")
    rows = []
    for row in check.specimens:
        entry = results[row["specimen_id"]]
        if not isinstance(entry, dict):
            raise ValidationError("Record a result for every sampled specimen exactly once.")
        accession = row["accession"]
        result = entry.get("result")
        if result not in RESULTS:
            raise ValidationError(f"Choose what was found for {accession}.")
        observed = _result_text(entry.get("observed_location"), "results", OBSERVED_LIMIT)
        explanation = _result_text(entry.get("explanation"), "results", TEXT_LIMIT)
        if result == "elsewhere" and not observed:
            raise ValidationError(f"Record where {accession} was found.")
        if result != "elsewhere" and observed:
            raise ValidationError(
                f"Clear where {accession} was found, or choose Found at another position."
            )
        if result in DISCREPANCIES and not explanation:
            raise ValidationError(f"Explain the discrepancy for {accession}.")
        rows.append(
            {
                "specimen_id": row["specimen_id"],
                "accession": accession,
                "expected": row["location"]["display"],
                "result": result,
                "observed_location": observed,
                "explanation": explanation,
            }
        )
    return rows


@storage.operation()
def complete_location_check(*, actor, check_id, results, reason):
    """Freeze what staff found for every sampled specimen. Changes no location or stock."""
    require_role(actor, *OPERATE_ROLES)
    reason = text(reason)
    storage.lock_gate()  # gate, then the check: the lock order of cancelling and every move
    check = _open_locked(check_id)
    affected = affected_specimens(actor=actor, check=check)
    if affected:
        raise StaleCheck(affected)
    rows = _results(check, results)
    counts = {key: 0 for key in RESULTS}
    counts.update(Counter(row["result"] for row in rows))
    final = LocationCheckFinalization.objects.create(
        location_check=check,
        outcome="completed",
        actor=actor,
        reason=reason,
        results=rows,
        counts=counts,
    )
    record_event(
        actor=actor,
        action="quality.location_check_completed",
        obj=check,
        after={
            "finalization": final.pk,
            "counts": counts,
            "discrepancies": {
                row["accession"]: row["result"] for row in rows if row["result"] in DISCREPANCIES
            },
        },
        reason=reason,
    )
    return check


def discrepancy_count(counts):
    return sum(counts.get(key, 0) for key in DISCREPANCIES)


@storage.operation()
def cancel_location_check(*, actor, check_id, reason):
    """Close an open check without results; its draw stays as recorded."""
    require_role(actor, *OPERATE_ROLES)
    reason = text(reason)
    storage.lock_gate()  # the same lock order as completing (gate, then the check)
    check = _open_locked(check_id)
    final = LocationCheckFinalization.objects.create(
        location_check=check, outcome="cancelled", actor=actor, reason=reason
    )
    record_event(
        actor=actor,
        action="quality.location_check_cancelled",
        obj=check,
        after={"finalization": final.pk},
        reason=reason,
    )
    return check


def record_list_printed(*, actor, check):
    """Audit one generated check list PDF (generation, not printing, is what is known)."""
    require_role(actor, *READ_ROLES)
    with transaction.atomic():
        record_event(
            actor=actor,
            action="quality.location_check_list_printed",
            obj=check,
            after={"specimens": len(check.specimens), "status": check.status},
            reason="Location check list generated (printing is not recorded)",
        )
