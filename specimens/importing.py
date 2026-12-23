"""Bulk registration from CSV: validate (no specimens, IDs or claims), then commit all or none.

`validate_import` parses outside any lock and stores an immutable ImportBatch holding the
normalized rows, the number of errors and the first MAX_ERRORS of them (a file can contain at most
MAX_ROWS nonblank records, whatever their width, so the work and the stored result stay
bounded). `commit_import` takes the StorageGate, revalidates every normalized row against the
current catalogues and positions, and registers (and places) all rows in one transaction. A
batch commits at most once; replaying the commit returns it.
"""

import csv
import hashlib
import io
import re
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone as tz
from django.utils.dateparse import parse_datetime

from accounts.roles import has_role, require_role
from core.audit import record_event
from core.timezones import (
    as_utc_instant,
    format_recorded_time,
    resolve_repository_time,
    validate_timestamp_precision,
)
from storage import services as storage
from storage.models import Position

from . import arrivals, visits
from .models import (
    IDENTIFIER_MAX_LENGTH,
    Additive,
    Collection,
    CollectionMethod,
    IdentifierKind,
    ImportBatch,
    ImportCommit,
    Participant,
    ProcessingMethod,
    QuantityUnit,
    Specimen,
    SpecimenContainerType,
    SpecimenField,
    SpecimenIdentifier,
    SpecimenType,
)
from .services import (
    MANAGE_ROLES,
    MAX_BASELINE_THAWS,
    MAX_QUANTITY_TEXT,
    OPERATE_ROLES,
    FieldInput,
    IdentifierInput,
    Registration,
    _error,
    _field_value,
    detail_text,
    need_reason,
    normalize_identifier,
    parse_quantity,
    register_in_operation,
)

COLUMNS = (
    "row_key",
    "specimen_type",
    "container_type",
    "quantity",
    "unit",
    "collected_at",
    "processing_started_at",
    "processing_completed_at",
    "participant_code",
    "collection_code",
    "box_code",
    "position_label",
    "baseline_thaws",
)
DETAIL_CATALOGUES = {
    "collection_method": CollectionMethod,
    "additive": Additive,
    "processing_method": ProcessingMethod,
}
DETAIL_TEXT = ("procedure_reference", "visit_label")
DETAIL_COLUMNS = (*DETAIL_CATALOGUES, *DETAIL_TEXT, "visit_code")
LINEAGE_COLUMNS = ("parent_row_key", "derivation")
INHERITED_COLUMNS = (
    "collected_at",
    "processing_started_at",
    "processing_completed_at",
    "participant_code",
    "collection_code",
    "baseline_thaws",
    "collection_method",
    "additive",
    "visit_label",
    "visit_code",
)
REQUIRED = ("row_key", "specimen_type", "container_type", "quantity", "unit")
IDENTIFIER_PREFIX = "identifier_"
FIELD_PREFIX = "field_"
MAX_ROWS = 1000
MAX_ERRORS = 200  # errors kept on a batch; error_count holds how many were found
SHOWN = 40  # characters of a supplied value repeated in an error
MAX_BYTES = 2 * 1024 * 1024
EXPIRY = timedelta(hours=24)
# v2 introduced starting file lines. v3 keeps the complete supplied quantity.
# v4 stores optional identifier values and kind revisions. Older rows have no identifiers.
# v5 adds optional specimen details. The original thirteen headers are still sufficient.
# v6 adds optional lineage. Only new workers can commit a lineage preview.
LINEAGE_SCHEMA = 6
# v7 adds repository-defined field values and their definition revisions.
# v8 records planned visits by stable identity, revision and name.
SCHEMA_VERSION = 8
NEWER_FORMAT = (
    "A newer application version validated this file. Open it in that version before "
    "registering specimens. This version cannot read all its columns."
)


def identifier_columns():
    return {
        f"{IDENTIFIER_PREFIX}{kind.code}": kind
        for kind in IdentifierKind.objects.filter(is_active=True).order_by("code")
    }


def field_columns():
    return {
        f"{FIELD_PREFIX}{field.code}": field
        for field in SpecimenField.objects.filter(is_active=True).prefetch_related("specimen_types")
    }


