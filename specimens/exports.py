"""CSV exports of specimen lists and catalogues: allow-listed selection, safe cells, audited.

Times are UTC ISO 8601; amounts carry their unit in a separate column. Cells that a spreadsheet
would read as a formula are prefixed with an apostrophe. Each export records who exported what
selection and how many rows (never the file) in the same short transaction as its audit event.
"""

import csv
import io
from datetime import UTC
from decimal import Decimal

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.db.models.functions import JSONObject
from django.utils import timezone

from accounts.roles import require_role
from core import lookups
from core.audit import record_event

from . import importing
from .list_forms import DISPOSAL_STATE_LABELS, disposal_selection, import_selection
from .models import (
    CustodyEvent,
    IdentifierKind,
    ImportBatch,
    OutputRecord,
    RetentionReview,
    Specimen,
    SpecimenField,
)
from .queries import catalogue_queryset, current_identifiers, specimen_queryset, with_field_values
from .services import CATALOGUE_FIELDS, OPERATE_ROLES, READ_ROLES, request_state

MAX_ROWS = 10000
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")  # Signed numeric values are numbers, never formulas.
    if hasattr(value, "isoformat"):
        return value.astimezone(UTC).isoformat()
    text = str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def _csv(header, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return buffer.getvalue().encode("utf-8")


def _bounded_rows(queryset):
    rows = list(queryset[: MAX_ROWS + 1])
    if len(rows) > MAX_ROWS:
        raise ValidationError(
            f"To export {MAX_ROWS:,} rows or fewer, narrow the filters.", code="invalid"
        )
    return rows


def _quantity(value):
    return format(value.normalize(), "f")


def _selection(filters):
    return {
        key: str(getattr(value, "pk", value))
        for key, value in filters.items()
        if value or isinstance(value, Decimal)
    }


SPECIMEN_HEADER = (
    "accession",
    "status",
    "specimen_type",
    "container_type",
    "quantity_on_hand",
    "unit",
    "participant_code",
    "collection_code",
    "parent_accession",
    "derivation_kind",
    "collected_at_utc",
    "processing_started_at_utc",
    "processing_completed_at_utc",
    "registered_at_utc",
    "custodian",
    "checked_out",
    "on_hold",
    "location",
    "registration_occurred_at_utc",
    "collection_method",
    "additive",
    "processing_method",
    "procedure_reference",
    "visit_label",
    "visit_study_code",
    "visit_code",
)


def export_specimens(*, actor, filters, sort="accession"):
    """Fixed columns, then current identifiers and field values in code order, retired too."""
    require_role(actor, *READ_ROLES)
    identifiers = (
        current_identifiers()
        .filter(specimen=OuterRef("pk"))
        .values(pair=JSONObject(code="kind__code", value="value"))
    )
    registration = CustodyEvent.objects.filter(
        specimen=OuterRef("pk"), kind=CustodyEvent.Kind.REGISTER
    )
    queryset = (
        specimen_queryset(filters, sort)
        .select_related("parent")
        .annotate(
            registration_occurred_at=Subquery(registration.values("occurred_at")[:1]),
            exported_identifiers=ArraySubquery(identifiers),
        )
    )
    # Select the matching values in the same statement as the filter. Used codes are
    # immutable so a subsequent catalogue read can safely include unused kinds as well.
    specimens = _bounded_rows(with_field_values(queryset))
    # A recorded visit can be retired or belong to a former study of the collection.
    visits = {}
    if "study-visits" in lookups.LOOKUPS:
        visit_ids = {s.visit_id for s in specimens if s.visit_id}
        visits = lookups.study_visits().only("code", "study__code").in_bulk(visit_ids)
    kinds = list(IdentifierKind.objects.order_by("code").values_list("code", flat=True))
    fields = list(SpecimenField.objects.order_by("code").values_list("code", "field_type"))
    rows = []
    for s in specimens:
        position = s.occupancy.position
        visit = visits.get(s.visit_id)
        values = {item["code"]: item["value"] for item in s.exported_identifiers}
        recorded = {item["code"]: item["value"] for item in s.current_fields}
        rows.append(
            (
                s.accession,
                s.status,
                s.specimen_type.code,
                s.container_type.code,
                _quantity(s.quantity_on_hand),
                s.unit.code,
                s.participant.code if s.participant else "",
                s.collection.code if s.collection else "",
                s.parent.accession if s.parent else "",
                s.derivation_kind,
                s.collected_at,
                s.processing_started_at,
                s.processing_completed_at,
                s.registered_at,
                s.custodian.get_username() if s.custodian else "",  # blank while distributed
                "yes" if s.open_checkout_id else "no",
                "yes" if s.held else "no",
                position.code_path.replace("/", " / ") if position else "",
                s.registration_occurred_at,
                s.collection_method.code if s.collection_method else "",
                s.additive.code if s.additive else "",
                s.processing_method.code if s.processing_method else "",
                s.procedure_reference,
                s.visit_label,
                visit.study.code if visit else "",
                visit.code if visit else "",
                *(values.get(code, "") for code in kinds),
                *(
                    Decimal(recorded[code])
                    if kind == "number" and code in recorded
                    else recorded.get(code, "")
                    for code, kind in fields
                ),
            )
        )
    header = (
        *SPECIMEN_HEADER,
        *(f"identifier_{code}" for code in kinds),
        *(f"field_{code}" for code, _ in fields),
    )
    data = _csv(header, rows)
    _record(
        actor, OutputRecord.Kind.EXPORT, len(rows), {"filters": _selection(filters), "sort": sort}
    )
    return data


def export_disposals(*, actor, params):
    require_role(actor, *READ_ROLES)
    try:
        grid, form, rows = disposal_selection(actor, params)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if not form.is_valid():
        raise ValidationError("These disposal request filters or sort order cannot be applied.")

    header = (
        "Request",
        "State",
        "Specimen",
        "Reason category",
        "Method",
        "Destination",
        "Requested by",
        "Decided by",
    )
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(header)
    count = 0
    for row in rows[: MAX_ROWS + 1].iterator(chunk_size=100):
        if count == MAX_ROWS:
            raise ValidationError(
                f"Narrow the filters to {MAX_ROWS:,} disposal requests or fewer.",
                code="export_limit",
            )
        decision = getattr(row, "decision", None)
        state = request_state(row, row.specimen, row.specimen.occupancy)
        values = (
            row.recorded_at,
            DISPOSAL_STATE_LABELS[state],
            row.specimen.accession,
            row.category_label,
            row.method,
            row.destination,
            row.requested_by.get_full_name() or row.requested_by.get_username(),
            (decision.actor.get_full_name() or decision.actor.get_username()) if decision else "",
        )
        writer.writerow(safe_cell(value) for value in values)
        count += 1
    content = buffer.getvalue().encode("utf-8")
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        count,
        {"list": "disposal", "filters": form.filters(), "sort": grid.sort},
    )
    return content


