"""Date ranges for timestamp filters shared by registers and their CSV exports."""

import re

from django import forms
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.html import format_html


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


class RegisterUntilField(forms.DateTimeField):
    """An instant (ISO 8601 with its UTC offset) the register stops at, inclusive. Repository
    indicators' current-month links set it to the moment their figures were calculated, so the
    register holds the records counted, not those recorded later that day. No control shows it:
    the toolbar and the CSV download carry it (`carried_inputs`) and its chip removes it."""

    def __init__(self, label, records):
        super().__init__(
            label=label,
            required=False,
            widget=forms.HiddenInput(),
            help_text=f"{records} recorded at or before this moment.",
        )


def validate_date_range(form, start_name, end_name):
    start, end = form.cleaned_data.get(start_name), form.cleaned_data.get(end_name)
    if start and end and start > end:
        form.add_error(end_name, "The end date is before the start date.")


def has_date_errors(form):
    kinds = (RegisterDateField, RegisterUntilField)
    return any(isinstance(form.fields.get(name), kinds) for name in form.errors)


def on_local_dates(queryset, timestamp_field, start, end, until=None):
    """Rows whose timestamp falls on the local dates `start` to `end` (TIME_ZONE, both
    inclusive) and, when given, at or before the instant `until`."""
    if until is not None:
        queryset = queryset.filter(**{f"{timestamp_field}__lte": until})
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


# --- carried cutoffs (RegisterUntilField) ----------------------------------------------------


def moment_text(value):
    """An instant for a filter chip: repository time to the second, with its zone."""
    zone = timezone.get_default_timezone()
    return timezone.localtime(value, zone).strftime("%Y-%m-%d %H:%M:%S %Z")


def _cutoffs(form):
    return [name for name, field in form.fields.items() if isinstance(field, RegisterUntilField)]


def _without(request, name):
    """This register's URL without one filter (and the page number)."""
    params = request.GET.copy()
    params.pop(name, None)
    params.pop("page", None)
    for saved in getattr(request, "vr_saved_params", ()):
        params.pop(saved, None)  # added from the user's saved settings; re-added on arrival
    return "?" + params.urlencode()


def carried_inputs(request, form, sort):
    """The hidden inputs the list toolbar carries when the register was opened with a cutoff:
    the cutoff with the sort and rows per page. None without one, so the toolbar carries its
    usual two."""
    names = [name for name in _cutoffs(form) if form.data.get(name)]
    if not names:
        return None
    paging = (("sort", sort), ("per_page", request.GET.get("per_page")))
    return [
        *(
            format_html('<input type="hidden" name="{}" value="{}">', name, value)
            for name, value in paging
            if value
        ),
        *(form[name].as_hidden() for name in names),
    ]


def invalid_cutoffs(request, form):
    """The cutoffs whose value is invalid, each with its errors and a link that drops only it:
    a cutoff has no control, so there is no field to highlight or correct."""
    return [
        {
            "label": form.fields[name].label,
            "errors": form.errors[name],
            "remove_url": _without(request, name),
        }
        for name in _cutoffs(form)
        if name in form.errors
    ]


def cutoff_error_body(form):
    """The error state's text when only cutoffs are invalid (nothing is highlighted), else None
    for the list's usual text."""
    if form.errors and set(form.errors) <= set(_cutoffs(form)):
        return "Remove the invalid limit above, or clear the filters."
    return None