def template_csv():
    """Header plus one obviously synthetic example row (for the upload page download)."""
    columns = (*identifier_columns(), *field_columns())
    return (
        ",".join((*COLUMNS, *DETAIL_COLUMNS, *LINEAGE_COLUMNS, *columns))
        + "\n"
        + "ROW-1,PLASMA,CRYOVIAL-2ML,1.000000,mL,2026-11-01T09:30:00-05:00,"
        + "2026-11-01T10:00:00-05:00,2026-11-01T10:40:00-05:00,P-000123,DEMO,,,0"
        + "," * (len(DETAIL_COLUMNS) + len(LINEAGE_COLUMNS) + len(columns))
        + "\n"
    )


def _time(value, now):
    """ISO 8601; a time without an offset is read in the deployment time zone (TIME_ZONE)."""
    validate_timestamp_precision(value)
    parsed = parse_datetime(value.replace(" ", "T", 1)) if value else None
    if parsed is None:
        raise ValueError("Use ISO 8601 date and time, e.g. 2026-11-01T09:30:00-05:00.")
    parsed = resolve_repository_time(parsed)
    if as_utc_instant(parsed) > now:
        raise ValueError("The time cannot be in the future.")
    return parsed


def _shown(value):
    """A supplied value as repeated in an error message: never more than SHOWN characters."""
    return value if len(value) <= SHOWN else value[: SHOWN - 1] + "…"


def _lookup(model, code, *, normalize=True):
    code = code.strip()
    key = code.upper() if normalize else code
    obj = model.objects.filter(code=key).first()
    if obj is None:
        raise ValueError(f"No {model._meta.verbose_name} has code {_shown(code)}.")
    if not obj.is_active:
        raise ValueError(f"{obj.code} is inactive.")
    return obj


def _identifier_checks(rows):
    """Look up existing claims once per supplied unique kind. Commit rechecks under lock."""
    if not rows:
        return {}
    columns = [key for key in rows[0][1] if key.startswith(IDENTIFIER_PREFIX)]
    if not columns:
        return {}
    kinds = identifier_columns()
    checks = {}
    for column in columns:
        kind = kinds.get(column)
        held = {}
        if kind and kind.unique_values:
            values = {
                row[column]
                for _, row in rows
                if 0 < len(row[column]) <= IDENTIFIER_MAX_LENGTH and row[column].isprintable()
            }
            held = dict(
                SpecimenIdentifier.objects.filter(
                    kind=kind, value__in=values, ended__isnull=True
                ).values_list("value", "specimen__accession")
            )
        checks[column] = (kind, held, {})
    return checks


