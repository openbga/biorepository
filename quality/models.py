"""Quality evidence. Audit and location check tables are append-only, including their JSON
snapshots."""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

MAX_AUDIT_POSITIONS = 400
MAX_LOCATION_CHECK_SPECIMENS = 200  # the milestone's operational bound per batch


class InventoryAudit(models.Model):
    box = models.ForeignKey(
        "storage.Box", on_delete=models.PROTECT, related_name="inventory_audits"
    )
    box_code = models.CharField(max_length=40)
    box_revision = models.PositiveIntegerField()
    location = models.JSONField()
    positions = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField()
    supersedes = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="follow_up_audits", null=True, blank=True
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [models.CheckConstraint(condition=~Q(reason=""), name="quality_audit_reason")]

    @property
    def number(self):
        return f"AUD-{self.pk:06d}"

    @property
    def status(self):
        try:
            return self.finalization.outcome
        except AuditFinalization.DoesNotExist:
            return "open"

    def __str__(self):
        return self.number


class AuditFinalization(models.Model):
    class Outcome(models.TextChoices):
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    audit = models.OneToOneField(
        InventoryAudit, on_delete=models.PROTECT, related_name="finalization"
    )
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    observations = models.JSONField(default=list)
    counts = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="quality_finalization_reason"),
            models.CheckConstraint(
                condition=Q(outcome__in=["completed", "cancelled"]),
                name="quality_finalization_outcome",
            ),
            models.CheckConstraint(
                condition=Q(outcome="completed") | Q(observations=[], counts={}),
                name="quality_cancellation_no_results",
            ),
        ]


class LocationCheck(models.Model):
    """A random draw of stored specimens with each one's expected location frozen at the draw.

    Append-only, like InventoryAudit. `scope` holds the chosen storage units (empty: all storage)
    and the earliest registration date; `pool_size` and `pool_digest` (SHA-256 of the pool's
    specimen ids in ascending order, one per line) identify the pool the sample came from;
    `method` names how it was drawn. `specimens` lists the sample in location order.
    """

    requested = models.PositiveSmallIntegerField()
    pool_size = models.PositiveIntegerField()
    pool_digest = models.CharField(max_length=64)
    method = models.CharField(max_length=60)
    scope = models.JSONField()
    specimens = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.TextField()

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="quality_location_check_reason"
            ),
            models.CheckConstraint(
                condition=Q(requested__gte=1, requested__lte=MAX_LOCATION_CHECK_SPECIMENS),
                name="quality_location_check_requested",
            ),
            models.CheckConstraint(
                condition=Q(pool_size__gte=models.F("requested")),
                name="quality_location_check_pool",
            ),
            models.CheckConstraint(
                condition=Q(pool_digest__regex=r"^[0-9a-f]{64}$"),
                name="quality_location_check_digest",
            ),
        ]

    @property
    def number(self):
        return f"LCK-{self.pk:06d}"

    @property
    def status(self):
        try:
            return self.finalization.outcome
        except LocationCheckFinalization.DoesNotExist:
            return "open"

    def __str__(self):
        return self.number


class LocationCheckFinalization(models.Model):
    """The one immutable end of a location check. Cancelling keeps the draw and records no
    results; `results` and `counts` stay empty unless the outcome is completed."""

    class Outcome(models.TextChoices):
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    location_check = models.OneToOneField(
        LocationCheck, on_delete=models.PROTECT, related_name="finalization"
    )
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    results = models.JSONField(default=list)
    counts = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="quality_location_final_reason"
            ),
            models.CheckConstraint(
                condition=Q(outcome__in=["completed", "cancelled"]),
                name="quality_location_final_outcome",
            ),
            models.CheckConstraint(
                condition=Q(outcome="completed") | Q(results=[], counts={}),
                name="quality_location_cancel_no_results",
            ),
        ]


