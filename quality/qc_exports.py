"""CSV of the filtered quality control results register, with an audit of the selection."""

import csv
import io

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditEvent
from storage.exports import EXPORT_CAP, safe_cell

from .qc_lists import COLUMNS, result_selection, selection_params

HEADINGS = (
    "Specimen",
    "Specimen type",
    "Test code",
    "Test",
    "Result",
    "Unit",
    "Measured",
    "Method or instrument",
    "Performed by",
    "External laboratory",
    "Laboratory reference",
    "Note",
    "Status",
    "Version",
    "Recorded",
    "Recorded by",
)


def _person(user):
    return user.get_full_name() or user.get_username()


def _row(result):
    version = result.current
    numeric = result.test.kind == "numeric"
    return (
        result.specimen.accession,
        result.specimen.specimen_type.name,
        result.test.code,
        result.test.name,
        version.value_text,
        (version.unit or "No unit") if numeric else "",
        timezone.localtime(version.measured_at).isoformat(),
        version.method,
        _person(version.performed_by) if version.performed_by_id else "",
        version.external_lab,
        version.external_reference,
        version.note,
        version.get_action_display(),
        version.version,
        timezone.localtime(result.recorded_at).isoformat(),
        _person(result.recorded_by),
    )


def export_results(*, actor, params):
    try:
        grid, form, rows = result_selection(actor=actor, params=params)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if params.keys() - (form.fields.keys() | {"q", "sort", "page", "per_page"}):
        raise ValidationError(
            "Unknown quality control results filter. Return to the register and apply your filters."
        )
    if not form.is_valid() or params.get("sort", grid.sort) != grid.sort:
        code = "invalid_filters" if form.errors else None
        raise ValidationError(
            "These quality control results filters or sort order cannot be applied.", code=code
        )

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(HEADINGS)
    count = 0
    for result in grid.ordered(rows, COLUMNS)[: EXPORT_CAP + 1].iterator(chunk_size=500):
        if count == EXPORT_CAP:
            raise ValidationError(
                f"Narrow the filters to {EXPORT_CAP:,} results or fewer.", code="export_limit"
            )
        writer.writerow(safe_cell(value) for value in _row(result))
        count += 1
    AuditEvent.objects.create(
        actor=actor,
        action="quality.control_results_exported",
        object_type="quality.control_result_export",
        object_id="control_results",
        after={"filters": selection_params(grid, form), "sort": grid.sort, "rows": count},
    )
    return buffer.getvalue().encode("utf-8")