def _validate_row(
    number, row, now, seen_keys, seen_positions, identifier_checks, catalogues, fields
):
    """Return (normalized dict, [errors]) for one CSV row."""
    errors = []
    out = {"line": number}

    def fail(column, message):
        errors.append(
            {
                "line": number,
                "row_key": _shown(row.get("row_key", "")),
                "column": column,
                "message": message,
            }
        )

    parent_key = row.get("parent_row_key", "")
    kind = row.get("derivation", "")
    required = REQUIRED
    if parent_key:
        out.update(parent_row_key=_shown(parent_key), derivation=_shown(kind))
        if len(parent_key) > 40:
            fail("parent_row_key", "Use at most 40 characters.")
        if kind not in (Specimen.Kind.ALIQUOT, Specimen.Kind.DERIVATIVE):
            fail("derivation", "Enter aliquot or derivative for a child row.")
        inherited = INHERITED_COLUMNS
        if kind == Specimen.Kind.ALIQUOT:
            inherited = (*inherited, "processing_method")
        row = row.copy()
        for column in inherited:
            if row.pop(column, ""):
                fail(column, "Leave blank. This value comes from the parent row.")
    else:
        required = (*required, "collected_at")
        if kind:
            fail("derivation", "Give a parent row key when you name a derivation.")
    for column in required:
        if not row.get(column):
            fail(column, "Required.")
    key = row.get("row_key", "")
    if key:
        if len(key) > 40:
            fail("row_key", "Use at most 40 characters.")
        elif key in seen_keys:
            fail("row_key", f"Duplicate row key (also on line {seen_keys[key]}).")
        else:
            seen_keys[key] = number
    out["row_key"] = _shown(key)
    for column, (kind, held, seen) in identifier_checks.items():
        if kind is None:
            fail(
                column,
                "Unknown or inactive identifier kind. Use its current code from the template.",
            )
            continue
        if not row[column]:
            continue
        try:
            value = normalize_identifier(row[column])
        except ValidationError as exc:
            fail(column, " ".join(exc.messages))
            continue
        if kind.unique_values:
            if value in held:
                fail(column, f"This identifier is already on specimen {held[value]}.")
            if value in seen:
                fail(column, f"Duplicate identifier (also on line {seen[value]}).")
            else:
                seen[value] = number
        out.setdefault("identifiers", []).append(
            {
                "id": str(kind.pk),
                "revision": kind.revision,
                "code": kind.code,
                "value": value,
            }
        )
    for column, entries in catalogues.items():
        if code := row.get(column):
            entry = entries.get(code.upper())
            if entry is None:
                fail(column, f"Unknown catalogue code {_shown(code)}.")
            elif not entry.is_active:
                fail(column, f"{entry.code} is inactive.")
            else:
                out[column] = {"id": str(entry.pk), "code": entry.code}
    for column in DETAIL_TEXT:
        if value := row.get(column):
            try:
                out[column] = detail_text(value, column)
            except ValidationError as exc:
                fail(column, exc.messages[0])
    for column, model in (
        ("specimen_type", SpecimenType),
        ("container_type", SpecimenContainerType),
    ):
        if row.get(column):
            try:
                obj = _lookup(model, row[column])
                out[column] = {"id": str(obj.pk), "code": obj.code}
            except ValueError as exc:
                fail(column, str(exc))
    for column, definition in fields.items():
        if definition is None:
            fail(
                column, "Unknown or inactive specimen field. Use its exact code from the template."
            )
            continue
        if not row[column]:
            continue
        if out.get("derivation") == Specimen.Kind.ALIQUOT and definition.inherit:
            fail(column, "Leave blank. This field comes from the parent row.")
            continue
        if "specimen_type" in out and not definition.applies_to(UUID(out["specimen_type"]["id"])):
            fail(column, "This field does not apply to the specimen type.")
            continue
        item = FieldInput(definition.pk, definition.revision, row[column])
        try:
            value, _, display = _field_value(definition, item)
        except ValidationError as exc:
            fail(column, " ".join(exc.messages))
            continue
        out.setdefault("fields", []).append(
            {
                "id": str(definition.pk),
                "revision": definition.revision,
                "code": definition.code,
                "value": value,
                "display": display,
                "inherit": definition.inherit,
            }
        )
    unit = None
    if row.get("unit"):
        try:
            unit = _lookup(QuantityUnit, row["unit"], normalize=False)
            out["unit"] = {"id": str(unit.pk), "code": unit.code}
        except ValueError as exc:
            fail("unit", str(exc))
    quantity_text = row.get("quantity", "")
    if len(quantity_text) > MAX_QUANTITY_TEXT:
        fail("quantity", f"Use at most {MAX_QUANTITY_TEXT} characters for the quantity.")
    elif quantity_text and unit is not None:
        try:
            quantity = parse_quantity(quantity_text, unit)
            out["quantity"] = str(quantity)
            out["supplied_text"] = quantity_text
        except ValidationError as exc:
            fail("quantity", " ".join(exc.messages))
    times = {}
    for column in ("collected_at", "processing_started_at", "processing_completed_at"):
        if row.get(column):
            try:
                times[column] = _time(row[column], now)
                out[column] = times[column].isoformat()
            except ValueError as exc:
                fail(column, str(exc))
    started, completed = times.get("processing_started_at"), times.get("processing_completed_at")
    collected = times.get("collected_at")
    if completed and not started and "processing_started_at" not in {e["column"] for e in errors}:
        fail("processing_started_at", "Give the start when you give the completion.")
    if collected and started and started < collected:
        fail("processing_started_at", "Processing cannot start before collection.")
    if started and completed and completed < started:
        fail("processing_completed_at", "Processing cannot finish before it started.")
    for column, model in (("participant_code", Participant), ("collection_code", Collection)):
        if row.get(column):
            try:
                obj = _lookup(model, row[column])
                out[column] = {"id": str(obj.pk), "code": obj.code}
            except ValueError as exc:
                fail(column, str(exc))
    box_code, label = row.get("box_code", ""), row.get("position_label", "")
    if bool(box_code) != bool(label):
        fail(
            "box_code" if not box_code else "position_label",
            "Give both the box code and the position label, or neither.",
        )
    elif box_code:
        position = (
            Position.objects.filter(box__code=box_code.strip().upper(), label=label.strip())
            .select_related("box")
            .first()
        )
        if position is None:
            fail("position_label", f"Box {_shown(box_code)} has no position {_shown(label)}.")
        elif not position.box.is_active:
            fail("box_code", f"Box {position.box.code} is retired.")
        elif position.blocked:
            fail("position_label", f"Position {position.label} is blocked: {position.block_reason}")
        elif hasattr(position, "occupancy"):
            fail("position_label", f"Position {position.box.code} {position.label} is occupied.")
        elif position.pk in seen_positions:
            fail("position_label", f"Also used on line {seen_positions[position.pk]} of this file.")
        else:
            seen_positions[position.pk] = number
            out["position"] = {
                "id": str(position.pk),
                "box": position.box.code,
                "label": position.label,
            }
    if row.get("baseline_thaws"):
        value = row["baseline_thaws"].strip()
        if value.lower() == "unknown":
            out["baseline_thaws"] = None
        elif not re.fullmatch(r"[0-9]{1,4}", value) or int(value) > MAX_BASELINE_THAWS:
            fail(
                "baseline_thaws",
                f"Give a whole number from 0 to {MAX_BASELINE_THAWS}, or leave blank if unknown.",
            )
        else:
            out["baseline_thaws"] = int(value)
    else:
        out["baseline_thaws"] = None
    return out, errors


