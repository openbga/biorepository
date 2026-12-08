import re
from datetime import UTC, datetime

from django.utils import timezone

# Leave calendar and week dates, their separator, and Django's single-digit month/day
# syntax to the existing parser. Only the clock and UTC offset can contain fractions.
_DATE_AND_SEPARATOR = re.compile(
    r"^\d{4}(?:-\d{1,2}-\d{1,2}|\d{4}|-W\d{2}(?:-\d(?!\d))?|W\d{2}\d?).",
    re.DOTALL,
)


def validate_timestamp_precision(text):
    """The ISO parsers discard fractional digits beyond datetime's microsecond precision."""
    clock = _DATE_AND_SEPARATOR.sub("", text, count=1)
    # fromisoformat also accepts compact HHMMSS followed directly by fractional digits.
    if re.search(r"[.,]\d{7}|\d{13}", clock):
        raise ValueError("Use at most six fractional digits in a timestamp.")


def resolve_repository_time(value):
    """Keep a supplied offset, or resolve an unambiguous repository-local timestamp."""
    if timezone.is_aware(value):
        return value

    zone = timezone.get_default_timezone()
    local = timezone.make_aware(value, zone)
    # PEP 495: fold=0 uses the offset before a clock change, fold=1 the offset after.
    before = local.utcoffset()
    after = local.replace(fold=1).utcoffset()
    if before > after:
        raise ValueError(f"This time occurs twice in {zone}. Include the source UTC offset.")
    if before < after:
        raise ValueError(
            f"This time was skipped in {zone}. Check the source time and its UTC offset."
        )
    return local


def as_utc_instant(value):
    """Use UTC for database parameters, including instants with subsecond source offsets."""
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise ValueError("The time falls outside the supported UTC date range.") from None


def format_recorded_time(value, zone=None, *, separator=" "):
    """Display a stored datetime or a validated CSV timestamp without rounding."""
    if not value:
        return None
    try:
        recorded = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        local = timezone.localtime(recorded, zone)
    except TypeError, ValueError:
        return None
    except OverflowError:
        # At the edge of the calendar, keep the recorded offset if local time is out of range.
        local = recorded
    return local.isoformat(sep=separator)
