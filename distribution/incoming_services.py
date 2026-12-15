"""Record the first receipt of a delivery and its evidence, link the specimens it brought,
verify it against the sender's manifest, record and resolve discrepancies, and close it.

Each runs in one transaction with its attributed audit event. Specimen links are written
inside the registration's or import commit's transaction (specimens.arrivals), which has
already taken the storage gate; the shipment row is locked after it.
"""

from django.core.exceptions import ValidationError
from django.db import connection, transaction

from accounts.roles import has_role, require_role
from core.attachments import store_attachment
from core.audit import record_event
from specimens.models import ImportBatch, Specimen

from .incoming_models import (
    IncomingDiscrepancy,
    IncomingDiscrepancyResolution,
    IncomingReceipt,
    IncomingReceiptAttachment,
    IncomingShipment,
    IncomingShipmentSpecimen,
    IncomingVerification,
)
from .models import Institution
from .services import OPERATE_ROLES, TEXT_LIMIT, _moment, _text, _whole


@transaction.atomic
def record_incoming_shipment(
    *,
    actor,
    institution,
    sender_reference,
    received_at,
    received_by_name,
    packages_expected,
    packages_received,
    specimens_expected,
    specimens_received,
    package_condition,
    container_condition,
    refrigerant_on_arrival,
    courier="",
    tracking="",
    temperature_note="",
    attachments=(),
):
    require_role(actor, *OPERATE_ROLES)
    # Recheck under the same row lock used by institution catalogue changes.
    sender = (
        Institution.objects.select_for_update().filter(pk=institution.pk, is_active=True).first()
    )
    if sender is None:
        raise ValidationError({"institution": "Choose an active sending institution."})

    received_at = _moment(received_at, "received_at", label="when it was received")
    maximum = connection.ops.integer_field_range("PositiveIntegerField")[1]
    counts = {
        "packages_expected": packages_expected,
        "packages_received": packages_received,
        "specimens_expected": specimens_expected,
        "specimens_received": specimens_received,
    }
    facts = {
        "sender_reference": _text(sender_reference, "sender_reference", 160, required=True),
        "received_by_name": _text(received_by_name, "received_by_name", 160, required=True),
        "courier": _text(courier, "courier", 80),
        "tracking": _text(tracking, "tracking", 80),
        "package_condition": package_condition,
        "container_condition": container_condition,
        "refrigerant_on_arrival": refrigerant_on_arrival,
        "temperature_note": _text(temperature_note, "temperature_note", 160),
        **{
            name: _whole(count, name, low=0, high=maximum, label="the count")
            for name, count in counts.items()
        },
    }

    receipt = IncomingReceipt(
        institution=sender, recorded_by=actor, received_at=received_at, **facts
    )
    receipt.full_clean(exclude=["institution", "recorded_by"])
    receipt.save()
    shipment = IncomingShipment.objects.create(receipt=receipt)
    files = []
    for upload in attachments:
        attachment = store_attachment(upload, actor=actor, field="attachments")
        IncomingReceiptAttachment.objects.create(receipt=receipt, attachment=attachment)
        files.append(
            {"id": str(attachment.pk), "name": attachment.name, "sha256": attachment.sha256}
        )

    record_event(
        actor=actor,
        action="distribution.incoming_shipment_recorded",
        obj=shipment,
        after={
            "status": shipment.status,
            "institution": str(sender),
            "institution_id": str(sender.pk),
            "received_at": receipt.received_at.isoformat(),
            **facts,
            "attachments": files,
        },
    )
    return shipment


FIELD = "incoming_shipment"  # specimens.arrivals.FIELD
OPEN_CHOICES = 200  # open shipments offered at once; older ones are rarely still open


def shipment_label(shipment):
    receipt = shipment.receipt
    return f"{shipment.number} · {receipt.institution.name} · {receipt.sender_reference}"


def open_shipment_choices(user):
    """The open incoming shipments an operating role may name, newest arrival first."""
    if not has_role(user, *OPERATE_ROLES):
        return []
    shipments = (
        IncomingShipment.objects.filter(status=IncomingShipment.Status.OPEN)
        .select_related("receipt__institution")
        .order_by("-receipt__received_at", "-pk")[:OPEN_CHOICES]
    )
    return [(str(shipment.pk), shipment_label(shipment)) for shipment in shipments]