def _csv_read_error(line):
    return (
        f"File line {line} could not be read as CSV. Check the placement of double quotes "
        f"and keep each field within {csv.field_size_limit():,} characters."
    )


def parse(csv_bytes):
    """(rows as dicts with their line numbers, file-level errors)."""
    if len(csv_bytes) > MAX_BYTES:
        return [], ["The file is larger than 2 MiB. Split it into smaller files."]
    try:
        text = csv_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], ["The file is not UTF-8 text. Save it as CSV UTF-8 and upload it again."]
    if "\x00" in text:
        return [], ["The file contains a null character. Save it as CSV UTF-8 and upload it again."]
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader)
    except StopIteration:
        return [], ["The file is empty."]
    except csv.Error:
        return [], [_csv_read_error(1)]
    header = [h.strip() for h in header]
    problems = []
    unknown = [
        h
        for h in header
        if h not in COLUMNS
        and h not in DETAIL_COLUMNS
        and h not in LINEAGE_COLUMNS
        and not (h.startswith(IDENTIFIER_PREFIX) and len(h) <= len(IDENTIFIER_PREFIX) + 40)
        and not (h.startswith(FIELD_PREFIX) and len(h) <= len(FIELD_PREFIX) + 40)
    ]
    missing = [c for c in COLUMNS if c not in header]
    if unknown:
        problems.append(
            f"Unknown columns: {', '.join(_shown(h) for h in unknown[:10])}"
            f"{' and more' if len(unknown) > 10 else ''}. Only the template's columns are accepted."
        )
    if missing:
        problems.append(f"Missing columns: {', '.join(missing)}.")
    if len(set(header)) != len(header):
        problems.append("A column appears twice in the header.")
    if problems:
        return [], problems
    rows, records = [], 0
    try:
        next_line = reader.line_num + 1
        for cells in reader:
            line = next_line
            next_line = reader.line_num + 1
            if not any(cell.strip() for cell in cells):
                continue
            # Every nonblank record counts, valid or not, so malformed lines cannot pass the limit.
            records += 1
            if records > MAX_ROWS:
                return [], [f"The file has more than {MAX_ROWS} rows. Split it."]
            if len(cells) != len(header):
                problems.append(
                    f"File line {line} has {len(cells)} cells; the header has {len(header)}."
                )
                continue
            rows.append((line, {h: c.strip() for h, c in zip(header, cells, strict=True)}))
    except csv.Error:
        problems.append(_csv_read_error(next_line))
    if not rows and not problems:
        problems.append("The file has a header but no rows.")
    return rows, problems


