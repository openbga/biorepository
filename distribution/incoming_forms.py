"""Forms for receiving an incoming delivery and filtering the register."""

import math

from django import forms
from django.conf import settings
from django.utils import timezone

from core.attachments import HELP, AttachmentField
from core.form_fields import RepositoryDateTimeField
from core.register_dates import RegisterDateField, validate_date_range
from specimens.models import Specimen

from .incoming_models import ARRIVAL_CONDITIONS, IncomingDiscrepancy, IncomingShipment
from .incoming_services import registered_specimens
from .models import UPLOAD_TEXT, Institution, ShipmentReceipt
from .request_forms import GroupedForm, _keep, line_field, reason_field, text_field

# Room left in the request body for the other fields and the multipart boundaries.
FORM_OVERHEAD_BYTES = 512 * 1024


def combined_upload_limit():
    """The largest total of files one save can send (RequestBodyLimitMiddleware refuses more)."""
    return settings.MAX_REQUEST_BODY_BYTES - FORM_OVERHEAD_BYTES


def mebibytes(size):
    return f"{math.floor(size * 10 / 1024 / 1024) / 10:g} MiB"


class FilesInput(forms.FileInput):
    allow_multiple_selected = True


class ReceiptFilesField(AttachmentField):
    widget = FilesInput

    def clean(self, data, initial=None):
        clean_one = super().clean
        return [clean_one(upload, initial) for upload in data or []]


def arrival_choice(label, choices):
    return forms.ChoiceField(label=label, choices=[("", "Select…"), *choices])


