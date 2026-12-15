"""Group ordinary container moves under one storage lock, including partial returns."""

from dataclasses import dataclass
from datetime import UTC
from uuid import UUID

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event

from . import services
from .models import LayoutNode, StorageUnit, Transfer, TransferItem, TransferReturn
from .recipes import MAX_TOP_LEVEL_SLOT

MAX_TRANSFER = 200


@dataclass(frozen=True)
class Placement:
    node_id: UUID
    revision: int
    slot: int


def top_level(unit):
    return LayoutNode.objects.filter(unit=unit, is_active=True, parent__isnull=True).order_by(
        "slot"
    )


def pending_items(transfer):
    return (
        transfer.items.filter(returned__isnull=True)
        .select_related("move__node")
        .order_by("move__node__code")
    )


def proposed_slots(nodes, occupied, originals=None):
    """Reserve all free preferred slots first. A displaced rack cannot take a later rack's slot.
    A blocked return needs an explicit choice instead of silently changing the original slot.
    """
    if originals is not None:
        return {n.pk: originals[n.pk] if originals[n.pk] not in occupied else None for n in nodes}
    held = set(occupied) | {node.slot for node in nodes}
    available = (slot for slot in range(1, MAX_TOP_LEVEL_SLOT + 1) if slot not in held)
    return {
        node.pk: node.slot if node.slot not in occupied else next(available, None) for node in nodes
    }


@services.operation()
def transfer_contents(
    *,
    actor,
    source_id,
    destination_id,
    placements,
    expected_gate_revision,
    occurred_at,
    reason,
    return_of=None,
):
    """Move up to 200 top-level containers. Every return refers to an original move."""
    require_role(actor, *services.OPERATE_ROLES)
    reason = services.need_reason(reason)
    if not 1 <= len(placements) <= MAX_TRANSFER:
        raise ValidationError(f"Choose 1 to {MAX_TRANSFER} racks or shelves.", code="invalid")
    gate = services.lock_gate()
    if gate.revision != expected_gate_revision:
        raise ValidationError(
            "Storage changed. Reopen the transfer and check the contents and slots again.",
            code="stale_revision",
        )
    source_id, destination_id = services._id(source_id), services._id(destination_id)
    units = StorageUnit.objects.filter(is_active=True, pk__in=[source_id, destination_id]).in_bulk()
    if len(units) != 2:
        raise ValidationError("Choose two different active storage units.", code="invalid")
    nodes = top_level(units[source_id]).in_bulk([p.node_id for p in placements])
    if len(nodes) != len(placements):
        raise ValidationError(
            "Choose each active top-level rack or shelf of the source once.", code="invalid"
        )
    if return_of is not None:
        transfer = Transfer.objects.filter(
            pk=return_of, source_id=destination_id, destination_id=source_id
        ).first()
        if transfer is None:
            raise ValidationError("Return to the original storage unit.", code="invalid")
        pending = {item.move.node_id: item for item in pending_items(transfer)}
    else:
        services._occurred(occurred_at, now=timezone.now())
        transfer = Transfer.objects.create(
            source_id=source_id,
            destination_id=destination_id,
            actor=actor,
            occurred_at=occurred_at,
            reason=reason,
        )
    moves = {}
    for placement in placements:
        node = nodes[placement.node_id]
        if return_of is not None and node.pk not in pending:
            raise ValidationError(
                f"{node.code} has no outstanding move on this transfer.", code="invalid_transition"
            )
        try:
            # Gate revision rises once inside this operation. Nested moves use the locked
            # value, after the original form revision was checked above.
            move = services.move_container(
                actor=actor,
                kind="node",
                object_id=node.pk,
                expected_revision=placement.revision,
                expected_gate_revision=gate.revision,
                target_kind="unit",
                target_id=destination_id,
                target_slot=placement.slot,
                occurred_at=occurred_at,
                reason=reason,
            )
        except ValidationError as exc:
            errors = (
                (e for fields in exc.error_dict.values() for e in fields)
                if hasattr(exc, "error_dict")
                else iter(exc.error_list)
            )
            raise ValidationError(
                [
                    ValidationError(f"{node.code} · {error.messages[0]}", code=error.code)
                    for error in errors
                ]
            ) from exc
        if return_of is None:
            TransferItem.objects.create(transfer=transfer, move=move)
        else:
            TransferReturn.objects.create(item=pending[node.pk], move=move)
        moves[node.code] = str(move.pk)
    record_event(
        actor=actor,
        action="storage.transfer_recorded" if return_of is None else "storage.transfer_returned",
        obj=transfer,
        after={
            "from": units[source_id].code,
            "to": units[destination_id].code,
            "occurred_at": occurred_at.astimezone(UTC).isoformat(),
            "moves": moves,
        },
        reason=reason,
    )
    return transfer