def _lineage_order(rows, parent_lines):
    """Return parents before children, and any rows whose ancestry contains a cycle."""
    children = defaultdict(list)
    ready = deque()
    for row in rows:
        parent_line = parent_lines.get(row["line"])
        if parent_line is None:
            ready.append(row)
        else:
            children[parent_line].append(row)
    ordered = []
    while ready:
        row = ready.popleft()
        ordered.append(row)
        ready.extend(children.pop(row["line"], ()))
    return ordered, children.values()


def _resolve_lineage(raw, normalized, errors, first_lines):
    """Validate links and copy the inherited fields into each usable child preview."""
    invalid = {error["line"] for error in errors}
    duplicate_keys = {
        key for key, count in Counter(row.get("row_key", "") for _, row in raw).items() if count > 1
    }
    by_line = {row["line"]: row for row in normalized}
    parent_lines = {}

    def fail(row, column, message):
        invalid.add(row["line"])
        errors.append(
            {"line": row["line"], "row_key": row["row_key"], "column": column, "message": message}
        )

    for line, row in raw:
        key = row.get("parent_row_key")
        if not key or len(key) > 40:
            continue
        child = by_line[line]
        if key in duplicate_keys:
            fail(child, "parent_row_key", f"Parent row key {key} is ambiguous.")
        elif key not in first_lines:
            fail(child, "parent_row_key", f"No row in this file has key {key}.")
        else:
            parent_lines[line] = first_lines[key]

    ordered, cyclic = _lineage_order(normalized, parent_lines)
    for row in ordered:
        if row["line"] not in parent_lines:
            continue
        parent = by_line[parent_lines[row["line"]]]
        if parent["line"] in invalid:
            fail(row, "parent_row_key", f"Parent row {parent['row_key']} has errors.")
        if row["line"] in invalid:
            continue
        if row["derivation"] == Specimen.Kind.ALIQUOT:
            for item in parent.get("fields", ()):
                if item["inherit"]:
                    row.setdefault("fields", []).append(item)
            for column in ("specimen_type", "unit"):
                if row[column] != parent[column]:
                    fail(row, column, "An aliquot uses its parent's specimen type and unit.")
        for column in INHERITED_COLUMNS:
            if column in parent:
                row[column] = parent[column]
        if row["derivation"] == Specimen.Kind.ALIQUOT and "processing_method" in parent:
            row["processing_method"] = parent["processing_method"]
        if "procedure_reference" in row:
            row["derivation_procedure"] = row["procedure_reference"]
        elif "procedure_reference" in parent:
            row["procedure_reference"] = parent["procedure_reference"]
    for group in cyclic:
        for row in group:
            fail(row, "parent_row_key", "This row's ancestry contains a cycle.")