def link_specimens(actor, shipment_id, specimens, *, import_batch_id=None):
    """Link newly registered specimens to the open shipment they arrived in; its number.

    Only inside the registration's transaction, so a refused shipment or a failed registration
    leaves neither the specimens nor the links.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Link specimens inside their registration's transaction.")
    require_role(actor, *OPERATE_ROLES)
    try:
        pk = int(shipment_id)
    except TypeError, ValueError:
        pk = None
    if pk is not None and not 0 < pk < 2**63:
        pk = None
    shipment = (
        IncomingShipment.objects.select_for_update(of=("self",))
        .select_related("receipt")
        .filter(pk=pk)
        .first()
        if pk
        else None
    )
    if shipment is None:
        raise ValidationError({FIELD: "Choose an incoming shipment that exists."})
    if shipment.status != IncomingShipment.Status.OPEN:
        raise ValidationError(
            {
                FIELD: f"{shipment.number} is {shipment.get_status_display().lower()}. "
                "Name an open incoming shipment, or leave it empty."
            }
        )
    specimens = list(specimens)
    if not specimens:
        return shipment.number
    before = shipment.specimen_links.count()
    IncomingShipmentSpecimen.objects.bulk_create(
        [
            IncomingShipmentSpecimen(
                shipment=shipment,
                specimen_id=specimen.pk,
                import_batch_id=import_batch_id,
                linked_by=actor,
            )
            for specimen in specimens
        ]
    )
    record_event(
        actor=actor,
        action="distribution.incoming_specimens_linked",
        obj=shipment,
        before={"specimens_registered": before},
        after={
            "specimens_registered": before + len(specimens),
            "specimens": [specimen.accession for specimen in specimens],
            **(
                {"import": ImportBatch.objects.get(pk=import_batch_id).name}
                if import_batch_id
                else {}
            ),
        },
    )
    return shipment.number


# --- verification, discrepancies and close -------------------------------------------------
#
# Each takes the shipment row lock link_specimens takes (after no other lock), rechecks that the
# shipment is open, writes its append-only row and records the attributed audit event on the
# shipment, all in one transaction. Nothing here changes a specimen, places a hold or judges the
# material: staff record what they found and decide what to do.

CLOSE_BLOCKERS_NAMED = 5  # unresolved discrepancies named in a refusal; the rest are counted


def _lock(shipment_id):
    shipment = (
        IncomingShipment.objects.select_for_update(of=("self",))
        .select_related("receipt")
        .filter(pk=shipment_id)
        .first()
    )
    if shipment is None:
        raise IncomingShipment.DoesNotExist
    return shipment


def _require_open(shipment, action):
    if shipment.status != IncomingShipment.Status.OPEN:
        raise ValidationError(
            f"{shipment.number} is {shipment.get_status_display().lower()}. "
            f"You can {action} only while it is open.",
            code="invalid_transition",
        )


def current_verification(shipment):
    """The verification of the shipment's current receipt, or None."""
    return (
        shipment.verifications.filter(receipt_id=shipment.receipt_id)
        .select_related("verified_by")
        .first()
    )


def registered_specimens(shipment):
    """The specimens registered from the shipment, for naming one in a discrepancy."""
    return Specimen.objects.filter(pk__in=shipment.specimen_links.values("specimen_id")).order_by(
        "accession"
    )


def discrepancy_subject(discrepancy):
    """What a discrepancy is about: the sender's reference, the registered specimen, or both."""
    parts = [discrepancy.sender_reference]
    if discrepancy.specimen_id:
        parts.append(discrepancy.specimen.accession)
    return " · ".join(part for part in parts if part)


def discrepancy_title(discrepancy):
    return (
        f"{discrepancy.label} ({discrepancy.get_kind_display()} · "
        f"{discrepancy_subject(discrepancy)})"
    )


def close_blockers(shipment):
    """Why the shipment cannot close now, as sentences; empty when it can."""
    blockers = []
    if current_verification(shipment) is None:
        blockers.append("Record the verification first.")
    unresolved = list(
        shipment.discrepancies.filter(resolution__isnull=True).select_related("specimen")
    )
    if unresolved:
        named = ", ".join(discrepancy_title(d) for d in unresolved[:CLOSE_BLOCKERS_NAMED])
        more = len(unresolved) - CLOSE_BLOCKERS_NAMED
        rest = f" and {more} more" if more > 0 else ""
        noun = "discrepancy" if len(unresolved) == 1 else "discrepancies"
        blockers.append(f"Resolve {len(unresolved)} {noun} first: {named}{rest}.")
    return blockers


