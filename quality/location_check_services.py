"""Random location checks: draw a sample of stored specimens and freeze where each should be.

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
"""

import hashlib
import random
import uuid
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event
from specimens.models import Specimen
from storage import queries as storage_queries
from storage import services as storage
from storage.models import Occupancy, Position, StorageUnit

from .models import MAX_LOCATION_CHECK_SPECIMENS, LocationCheck, LocationCheckFinalization
from .services import text

READ_ROLES = storage.READ_ROLES
OPERATE_ROLES = storage.OPERATE_ROLES
METHOD = "SystemRandom.sample over specimen ids, ascending"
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
    """Expected location of each sampled specimen, with the revisions a later recheck can
    compare (specimen storage key, position and box), sorted by location."""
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
