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
    """One version of what was observed on arrival. Append-only (UPDATE and DELETE refused).

    The first version is recorded with the shipment. A manager's correction adds the next version
    with a reason; it supersedes the one before, which stays with its verification. The shipment
    points to its current version.
    """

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
    version = models.PositiveIntegerField(default=1, db_default=1)
    supersedes = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        related_name="superseded_by",
        null=True,
        blank=True,
        help_text="The version this correction replaced; empty for the first version.",
    )
    reason = models.TextField(
        "Reason for the correction",
        blank=True,
        default="",
        db_default="",
        help_text="Empty for the first version.",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(sender_reference="") & ~Q(received_by_name=""),
                name="dist_incoming_receipt_required_text",
            ),
            models.CheckConstraint(
                condition=Q(version=1, supersedes__isnull=True, reason="")
                | Q(version__gte=2, supersedes__isnull=False, reason__regex=r"\S"),
                name="dist_incoming_receipt_version",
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
        CLOSED = "closed", "Closed"

    receipt = models.OneToOneField(IncomingReceipt, on_delete=models.PROTECT)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)

    class Meta:
        constraints = [_choices("status", ["open", "closed"], "dist_incoming_shipment_status")]

    @property
    def number(self):
        return f"IN-{self.pk:06d}"

    @property
    def status_tone(self):
        return "progress" if self.status == self.Status.OPEN else "neutral"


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


class IncomingShipmentSpecimen(models.Model):
    """A specimen registered from an incoming shipment, by hand or by an import commit.

    Written in the registration's transaction (specimens.arrivals) and never changed. A specimen
    arrives in at most one shipment.
    """

    shipment = models.ForeignKey(
        IncomingShipment, on_delete=models.PROTECT, related_name="specimen_links"
    )
    specimen = models.OneToOneField(
        "specimens.Specimen", on_delete=models.PROTECT, related_name="+"
    )
    import_batch = models.ForeignKey(
        "specimens.ImportBatch",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        help_text="The import whose commit registered it; empty for a registration by hand.",
    )
    linked_by = _actor()
    linked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["linked_at", "id"]


class IncomingVerification(models.Model):
    """Staff checked the containers and specimen labels against the sender's manifest.

    Append-only. It verifies one receipt version (a correction adds a new receipt to verify), so
    a shipment closes only once its current receipt is verified. A correction that changes
    nothing staff verified carries the verification to the new version (`carried_from`).
    """

    shipment = models.ForeignKey(
        IncomingShipment, on_delete=models.PROTECT, related_name="verifications"
    )
    receipt = models.ForeignKey(IncomingReceipt, on_delete=models.PROTECT, related_name="+")
    verified_at = models.DateTimeField()
    note = models.CharField(max_length=500, blank=True, help_text=NO_PARTICIPANT_TEXT)
    verified_by = _actor()
    recorded_at = models.DateTimeField(default=timezone.now)
    carried_from = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        help_text="The earlier version's verification, carried to a correction that changed "
        "nothing staff verified; empty for a verification staff recorded.",
    )

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["receipt"], name="dist_incoming_verification_once")
        ]


class IncomingDiscrepancy(models.Model):
    """A difference between the delivery and the sender's manifest, as staff recorded it.

    Append-only; resolved by an IncomingDiscrepancyResolution. Recording one changes no specimen.
    """

    class Kind(models.TextChoices):
        MISSING = "missing", "Missing"
        NOT_ON_MANIFEST = "not_on_manifest", "Not on the manifest"
        MISMATCH = "mismatch", "Does not match the manifest"
        DAMAGED = "damaged", "Damaged"
        THAWED = "thawed", "Arrived thawed"
        OTHER = "other", "Other"

    shipment = models.ForeignKey(
        IncomingShipment, on_delete=models.PROTECT, related_name="discrepancies"
    )
    receipt = models.ForeignKey(IncomingReceipt, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    sender_reference = models.CharField(
        "Sender's specimen reference", max_length=160, blank=True, help_text=NO_PARTICIPANT_TEXT
    )
    specimen = models.ForeignKey(
        "specimens.Specimen",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        help_text="A specimen registered from this shipment.",
    )
    note = models.CharField(max_length=500, help_text=NO_PARTICIPANT_TEXT)
    recorded_by = _actor()
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["shipment", "sequence"], name="dist_incoming_discrepancy_sequence"
            ),
            _choices(
                "kind",
                ["missing", "not_on_manifest", "mismatch", "damaged", "thawed", "other"],
                "dist_incoming_discrepancy_kind",
            ),
            models.CheckConstraint(
                condition=~Q(sender_reference="") | Q(specimen__isnull=False),
                name="dist_incoming_discrepancy_subject",
            ),
            models.CheckConstraint(condition=~Q(note=""), name="dist_incoming_discrepancy_note"),
        ]

    @property
    def label(self):
        return f"Discrepancy {self.sequence}"


class IncomingDiscrepancyResolution(models.Model):
    """How staff resolved a discrepancy, with the reason. Append-only, at most one each."""

    discrepancy = models.OneToOneField(
        IncomingDiscrepancy, on_delete=models.PROTECT, related_name="resolution"
    )
    reason = models.TextField()
    resolved_by = _actor()
    resolved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="dist_incoming_resolution_reason")
        ]