class Deviation(models.Model):
    """A retained quality report; all changes have an immutable revision event."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        AWAITING_REVIEW = "awaiting_review", "Awaiting review"
        CLOSED = "closed", "Closed"

    title = models.CharField(max_length=160)
    occurred_at = models.DateTimeField()
    description = models.TextField(max_length=4000)
    immediate_action = models.TextField(max_length=4000, blank=True)
    investigation = models.TextField(max_length=4000, blank=True)
    corrective_action = models.TextField(max_length=4000, blank=True)
    effectiveness = models.TextField(max_length=4000, blank=True)
    excursion = models.ForeignKey(
        "equipment.Excursion",
        on_delete=models.PROTECT,
        related_name="deviations",
        null=True,
        blank=True,
    )
    inventory_audit = models.ForeignKey(
        InventoryAudit,
        on_delete=models.PROTECT,
        related_name="deviations",
        null=True,
        blank=True,
    )
    location_check = models.ForeignKey(
        LocationCheck,
        on_delete=models.PROTECT,
        related_name="deviations",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now, editable=False)
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.OPEN)
    submitted_at = models.DateTimeField(null=True, blank=True, editable=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=Q(title__regex=r"\S"), name="quality_dev_title"),
            models.CheckConstraint(
                condition=Q(description__regex=r"\S"), name="quality_dev_description"
            ),
            models.CheckConstraint(condition=Q(revision__gte=1), name="quality_dev_revision"),
            models.CheckConstraint(
                condition=Q(status__in=["open", "awaiting_review", "closed"]),
                name="quality_dev_status",
            ),
            models.CheckConstraint(
                condition=Q(submitted_at__isnull=True, submitted_by__isnull=True, status="open")
                | Q(submitted_at__isnull=False, submitted_by__isnull=False),
                name="quality_dev_submission",
            ),
            models.CheckConstraint(
                condition=Q(status="closed", closed_at__isnull=False, closed_by__isnull=False)
                | (~Q(status="closed") & Q(closed_at__isnull=True, closed_by__isnull=True)),
                name="quality_dev_closure",
            ),
            models.CheckConstraint(
                condition=~Q(status="closed")
                | (~Q(closed_by=models.F("created_by")) & ~Q(closed_by=models.F("submitted_by"))),
                name="quality_dev_second_person",
            ),
            models.CheckConstraint(
                condition=Q(status="open")
                | (
                    Q(
                        investigation__regex=r"\S",
                        corrective_action__regex=r"\S",
                        effectiveness__regex=r"\S",
                    )
                ),
                name="quality_dev_review_ready",
            ),
            models.CheckConstraint(
                condition=Q(occurred_at__lte=models.F("updated_at"))
                & Q(created_at__lte=models.F("updated_at")),
                name="quality_dev_chronology",
            ),
            models.CheckConstraint(
                condition=Q(submitted_at__isnull=True)
                | (
                    Q(submitted_at__gte=models.F("created_at"))
                    & Q(submitted_at__lte=models.F("updated_at"))
                ),
                name="quality_dev_submit_time",
            ),
            models.CheckConstraint(
                condition=Q(closed_at__isnull=True)
                | (
                    Q(closed_at__gte=models.F("submitted_at"))
                    & Q(closed_at__lte=models.F("updated_at"))
                ),
                name="quality_dev_close_time",
            ),
        ]

    @property
    def number(self):
        return f"DEV-{self.pk:06d}"

    def __str__(self):
        return f"{self.number} · {self.title}"


class DeviationEvent(models.Model):
    class Kind(models.TextChoices):
        CREATED = "created", "Created"
        UPDATED = "updated", "Updated"
        SUBMITTED = "submitted", "Submitted for review"
        RETURNED = "returned", "Returned for revision"
        CLOSED = "closed", "Closed"
        REOPENED = "reopened", "Reopened"

    deviation = models.ForeignKey(Deviation, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    reason = models.TextField(max_length=4000)
    changes = models.JSONField(default=dict)

    class Meta:
        ordering = ["revision", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["deviation", "revision"], name="quality_dev_event_rev"),
            models.CheckConstraint(condition=Q(revision__gte=1), name="quality_dev_event_positive"),
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="quality_dev_event_reason"
            ),
            models.CheckConstraint(
                condition=Q(
                    kind__in=["created", "updated", "submitted", "returned", "closed", "reopened"]
                ),
                name="quality_dev_event_kind",
            ),
        ]


class TrainingRecord(models.Model):
    """Retained staff training evidence; it confers no permission or certification."""

    class Status(models.TextChoices):
        ASSIGNED = "assigned", "Assigned"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    trainee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="training_records"
    )
    topic = models.CharField(max_length=160)
    procedure_reference = models.CharField(max_length=240, blank=True)
    due_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ASSIGNED)
    completed_on = models.DateField(null=True, blank=True)
    trainer_provider = models.CharField(max_length=240, blank=True)
    completion_evidence = models.TextField(max_length=4000, blank=True)
    competency_assessment = models.TextField(max_length=4000, blank=True)
    renewal_due = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=Q(topic__regex=r"\S"), name="quality_training_topic"),
            models.CheckConstraint(condition=Q(revision__gte=1), name="quality_training_revision"),
            models.CheckConstraint(
                condition=Q(status__in=["assigned", "completed", "cancelled"]),
                name="quality_training_status",
            ),
            models.CheckConstraint(
                condition=Q(created_at__lte=models.F("updated_at")),
                name="quality_training_chronology",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        completed_on__isnull=True,
                        trainer_provider="",
                        completion_evidence="",
                        competency_assessment="",
                        renewal_due__isnull=True,
                    )
                    | Q(
                        completed_on__isnull=False,
                        trainer_provider__regex=r"\S",
                        completion_evidence__regex=r"\S",
                    )
                ),
                name="quality_training_evidence",
            ),
            models.CheckConstraint(
                condition=~Q(status="completed") | Q(completed_on__isnull=False),
                name="quality_training_completed",
            ),
            models.CheckConstraint(
                condition=~Q(status="assigned") | Q(completed_on__isnull=True),
                name="quality_training_assigned",
            ),
            models.CheckConstraint(
                condition=Q(renewal_due__isnull=True)
                | Q(completed_on__isnull=False, renewal_due__gte=models.F("completed_on")),
                name="quality_training_renewal",
            ),
        ]

    @property
    def number(self):
        return f"TRN-{self.pk:06d}"

    def __str__(self):
        return f"{self.number} · {self.topic}"


class TrainingEvent(models.Model):
    class Kind(models.TextChoices):
        CREATED = "created", "Assigned"
        UPDATED = "updated", "Assignment updated"
        COMPLETED = "completed", "Completion recorded"
        CORRECTED = "corrected", "Completion corrected"
        CANCELLED = "cancelled", "Cancelled"

    training = models.ForeignKey(TrainingRecord, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    revision = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    reason = models.TextField(max_length=4000)
    changes = models.JSONField(default=dict)

    class Meta:
        ordering = ["revision", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["training", "revision"], name="quality_training_event_rev"
            ),
            models.CheckConstraint(
                condition=Q(revision__gte=1), name="quality_training_event_positive"
            ),
            models.CheckConstraint(
                condition=Q(reason__regex=r"\S"), name="quality_training_event_reason"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=["created", "updated", "completed", "corrected", "cancelled"]),
                name="quality_training_event_kind",
            ),
        ]


# --- quality control tests and results (product.md § 8.4) -----------------------------------

QC_CODE_PATTERN = r"^[A-Z0-9][A-Z0-9._-]*$"
QC_VALUE_DIGITS = 18
QC_MAX_PLACES = 6  # the most decimal places a numeric test can declare and a value can store
QC_UNIT_LENGTH = 24
QC_VALUE_TEXT_LENGTH = 80  # the entered number, or the listed choice as recorded
QC_MAX_CHOICES = 30


class QualityTest(models.Model):
    """A catalogue entry: what is measured and how its result is entered.

    A numeric test declares its unit (or says it has none, for a ratio or index) and the decimal
    places the repository enters. A choice test lists the values staff choose from. Entries are
    never deleted (trigger) and every change is audited with a reason; results keep the unit or
    the choice as recorded, so a later correction here does not change them."""

    class Kind(models.TextChoices):
        NUMERIC = "numeric", "Numeric value"
        CHOICE = "choice", "Choice from a list"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    unit = models.CharField(max_length=QC_UNIT_LENGTH, blank=True)
    no_unit = models.BooleanField(default=False)
    decimal_places = models.PositiveSmallIntegerField(null=True, blank=True)
    choices = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", editable=False
    )

    class Meta:
        ordering = ["code"]
        constraints = [
            models.CheckConstraint(
                condition=Q(code__regex=QC_CODE_PATTERN), name="quality_qctest_code_format"
            ),
            models.CheckConstraint(condition=Q(name__regex=r"\S"), name="quality_qctest_name"),
            models.CheckConstraint(
                condition=Q(kind__in=["numeric", "choice"]), name="quality_qctest_kind"
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind="numeric",
                        decimal_places__gte=0,
                        decimal_places__lte=QC_MAX_PLACES,
                        choices=[],
                    )
                    & (Q(no_unit=True, unit="") | (Q(no_unit=False) & Q(unit__regex=r"\S")))
                )
                | (
                    Q(kind="choice", unit="", no_unit=False, decimal_places__isnull=True)
                    & ~Q(choices=[])
                ),
                name="quality_qctest_shape",
            ),
            models.CheckConstraint(condition=Q(revision__gte=1), name="quality_qctest_revision"),
        ]

    @property
    def status(self):
        return "active" if self.is_active else "inactive"

    @property
    def is_numeric(self):
        return self.kind == self.Kind.NUMERIC

    @property
    def unit_display(self):
        """What a numeric test's values are in: its unit, or "No unit"; "" for a choice."""
        if not self.is_numeric:
            return ""
        return self.unit or "No unit"

    def __str__(self):
        return f"{self.code} · {self.name}"