def reconciliation_rows(batch):
    """Compare the exact validated amounts, including after registration."""
    if not batch.is_valid or not LINEAGE_SCHEMA <= batch.schema_version <= SCHEMA_VERSION:
        return []
    counts = Counter()
    amounts = defaultdict(lambda: Decimal(0))
    families = set()
    roots = {row["row_key"]: row.get("parent_row_key") for row in batch.normalized_rows}
    # Collapse paths once so deeply nested families stay cheap to count.
    for row in batch.normalized_rows:
        key = row["row_key"]
        parent = row.get("parent_row_key")
        if parent:
            path = [key]
            while roots[parent]:
                path.append(parent)
                parent = roots[parent]
            for member in path:
                roots[member] = parent
            families.add(parent)

        specimen_type, unit = row["specimen_type"]["code"], row["unit"]["code"]
        counts["Specimen type", specimen_type] += 1
        counts["Lineage", Specimen.Kind(row.get("derivation", Specimen.Kind.PRIMARY)).label] += 1
        counts["Collection", row.get("collection_code", {}).get("code", "")] += 1
        counts["Box", row.get("position", {}).get("box", "")] += 1
        amounts[specimen_type, unit] += Decimal(row["quantity"])

    return [
        ("Families", "", "", len(families), ""),
        *((group, key, "", count, "") for (group, key), count in sorted(counts.items())),
        *(
            ("Amount by type and unit", key, unit, "", format(amount, "f"))
            for (key, unit), amount in sorted(amounts.items())
        ),
    ]


def validate_import(*, actor, csv_bytes, filename=""):
    """Validate an upload and keep the normalized result; nothing is registered."""
    require_role(actor, *OPERATE_ROLES)
    if not isinstance(csv_bytes, bytes):
        raise _error("Upload a CSV file.", "invalid_import", "file")
    digest = hashlib.sha256(csv_bytes).hexdigest()
    rows, problems = parse(csv_bytes)
    now = tz.now()
    normalized, errors = (
        [],
        [{"line": None, "row_key": "", "column": "", "message": p} for p in problems],
    )
    seen_keys, seen_positions = {}, {}
    identifiers = _identifier_checks(rows)
    headers = [key for key in rows[0][1] if key.startswith(FIELD_PREFIX)] if rows else []
    definitions = field_columns() if headers else {}
    fields = {key: definitions.get(key) for key in headers}
    catalogues = {}
    for column, model in DETAIL_CATALOGUES.items():
        codes = {row[column].upper() for _, row in rows if row.get(column)}
        if codes:
            catalogues[column] = model.objects.in_bulk(codes, field_name="code")
    for line, row in rows:
        out, row_errors = _validate_row(
            line, row, now, seen_keys, seen_positions, identifiers, catalogues, fields
        )
        normalized.append(out)
        errors.extend(row_errors)
    # Match a code only within the collection's governing study. Children copy the
    # resolved identity and name from their parent in _resolve_lineage.
    plans = visits.choices(
        actor, {row["collection_code"]["id"] for row in normalized if row.get("collection_code")}
    )
    for (_, raw), row in zip(rows, normalized, strict=True):
        if raw.get("parent_row_key"):
            continue
        collection = row.get("collection_code")
        options = plans.get(UUID(collection["id"]), ()) if collection else ()
        code = raw.get("visit_code", "").upper()
        if code:
            visit = next((v for v in options if v.code == code), None)
            if not visit:
                errors.append(
                    {
                        "line": row["line"],
                        "row_key": row["row_key"],
                        "column": "visit_code",
                        "message": f"Unknown or retired visit {_shown(code)} for this collection.",
                    }
                )
            else:
                row["visit_code"] = {
                    "id": str(visit.id),
                    "revision": visit.revision,
                    "code": visit.code,
                }
                row["visit_label"] = visit.name
        if (code or options) and raw.get("visit_label"):
            errors.append(
                {
                    "line": row["line"],
                    "row_key": row["row_key"],
                    "column": "visit_label",
                    "message": "Use visit_code and leave visit_label blank for a planned visit.",
                }
            )
    _resolve_lineage(rows, normalized, errors, seen_keys)
    errors.sort(key=lambda error: error["line"] or 0)
    warnings = []
    prior = ImportBatch.objects.filter(sha256=digest).aggregate(
        validated_at=Max("recorded_at"), registered_at=Max("commit__recorded_at")
    )
    zone = tz.get_default_timezone()
    if prior["registered_at"]:
        when = format_recorded_time(prior["registered_at"], zone)
        warnings.append(
            f"Specimens from this file were last registered on {when}. "
            "Register again only if these are separate specimens."
        )
    elif prior["validated_at"]:
        when = format_recorded_time(prior["validated_at"], zone)
        warnings.append(f"The same file was last validated on {when}.")
    with transaction.atomic():
        batch = ImportBatch.objects.create(
            actor=actor,
            recorded_at=now,
            filename=(filename or "")[:160],
            sha256=digest,
            schema_version=SCHEMA_VERSION,
            row_count=len(normalized),
            normalized_rows=normalized,
            errors=errors[:MAX_ERRORS],
            error_count=len(errors),
            warnings=warnings,
            expires_at=now + EXPIRY,
        )
        record_event(
            actor=actor,
            action="specimens.import_validated",
            obj=batch,
            after={"rows": len(normalized), "errors": len(errors), "sha256": digest},
            reason="Import file validated",
        )
    return batch


