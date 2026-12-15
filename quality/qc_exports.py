"""CSV of the filtered quality control results register, with an audit of the selection."""

import csv
import io

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditEvent
from storage.exports import EXPORT_CAP, safe_cell

from .qc_lists import ordered, result_selection, selection_params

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
RESULT = HEADINGS.index("Result")


def _person(user):
    return user.get_full_name() or user.get_username()


def _row(result):
    """The CSV cells of one result, each made safe for a spreadsheet. A numeric result's text
    passed the strict number pattern when it was entered (`parse_value`), so it is written as
    entered: the formula guard would turn a signed number such as -0.75 into text. A listed
    value is free text from the catalogue and keeps the guard, as every other text cell."""
    version = result.current
    numeric = result.test.kind == "numeric"
    cells = [
        safe_cell(cell)
        for cell in (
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
    ]
    if version.value is not None:
        cells[RESULT] = version.value_text
    return cells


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
    for result in ordered(grid, rows)[: EXPORT_CAP + 1].iterator(chunk_size=500):
        if count == EXPORT_CAP:
            raise ValidationError(
                f"Narrow the filters to {EXPORT_CAP:,} results or fewer.", code="export_limit"
            )
        writer.writerow(_row(result))
        count += 1
    AuditEvent.objects.create(
        actor=actor,
        action="quality.control_results_exported",
        object_type="quality.control_result_export",
        object_id="control_results",
        after={"filters": selection_params(grid, form), "sort": grid.sort, "rows": count},
    )
    return buffer.getvalue().encode("utf-8")
