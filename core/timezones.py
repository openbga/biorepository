from django.utils import timezone


def resolve_import_time(value):
    """Keep a supplied offset, or resolve an unambiguous repository-local CSV timestamp."""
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
