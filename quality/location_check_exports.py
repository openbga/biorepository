"""CSV of the filtered location checks register."""

import codecs
import csv
from tempfile import SpooledTemporaryFile

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditEvent
from storage.exports import EXPORT_CAP, safe_cell

from .location_check_lists import (
    COLUMNS,
    applied_filters,
    check_selection,
    discrepancies_display,
    scope_units_display,
)

SPOOL_MEMORY_LIMIT = 1024 * 1024
HEADINGS = (
    "Check",
    "Status",
    "Specimens",
    "Pool",
    "Discrepancies",
    "Storage units",
    "Registered on or after",
    "Created",
    "Created by",
    "Reason",
)


def export_checks(*, actor, params):
    try:
        grid, form, rows = check_selection(actor=actor, params=params)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if params.keys() - (form.fields.keys() | {"q", "sort", "page", "per_page"}):
        raise ValidationError(
            "Unknown location check filter. Return to the register and apply your filters."
        )
    if not form.is_valid() or params.get("sort", grid.sort) != grid.sort:
        raise ValidationError("These location check filters or sort order cannot be applied.")

    output = SpooledTemporaryFile(max_size=SPOOL_MEMORY_LIMIT, mode="w+b")
    try:
        writer = csv.writer(codecs.getwriter("utf-8")(output))
        writer.writerow(HEADINGS)
        count = 0
        for check in grid.ordered(rows, COLUMNS)[: EXPORT_CAP + 1].iterator(chunk_size=100):
            if count == EXPORT_CAP:
                raise ValidationError(
                    f"Narrow the filters to {EXPORT_CAP:,} location checks or fewer.",
                    code="export_limit",
                )
            writer.writerow(
                safe_cell(value)
                for value in (
                    check.number,
                    check.status.capitalize(),
                    check.requested,
                    check.pool_size,
                    discrepancies_display(check),
                    scope_units_display(check),
                    check.scope["registered_from"] or "",
                    timezone.localtime(check.created_at).isoformat(),
                    check.created_by.get_full_name() or check.created_by.get_username(),
                    check.reason,
                )
            )
            count += 1
        output.seek(0)
        AuditEvent.objects.create(
            actor=actor,
            action="quality.location_checks_exported",
            object_type="quality.location_check_export",
            object_id="location_checks",
            after={"filters": applied_filters(grid, form), "sort": grid.sort, "rows": count},
        )
    except BaseException:
        output.close()
        raise
    return output