def _registration(row, actor):
    return Registration(
        specimen_type_id=row["specimen_type"]["id"],
        container_type_id=row["container_type"]["id"],
        quantity=Decimal(row["quantity"]),
        supplied_text=row.get("supplied_text", row["quantity"]),
        unit_id=row["unit"]["id"],
        collected_at=datetime.fromisoformat(row["collected_at"]),
        processing_started_at=datetime.fromisoformat(row["processing_started_at"])
        if row.get("processing_started_at")
        else None,
        processing_completed_at=datetime.fromisoformat(row["processing_completed_at"])
        if row.get("processing_completed_at")
        else None,
        participant_id=(row.get("participant_code") or {}).get("id"),
        collection_id=(row.get("collection_code") or {}).get("id"),
        collection_method_id=row.get("collection_method", {}).get("id"),
        additive_id=row.get("additive", {}).get("id"),
        processing_method_id=row.get("processing_method", {}).get("id"),
        procedure_reference=row.get("procedure_reference", ""),
        visit_label="" if row.get("visit_code") else row.get("visit_label", ""),
        visit_id=UUID(row["visit_code"]["id"]) if row.get("visit_code") else None,
        detail_revisions={"visit_id": row["visit_code"]["revision"]}
        if row.get("visit_code")
        else {},
        baseline_thaws=row.get("baseline_thaws"),
        custodian_id=actor.pk,
        position_id=(row.get("position") or {}).get("id"),
        field_values=tuple(
            FieldInput(UUID(item["id"]), item["revision"], item["value"])
            for item in row.get("fields", ())
        ),
        identifiers=tuple(
            IdentifierInput(item["id"], item["revision"], item["value"])
            for item in row.get("identifiers", ())
        ),
    )


def quantity_recheck_message(batch):
    # Earlier previews kept at most 80 characters, and the file itself was discarded.
    if batch.schema_version < 3:
        for row in batch.normalized_rows:
            if len(row.get("supplied_text", "")) == 80:
                return (
                    f"{batch.line_label} {row['line']} ({row['row_key']}): this earlier validation "
                    "may have shortened the quantity text. Upload the original CSV to check it "
                    "again before registering these specimens."
                )
    return ""


