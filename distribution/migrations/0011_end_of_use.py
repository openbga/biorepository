import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.immutability import protect_history


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_user_preference"),
        ("distribution", "0010_recipient_reports"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="EndOfUse",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("version", models.PositiveIntegerField(default=1)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("used", "Used up"),
                            ("destroyed", "Destroyed by the recipient"),
                            ("retained", "Retained under the agreement"),
                        ],
                        max_length=12,
                    ),
                ),
                ("reported_on", models.DateField()),
                ("reported_by", models.CharField(max_length=160)),
                ("reference", models.CharField(max_length=500)),
                ("recorded_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("reason", models.TextField()),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "attachment",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.attachment",
                    ),
                ),
                (
                    "corrects",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replacement",
                        to="distribution.endofuse",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="end_of_use",
                        to="distribution.shipmentitem",
                    ),
                ),
            ],
            options={
                "ordering": ["item_id", "-version"],
                "constraints": [
                    models.UniqueConstraint(fields=("item", "version"), name="dist_use_version"),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("corrects__isnull", True), ("version", 1)),
                            models.Q(("corrects__isnull", False), ("version__gt", 1)),
                            _connector="OR",
                        ),
                        name="dist_use_chain",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("outcome__in", ["used", "destroyed", "retained"])),
                        name="dist_use_outcome",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reported_by", ""), _negated=True),
                        name="dist_use_reporter",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reference", ""), _negated=True),
                        name="dist_use_reference",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason", ""), _negated=True), name="dist_use_reason"
                    ),
                ],
            },
        ),
        protect_history("distribution_endofuse"),
    ]
