"""Record the first receipt of a delivery and its evidence in one transaction."""

from django.core.exceptions import ValidationError
from django.db import connection, transaction

from accounts.roles import require_role
from core.attachments import store_attachment
from core.audit import record_event

from .incoming_models import IncomingReceipt, IncomingReceiptAttachment, IncomingShipment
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