def export_imports(*, actor, params):
    require_role(actor, *OPERATE_ROLES)
    try:
        grid, form, rows = import_selection(params)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if not form.is_valid():
        raise ValidationError("These import filters or sort order cannot be applied.")

    batches = list(rows[: MAX_ROWS + 1])
    if len(batches) > MAX_ROWS:
        raise ValidationError(
            f"Narrow the filters to {MAX_ROWS:,} imports or fewer.", code="export_limit"
        )
    now = timezone.now()
    content = _csv(
        ("Import", "State", "Rows", "Errors", "Validated by", "Validated"),
        (
            (
                batch.name,
                batch.state_at(now, error_total=batch.error_total).label,
                batch.row_count,
                batch.error_total,
                batch.actor.get_full_name() or batch.actor.get_username(),
                batch.recorded_at,
            )
            for batch in batches
        ),
    )
    filters = {"q": grid.query} if grid.query else {}
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        len(batches),
        {"list": "imports", "filters": filters, "sort": grid.sort},
    )
    return content


def export_import_totals(*, actor, batch):
    require_role(actor, *OPERATE_ROLES)
    rows = importing.reconciliation_rows(batch)
    if not rows:
        raise ValidationError("Validate a file without errors to download totals.")
    content = _csv(("Group", "Code or kind", "Unit", "Count", "Amount"), rows)
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        len(rows),
        {"list": "import totals", "batch": str(batch.pk)},
    )
    return content


def _import_row_key(value):
    # The CSV writer adds an apostrophe to formula-like keys. Escape literal
    # leading apostrophes too so two distinct source keys stay distinct.
    return "'" + value if value and value.startswith("'") else value