@transaction.atomic
def record_verification(*, actor, shipment_id, verified_at, note=""):
    """Record that staff checked the containers and labels against the sender's manifest."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "record its verification")
    if current_verification(shipment) is not None:
        raise ValidationError(
            f"The verification of {shipment.number} is already recorded.",
            code="invalid_transition",
        )
    verified_at = _moment(
        verified_at, "verified_at", label="when it was verified", floor=shipment.receipt.received_at
    )
    verification = IncomingVerification.objects.create(
        shipment=shipment,
        receipt=shipment.receipt,
        verified_at=verified_at,
        note=_text(note, "note", 500),
        verified_by=actor,
    )
    record_event(
        actor=actor,
        action="distribution.incoming_verification_recorded",
        obj=shipment,
        after={
            "verified_at": verification.verified_at.isoformat(),
            **({"verification_note": verification.note} if verification.note else {}),
        },
    )
    return verification


@transaction.atomic
def record_discrepancy(*, actor, shipment_id, kind, note, sender_reference="", specimen=None):
    """Record one difference from the sender's manifest. It changes no specimen or hold."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "record a discrepancy")
    if kind not in IncomingDiscrepancy.Kind.values:
        raise ValidationError({"kind": "Choose the kind of discrepancy."})
    reference = _text(sender_reference, "sender_reference", 160)
    specimen_id = getattr(specimen, "pk", specimen)
    if specimen_id is not None:
        specimen = registered_specimens(shipment).filter(pk=specimen_id).first()
        if specimen is None:
            raise ValidationError(
                {"specimen": f"Choose a specimen registered from {shipment.number}."}
            )
    if not reference and specimen is None:
        raise ValidationError(
            "Enter the sender's specimen reference or choose the registered specimen.",
            code="no_subject",
        )
    note = _text(note, "note", 500, required=True, label="a note describing the difference")
    sequence = shipment.discrepancies.count() + 1  # under the shipment lock
    discrepancy = IncomingDiscrepancy.objects.create(
        shipment=shipment,
        receipt=shipment.receipt,
        sequence=sequence,
        kind=kind,
        sender_reference=reference,
        specimen=specimen,
        note=note,
        recorded_by=actor,
    )
    record_event(
        actor=actor,
        action="distribution.incoming_discrepancy_recorded",
        obj=shipment,
        after={
            "discrepancy": discrepancy.label,
            "discrepancy_kind": kind,
            **({"discrepancy_reference": reference} if reference else {}),
            **({"discrepancy_specimen": specimen.accession} if specimen else {}),
            "discrepancy_note": note,
        },
    )
    return discrepancy


@transaction.atomic
def resolve_discrepancy(*, actor, shipment_id, discrepancy_id, reason):
    """Record how a discrepancy was resolved, with the reason."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    discrepancy = (
        shipment.discrepancies.select_related("specimen").filter(pk=discrepancy_id).first()
    )
    if discrepancy is None:
        raise IncomingDiscrepancy.DoesNotExist
    _require_open(shipment, "resolve a discrepancy")
    if IncomingDiscrepancyResolution.objects.filter(discrepancy=discrepancy).exists():
        raise ValidationError(
            f"{discrepancy.label} is already resolved.", code="invalid_transition"
        )
    reason = _text(reason, "reason", TEXT_LIMIT, required=True, label="the reason")
    resolution = IncomingDiscrepancyResolution.objects.create(
        discrepancy=discrepancy, reason=reason, resolved_by=actor
    )
    record_event(
        actor=actor,
        action="distribution.incoming_discrepancy_resolved",
        obj=shipment,
        after={"discrepancy": discrepancy_title(discrepancy)},
        reason=reason,
    )
    return resolution


@transaction.atomic
def close_incoming_shipment(*, actor, shipment_id):
    """Close an open shipment once its verification is recorded and every discrepancy resolved.

    The row lock is the one link_specimens takes, so a registration naming the shipment either
    commits first (and is counted here) or waits and then finds it closed.
    """
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "close it")
    blockers = close_blockers(shipment)
    if blockers:
        raise ValidationError(
            f"{shipment.number} cannot close yet. " + " ".join(blockers), code="not_ready"
        )
    shipment.status = IncomingShipment.Status.CLOSED
    shipment.save(update_fields=["status"])
    record_event(
        actor=actor,
        action="distribution.incoming_shipment_closed",
        obj=shipment,
        before={"status": IncomingShipment.Status.OPEN},
        after={
            "status": shipment.status,
            "specimens_registered": shipment.specimen_links.count(),
            "discrepancies_resolved": shipment.discrepancies.count(),
        },
    )
    return shipment
