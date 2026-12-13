"""Date ranges for timestamp filters shared by registers and their CSV exports."""

import re

from django import forms
from django.db.models.functions import TruncDate
from django.utils import timezone


class RegisterDateField(forms.DateField):
    def __init__(self, label):
        super().__init__(
            label=label,
            required=False,
            input_formats=["%Y-%m-%d"],
            widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        )

    def to_python(self, value):
        # strptime accepts single-digit months and days for %m and %d.
        if (
            isinstance(value, str)
            and value
            and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        ):
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(value)


def validate_date_range(form, start_name, end_name):
    start, end = form.cleaned_data.get(start_name), form.cleaned_data.get(end_name)
    if start and end and start > end:
        form.add_error(end_name, "The end date is before the start date.")


def has_date_errors(form):
    return any(isinstance(form.fields.get(name), RegisterDateField) for name in form.errors)


def on_local_dates(queryset, timestamp_field, start, end):
    if start is None and end is None:
        return queryset
    queryset = queryset.alias(
        local_date=TruncDate(timestamp_field, tzinfo=timezone.get_default_timezone())
    )
    if start is not None:
        queryset = queryset.filter(local_date__gte=start)
    if end is not None:
        queryset = queryset.filter(local_date__lte=end)
    return queryset