def export_import_rows(*, actor, batch):
    require_role(actor, *OPERATE_ROLES)
    if batch.schema_version > importing.SCHEMA_VERSION:
        raise ValidationError(importing.NEWER_FORMAT)
    state = batch.state_at(timezone.now(), error_total=batch.total_errors)
    if state != ImportBatch.State.VALID:
        raise ValidationError("Only imports ready to commit have a row CSV.")
    if recheck := importing.quantity_recheck_message(batch):
        raise ValidationError(recheck)

    header = (
        "file_line" if batch.schema_version >= 2 else "csv_record",
        "row_key",
        "parent_row_key",
        "derivation",
        "specimen_type",
        "container_type",
        "quantity",
        "unit",
        "collection_code",
        "box_code",
        "position_label",
    )
    content = _csv(
        header,
        (
            (
                row["line"],
                _import_row_key(row["row_key"]),
                _import_row_key(row.get("parent_row_key")),
                row.get("derivation", Specimen.Kind.PRIMARY),
                row["specimen_type"]["code"],
                row["container_type"]["code"],
                format(Decimal(row["quantity"]), "f"),
                row["unit"]["code"],
                row.get("collection_code", {}).get("code"),
                row.get("position", {}).get("box"),
                row.get("position", {}).get("label"),
            )
            for row in batch.normalized_rows
        ),
    )
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        len(batch.normalized_rows),
        {"list": "import rows", "batch": str(batch.pk)},
    )
    return content


def export_import_receipt(*, actor, batch):
    require_role(actor, *OPERATE_ROLES)
    if batch.schema_version > importing.SCHEMA_VERSION:
        raise ValidationError(importing.NEWER_FORMAT)
    if (
        batch.state_at(timezone.now(), error_total=batch.total_errors)
        != ImportBatch.State.COMMITTED
    ):
        raise ValidationError("Only committed imports have a registration receipt.")

    specimen_ids = batch.commit.specimen_ids
    accessions = {
        str(pk): accession
        for pk, accession in Specimen.objects.filter(pk__in=specimen_ids).values_list(
            "pk", "accession"
        )
    }
    content = _csv(
        ("csv_record" if batch.schema_version == 1 else "file_line", "row_key", "accession"),
        (
            (row["line"], _import_row_key(row["row_key"]), accessions[pk])
            for pk, row in zip(specimen_ids, batch.normalized_rows, strict=True)
        ),
    )
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        len(specimen_ids),
        {"list": "import receipt", "batch": str(batch.pk)},
    )
    return content


def export_import_errors(*, actor, batch):
    require_role(actor, *OPERATE_ROLES)
    if batch.schema_version > importing.SCHEMA_VERSION:
        raise ValidationError(importing.NEWER_FORMAT)
    if not batch.errors:
        raise ValidationError("This import has no saved validation errors.")

    content = _csv(
        (
            "csv_record" if batch.schema_version == 1 else "file_line",
            "row_key",
            "column",
            "problem",
        ),
        (
            (
                error.get("line"),
                _import_row_key(error.get("row_key")),
                error.get("column"),
                error["message"],
            )
            for error in batch.errors
        ),
    )
    _record(
        actor,
        OutputRecord.Kind.EXPORT,
        len(batch.errors),
        {"list": "import errors", "batch": str(batch.pk)},
    )
    return content


def export_catalogue(*, actor, kind, filters, sort="code"):
    require_role(actor, *READ_ROLES)
    queryset = catalogue_queryset(kind, filters, sort)
    fields = CATALOGUE_FIELDS[kind]
    if kind == "collection":
        fields = (*fields, "last_reviewed_on", "review_outcome", "next_review_on")
    rows = []
    for obj in _bounded_rows(queryset):
        row = []
        for name in fields:
            value = getattr(obj, name)
            if name == "specimen_types":
                value = obj.type_codes or "All"
            elif name in ("options", "retired_options"):
                value = "\n".join(f"{code} {label}" for code, label in value.items())
            elif name in ("last_reviewed_on", "next_review_on") and value:
                value = value.isoformat()
            elif name == "review_outcome" and value:
                value = RetentionReview.Outcome(value).label
            elif hasattr(value, "code"):
                value = value.code
            elif isinstance(value, bool):
                value = "yes" if value else "no"
            elif value is not None and name == "nominal_capacity":
                value = _quantity(value)
            row.append(value)
        rows.append(row)
    data = _csv(fields, rows)
    _record(
        actor,
        OutputRecord.Kind.CATALOGUE_EXPORT,
        len(rows),
        {"catalogue": kind, "filters": _selection(filters), "sort": sort},
    )
    return data


def _record(actor, kind, count, details):
    with transaction.atomic():
        record = OutputRecord.objects.create(kind=kind, actor=actor, count=count, details=details)
        record_event(
            actor=actor,
            action=f"specimens.{kind}",
            obj=record,
            after={"count": count, **details},
            reason="Download",
        )
