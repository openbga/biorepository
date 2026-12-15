"""Record the first receipt of a delivery and its evidence, and link the specimens it brought.

Both run in one transaction with their attributed audit event. Specimen links are written
inside the registration's or import commit's transaction (specimens.arrivals), which has
already taken the storage gate; the shipment row is locked after it.
"""

from django.core.exceptions import ValidationError
from django.db import connection, transaction

from accounts.roles import has_role, require_role
from core.attachments import store_attachment
from core.audit import record_event
from specimens.models import ImportBatch

from .incoming_models import (
    IncomingReceipt,
    IncomingReceiptAttachment,
    IncomingShipment,
    IncomingShipmentSpecimen,
)
from .models import Institution
from .services import OPERATE_ROLES, _moment, _text, _whole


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
