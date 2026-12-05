from datetime import UTC, datetime

from django import forms
from django.utils import timezone

from .timezones import format_recorded_time, resolve_repository_time


class RepositoryDateTimeField(forms.RegexField):
    """A stored instant can include microseconds and a repeated local hour."""

    # A historical repository offset can include seconds (local mean time).
    timestamp = (
        r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
        r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?)?\Z"
    )
    default_error_messages = {
        "invalid": "Use a date and time like 2026-11-01T01:30:00.123456-04:00, "
        "with up to six fractional digits.",
    }

    def __init__(self, **kwargs):
        super().__init__(self.timestamp, strip=True, **kwargs)

    def prepare_value(self, value):
        if isinstance(value, datetime):
            return format_recorded_time(value, timezone.get_default_timezone(), separator="T")
        return value

    def clean(self, value):
        raw = super().clean(value)
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid") from exc
        try:
            return resolve_repository_time(parsed).astimezone(UTC)
        except ValueError as exc:
            raise forms.ValidationError(str(exc), code="invalid") from exc
        except OverflowError as exc:
            raise forms.ValidationError(
                "The time falls outside the supported UTC date range."
            ) from exc
