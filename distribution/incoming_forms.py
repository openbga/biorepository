"""Forms for receiving an incoming delivery and filtering the register."""

import re

from django import forms

from core.attachments import HELP, AttachmentField
from core.form_fields import RepositoryDateTimeField
from core.register_dates import RegisterDateField, validate_date_range

from .incoming_models import ARRIVAL_CONDITIONS, IncomingShipment
from .models import UPLOAD_TEXT, Institution, ShipmentReceipt
from .request_forms import GroupedForm, line_field


class ArrivalTimeField(RepositoryDateTimeField):
    def clean(self, value):
        instant = super().clean(value)
        if instant is not None and not re.search(
            r"(?:Z|[+-]\d{2}:\d{2}(?::\d{2})?)$", value.strip()
        ):
            raise forms.ValidationError("Include the UTC offset, such as -05:00 or Z.")
        return instant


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
    received_at = ArrivalTimeField(
        label="Received at",
        help_text="Enter the arrival time with its UTC offset, for example "
        "2026-11-01T01:30:00.123456-04:00.",
    )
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
        help_text=f"Select the sender's manifest, photographs or other receipt files. "
        f"{HELP} The limit applies to each file. {UPLOAD_TEXT} "
        "Use filenames free of donor identifiers.",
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