class IncomingReceiptForm(GroupedForm):
    institution = forms.ModelChoiceField(
        label="Sending institution", queryset=Institution.objects.filter(is_active=True)
    )
    sender_reference = line_field("Sender's reference", required=True)
    received_at = RepositoryDateTimeField(label="Received at")
    received_by_name = forms.CharField(label="Received by", max_length=160)
    courier = line_field("Courier", max_length=80)
    tracking = line_field("Tracking number", max_length=80)
    packages_expected = forms.IntegerField(min_value=0)
    packages_received = forms.IntegerField(min_value=0)
    specimens_expected = forms.IntegerField(min_value=0)
    specimens_received = forms.IntegerField(min_value=0)
    package_condition = arrival_choice("Package condition", ARRIVAL_CONDITIONS)
    container_condition = arrival_choice("Container condition", ARRIVAL_CONDITIONS)
    refrigerant_on_arrival = arrival_choice(
        "Refrigerant on arrival", ShipmentReceipt.Refrigerant.choices
    )
    temperature_note = line_field(
        "Temperature or logger note", help_text="Include the unit for any reading you enter."
    )
    attachments = ReceiptFilesField(
        label="Attachments",
        help_text=f"Select the sender's manifest, photographs or other receipt files. {HELP}",
    )

    groups = (
        (
            "Delivery",
            [
                "institution",
                "sender_reference",
                ("received_at", "received_by_name"),
                ("courier", "tracking"),
            ],
        ),
        (
            "Counts",
            [
                ("packages_expected", "packages_received"),
                ("specimens_expected", "specimens_received"),
            ],
            "Enter expected counts from the sender's manifest "
            "and received counts from the delivery.",
        ),
        (
            "Condition on arrival",
            [
                ("package_condition", "container_condition"),
                "refrigerant_on_arrival",
                "temperature_note",
            ],
        ),
        ("Attachments", ["attachments"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("received_at", timezone.localtime().replace(microsecond=0))
        self.fields["received_at"].help_text = _repository_time_help()
        limit = combined_upload_limit()
        attachments = self.fields["attachments"]
        attachments.widget.attrs["data-vr-max-total"] = str(limit)
        attachments.help_text = (
            f"{attachments.help_text} The limit applies to each file, and the files "
            f"saved together must stay under {mebibytes(limit)}; "
            f"add more files in a later save. {UPLOAD_TEXT} "
            "Use filenames free of donor identifiers."
        )


class IncomingCorrectionForm(IncomingReceiptForm):
    """The receipt's facts as they stand, to correct with a reason; saved as a new version."""

    reason = reason_field(
        "Reason for the correction",
        help_text="Why the receipt was wrong, for example the sender sent a corrected manifest. "
        "Kept in the history; the earlier version stays.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)

    groups = (
        *IncomingReceiptForm.groups,
        (
            "Correction",
            ["reason"],
            "Changing the sender, the sender's reference, a count or the files leaves the "
            "corrected version unverified and reopens a closed shipment.",
        ),
    )

    def __init__(self, *args, receipt, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["institution"].queryset = _keep(
            Institution.objects.filter(is_active=True), Institution, [receipt.institution_id]
        )
        for name in self.fields:
            if name not in ("attachments", "reason", "expected_revision"):
                self.initial[name] = getattr(receipt, name)
        self.initial["institution"] = receipt.institution_id
        self.initial["received_at"] = timezone.localtime(receipt.received_at)
        self.initial["expected_revision"] = receipt.version
        attachments = self.fields["attachments"]
        attachments.label = "Add attachments"
        attachments.help_text = (
            "Optional. Files already attached stay attached to the corrected version. "
            + attachments.help_text.removeprefix(
                "Select the sender's manifest, photographs or other receipt files. "
            )
        )


class IncomingRegisterFilter(forms.Form):
    status = forms.ChoiceField(
        choices=[("", "Any status"), *IncomingShipment.Status.choices], required=False
    )
    institution = forms.ModelChoiceField(
        label="Sending institution",
        queryset=Institution.objects.all(),
        required=False,
        empty_label="Any institution",
    )
    received_from = RegisterDateField("Received from")
    received_to = RegisterDateField("Received to")

    def clean(self):
        cleaned = super().clean()
        validate_date_range(self, "received_from", "received_to")
        return cleaned


def _repository_time_help():
    return (
        f"{timezone.get_default_timezone_name()} time, to the second or finer. Include the "
        "UTC offset only for a repeated hour, for example 2026-11-01T01:30:00-04:00."
    )


class IncomingVerificationForm(GroupedForm):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    verified_at = RepositoryDateTimeField(label="Verified at")
    note = text_field(
        "Note",
        max_length=500,
        help_text="Optional. What you checked, for example containers and labels against the "
        "manifest.",
    )

    groups = (("Verification", ["verified_at", "note"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.setdefault("verified_at", timezone.localtime().replace(microsecond=0))
        self.fields[
            "verified_at"
        ].help_text = f"When the check was made. {_repository_time_help()} Not before the receipt."


class IncomingDiscrepancyForm(GroupedForm):
    expected_version = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    kind = forms.ChoiceField(
        label="Kind", choices=[("", "Select…"), *IncomingDiscrepancy.Kind.choices]
    )
    sender_reference = line_field(
        "Sender's specimen reference",
        help_text="The sender's own reference for the specimen, as on the manifest or label.",
    )
    specimen = forms.ModelChoiceField(
        label="Registered specimen",
        queryset=Specimen.objects.none(),
        required=False,
        empty_label="None",
        help_text="A specimen registered from this shipment, when the difference concerns one.",
    )
    note = text_field(
        "Note", required=True, max_length=500, help_text="Describe the difference found."
    )

    groups = (("Discrepancy", ["kind", ("sender_reference", "specimen"), "note"]),)

    def __init__(self, *args, shipment, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["specimen"].queryset = registered_specimens(shipment)
        self.fields["specimen"].label_from_instance = lambda specimen: specimen.accession

    def clean(self):
        cleaned = super().clean()
        if (
            not self.has_error("sender_reference")
            and not self.has_error("specimen")
            and not cleaned.get("sender_reference")
            and not cleaned.get("specimen")
        ):
            raise forms.ValidationError(
                "Enter the sender's specimen reference or choose the registered specimen.",
                code="no_subject",
            )
        return cleaned


class IncomingResolutionForm(GroupedForm):
    reason = text_field(
        "Reason",
        required=True,
        help_text="How the discrepancy was resolved, for example confirmed with the sender. "
        "Kept in the history.",
    )

    groups = (("Resolution", ["reason"]),)