@storage.operation()
def commit_import(*, actor, batch_id, expected_sha256, reason, incoming_shipment_id=None):
    """Register every row of a valid, unexpired batch, or nothing. Idempotent per batch.

    `incoming_shipment_id` names the open incoming shipment the specimens arrived in; the links
    commit with the rows (specimens.arrivals). A repeated commit returns the first one unchanged.
    """
    require_role(actor, *OPERATE_ROLES)
    reason = need_reason(reason)
    storage.lock_gate()
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    if batch.actor_id != actor.pk and not has_role(actor, *MANAGE_ROLES):
        raise PermissionDenied("Only the person who validated the file or a manager commits it.")
    existing = ImportCommit.objects.filter(batch=batch).first()
    if existing is not None:
        return existing
    if batch.schema_version > SCHEMA_VERSION:
        # An older worker must never turn a richer preview into a partial registration.
        raise _error(NEWER_FORMAT, "invalid_import")
    if expected_sha256 != batch.sha256:
        raise _error("This is not the file that was validated.", "invalid_import")
    if batch.total_errors or not batch.row_count:
        raise _error("Correct the errors and validate the file again.", "invalid_import")
    now = tz.now()
    if batch.expires_at < now:
        raise _error(
            "The validation expired after 24 hours. Upload the file again.", "invalid_import"
        )
    recheck = quantity_recheck_message(batch)
    if recheck:
        raise _error(recheck, "invalid_import")
    # The gate also serializes catalogue edits. An unused code can have changed hands
    # since validation. Refuse the entire file before creating any specimens in that case.
    problems = []
    details = {}
    for column, model in DETAIL_CATALOGUES.items():
        references = [row for row in batch.normalized_rows if row.get(column)]
        if not references:
            continue
        codes = {row[column]["code"] for row in references}
        current = model.objects.filter(is_active=True).in_bulk(codes, field_name="code")
        details.update({(model, str(entry.pk)): entry for entry in current.values()})
        for row in references:
            ref = row[column]
            entry = current.get(ref["code"])
            if entry is None or str(entry.pk) != ref["id"]:
                problems.append(
                    f"{batch.line_label} {row['line']} ({row['row_key']}): "
                    f"{column}: {ref['code']} changed or is inactive."
                )
    if problems:
        raise ValidationError(
            [
                ValidationError(message, code="invalid_import")
                for message in (
                    "Nothing was registered. Validate the file again.",
                    *problems[:MAX_ERRORS],
                )
            ]
        )
    lines = {row["row_key"]: row["line"] for row in batch.normalized_rows}
    ordered, _ = _lineage_order(
        batch.normalized_rows,
        {
            row["line"]: lines[row["parent_row_key"]]
            for row in batch.normalized_rows
            if row.get("parent_row_key")
        },
    )
    plans = visits.choices(
        actor, {row["collection_code"]["id"] for row in ordered if row.get("collection_code")}
    )
    created_by_key = {}
    for row in ordered:
        key = row["row_key"]
        parent_key = row.get("parent_row_key")
        imported_origin = None
        if parent_key:
            parent = created_by_key.get(parent_key)
            if parent is None:
                problems.append(
                    f"{batch.line_label} {row['line']} ({key}): Parent row {parent_key} failed."
                )
                continue
            imported_origin = (
                batch,
                parent,
                row["derivation"],
                row.get("derivation_procedure", ""),
            )
        try:
            with transaction.atomic():
                data = _registration(row, actor)
                specimen = register_in_operation(
                    actor=actor,
                    data=data,
                    detail_entries=details,
                    visit_choices=plans,
                    imported_origin=imported_origin,
                    occurred_at=now,
                    reason=f"{reason} (import row {row['row_key']})",
                )
        except ValidationError as exc:
            columns = {
                item.field: f"{prefix}{ref['code']}: "
                for items, refs, prefix in (
                    (data.identifiers, row.get("identifiers", ()), IDENTIFIER_PREFIX),
                    (data.field_values, row.get("fields", ()), FIELD_PREFIX),
                )
                for item, ref in zip(items, refs, strict=True)
            }
            columns.update(visit_id="visit_code: ", visit_label="visit_label: ")
            column = next((columns[k] for k in getattr(exc, "error_dict", {}) if k in columns), "")
            problems.append(
                f"{batch.line_label} {row['line']} ({row['row_key']}): "
                f"{column}{' '.join(exc.messages)}"
            )
            continue
        created_by_key[key] = specimen
    if problems:
        raise ValidationError(
            [
                ValidationError(message, code="invalid_import")
                for message in (
                    "Nothing was registered. Something changed since validation:",
                    *problems,
                )
            ]
        )
    created = [created_by_key[row["row_key"]] for row in batch.normalized_rows]
    shipment = arrivals.link(actor, incoming_shipment_id, created, import_batch_id=batch.pk)
    commit = ImportCommit.objects.create(
        batch=batch,
        actor=actor,
        recorded_at=now,
        reason=reason,
        specimen_ids=[str(s.pk) for s in created],
    )
    record_event(
        actor=actor,
        action="specimens.import_committed",
        obj=batch,
        after={
            "rows": len(created),
            "accessions": [s.accession for s in created],
            "commit": str(commit.pk),
            **({"incoming_shipment": shipment} if shipment else {}),
        },
        reason=reason,
    )
    return commit