class QualityResult(models.Model):
    """One measurement of one test on one specimen.

    The row is the stable identity: its specimen and test never change, and it is never deleted
    (trigger). Every recorded value is an append-only `QualityResultVersion`; a correction or
    withdrawal adds a version with a reason and moves `current` to it, under this row's lock and
    its `revision` (the number of versions). Aliquots and derivatives do not inherit results:
    a result belongs to the specimen measured."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    specimen = models.ForeignKey("specimens.Specimen", on_delete=models.PROTECT, related_name="+")
    test = models.ForeignKey(QualityTest, on_delete=models.PROTECT, related_name="results")
    current = models.OneToOneField(
        "QualityResultVersion",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    revision = models.PositiveIntegerField(default=1)
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-recorded_at", "-pk"]
        indexes = [models.Index(fields=["specimen", "test"], name="quality_result_specimen")]
        constraints = [
            models.CheckConstraint(condition=Q(revision__gte=1), name="quality_result_revision"),
        ]

    @property
    def is_withdrawn(self):
        return self.current is not None and self.current.action == "withdrawn"

    def __str__(self):
        return f"{self.test.code} result"


class QualityResultVersion(models.Model):
    """What was recorded for a result at one moment: append-only (UPDATE and DELETE refused).

    `value` is the exact decimal of a numeric test (never a binary float) and `value_text` the
    text as entered; for a choice test `value` is empty and `value_text` is the chosen value as
    listed then. `unit` is the test's unit when recorded ("" when it has none or is a choice).
    A withdrawal repeats the withdrawn values with the reason."""

    class Action(models.TextChoices):
        RECORDED = "recorded", "Recorded"
        CORRECTED = "corrected", "Corrected"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    result = models.ForeignKey(QualityResult, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField()
    action = models.CharField(max_length=10, choices=Action.choices)
    value = models.DecimalField(
        max_digits=QC_VALUE_DIGITS, decimal_places=QC_MAX_PLACES, null=True, blank=True
    )
    value_text = models.CharField(max_length=QC_VALUE_TEXT_LENGTH)
    unit = models.CharField(max_length=QC_UNIT_LENGTH, blank=True)
    measured_at = models.DateTimeField()
    method = models.CharField(max_length=160, blank=True)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    external_lab = models.CharField(max_length=160, blank=True)
    external_reference = models.CharField(max_length=120, blank=True)
    note = models.TextField(max_length=4000, blank=True)
    reason = models.TextField(max_length=4000, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["version"]
        constraints = [
            models.UniqueConstraint(fields=["result", "version"], name="quality_result_version"),
            models.CheckConstraint(
                condition=Q(version__gte=1), name="quality_result_version_positive"
            ),
            models.CheckConstraint(
                condition=Q(action__in=["recorded", "corrected", "withdrawn"]),
                name="quality_result_version_action",
            ),
            models.CheckConstraint(
                condition=Q(action="recorded", version=1, reason="")
                | (
                    Q(action__in=["corrected", "withdrawn"], version__gte=2)
                    & Q(reason__regex=r"\S")
                ),
                name="quality_result_version_reason",
            ),
            models.CheckConstraint(
                condition=Q(value_text__regex=r"\S"), name="quality_result_version_text"
            ),
            models.CheckConstraint(
                condition=(
                    Q(performed_by__isnull=False, external_lab="", external_reference="")
                    | (Q(performed_by__isnull=True) & Q(external_lab__regex=r"\S"))
                ),
                name="quality_result_version_performer",
            ),
            models.CheckConstraint(
                condition=Q(measured_at__lte=models.F("recorded_at")),
                name="quality_result_version_not_future",
            ),
        ]

    @property
    def performer(self):
        """Who performed the measurement, in words: a staff member or the external laboratory."""
        if self.performed_by_id:
            return self.performed_by.get_full_name() or self.performed_by.get_username()
        return self.external_lab

    @property
    def display(self):
        """The value as recorded, with its unit when it has one."""
        return f"{self.value_text} {self.unit}" if self.unit else self.value_text
