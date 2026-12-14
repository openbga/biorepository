"""Incoming shipment identity and the immutable facts observed on arrival."""

from django.db import models
from django.db.models import Q
from django.utils import timezone

from .models import NO_PARTICIPANT_TEXT, ShipmentReceipt, _actor, _choices

ARRIVAL_CONDITIONS = tuple(
    (value, label)
    for value, label in ShipmentReceipt.Condition.choices
    if value != ShipmentReceipt.Condition.LOST
)


class IncomingReceipt(models.Model):
    institution = models.ForeignKey("distribution.Institution", on_delete=models.PROTECT)
    sender_reference = models.CharField(
        "Sender's reference", max_length=160, help_text=NO_PARTICIPANT_TEXT
    )
    received_at = models.DateTimeField(db_index=True)
    received_by_name = models.CharField("Received by", max_length=160)
    courier = models.CharField(max_length=80, blank=True, help_text=NO_PARTICIPANT_TEXT)
    tracking = models.CharField(
        "Tracking number", max_length=80, blank=True, help_text=NO_PARTICIPANT_TEXT
    )
    packages_expected = models.PositiveIntegerField()
    packages_received = models.PositiveIntegerField()
    specimens_expected = models.PositiveIntegerField()
    specimens_received = models.PositiveIntegerField()
    package_condition = models.CharField(max_length=12, choices=ARRIVAL_CONDITIONS)
    container_condition = models.CharField(max_length=12, choices=ARRIVAL_CONDITIONS)
    refrigerant_on_arrival = models.CharField(
        max_length=16, choices=ShipmentReceipt.Refrigerant.choices
    )
    temperature_note = models.CharField(
        "Temperature or logger note", max_length=160, blank=True, help_text=NO_PARTICIPANT_TEXT
    )
    recorded_by = _actor()
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(sender_reference="") & ~Q(received_by_name=""),
                name="dist_incoming_receipt_required_text",
            ),
            *(
                _choices(field, dict(ARRIVAL_CONDITIONS), f"dist_incoming_{field}")
                for field in ("package_condition", "container_condition")
            ),
            _choices(
                "refrigerant_on_arrival",
                ShipmentReceipt.Refrigerant.values,
                "dist_incoming_refrigerant_on_arrival",
            ),
        ]


class IncomingShipment(models.Model):
    """Stable identity for links to a delivery and for its field-level audit history.

    Undeletable but not frozen: status changes and corrections (a new receipt) update this row.
    """

    class Status(models.TextChoices):
        OPEN = "open", "Open"

    receipt = models.OneToOneField(IncomingReceipt, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)

    class Meta:
        constraints = [_choices("status", ["open"], "dist_incoming_shipment_status")]

    @property
    def number(self):
        return f"IN-{self.pk:06d}"


class IncomingReceiptAttachment(models.Model):
    receipt = models.ForeignKey(
        IncomingReceipt, on_delete=models.PROTECT, related_name="attachment_links"
    )
    attachment = models.ForeignKey("core.Attachment", on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "attachment"], name="dist_incoming_receipt_attachment_once"
            )
        ]
