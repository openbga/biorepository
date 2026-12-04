from datetime import datetime

from django.utils import timezone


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
