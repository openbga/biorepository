"""CSV downloads of the storage lists and recorded emergency transfer moves.

Cells are UTF-8 CSV; text that a spreadsheet would read as a formula is prefixed with an
apostrophe; numbers are written as exact decimals with the unit in the column header. An export
over EXPORT_CAP rows is refused rather than truncated. Each export records who downloaded which
selection and how many rows, never the file itself.
"""

import csv
import io
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import QueryDict

from accounts.roles import require_role
from core.models import AuditEvent

from .lists import CATALOGUE_SPECS, SPECS, filtered, ordered
from .services import READ_ROLES

EXPORT_CAP = 10000
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, Decimal)):
        return str(value)
    text = str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def _data(filters):
    if isinstance(filters, QueryDict):
        return filters
    if not isinstance(filters, dict):
        raise ValidationError("Filters must be a mapping.", code="invalid")
    data = QueryDict(mutable=True)
    for key, value in filters.items():
        data[key] = "" if value is None else str(getattr(value, "pk", value))
    return data


def _export(*, actor, spec, filters, sort, label):
    require_role(actor, *READ_ROLES)
    data = _data(filters)
    allowed = set(spec.form_class().fields) - {"per_page", "sort"}
    unknown = {k for k in data if k not in allowed and k not in ("page", "per_page", "sort")}
    if unknown:
        raise ValidationError("Unknown filter: " + ", ".join(sorted(unknown)), code="invalid")
    form, queryset = filtered(spec, data)
    if form.errors:
        raise ValidationError("These filters cannot be applied.", code="invalid")
    queryset = ordered(spec, queryset, sort)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([header for header, _ in spec.export_columns])
    total = 0
    for total, row in enumerate(queryset[: EXPORT_CAP + 1].iterator(), start=1):
        if total > EXPORT_CAP:
            raise ValidationError(
                f"Exports are limited to {EXPORT_CAP:,} rows. Narrow the filters and export again.",
                code="export_limit",
            )
        writer.writerow([safe_cell(getter(row)) for _, getter in spec.export_columns])
    selection = {k: data.get(k) for k in sorted(data) if data.get(k) and k not in {"page", "sort"}}
    with transaction.atomic():
        AuditEvent.objects.create(
            actor=actor,
            action="storage.exported",
            object_type="storage.export",
            object_id=label,
            after={"kind": label, "filters": selection, "sort": sort, "rows": total},
        )
    return buffer.getvalue().encode("utf-8")


def export_storage(*, actor, kind, filters, sort=None):
    """CSV of a storage register, including container transfers."""
    if kind not in SPECS:
        raise ValidationError("Choose a storage register.", code="invalid")
    spec = SPECS[kind]
    return _export(
        actor=actor, spec=spec, filters=filters, sort=sort or spec.default_sort, label=kind
    )


def export_catalogue(*, actor, kind, filters, sort="code"):
    if kind not in CATALOGUE_SPECS:
        raise ValidationError("Unknown catalogue.", code="invalid")
    return _export(actor=actor, spec=CATALOGUE_SPECS[kind], filters=filters, sort=sort, label=kind)


def export_transfer_moves(*, actor, transfer):
    require_role(actor, *READ_ROLES)
    items = sorted(
        transfer.items.select_related("move", "returned__move"),
        key=lambda item: item.move.from_path["slot"],
    )
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(
        [
            "Transfer",
            "Rack or shelf",
            "Original unit",
            "Original slot",
            "Destination unit",
            "Destination slot",
            "Moved at (UTC)",
            "Returned",
            "Return unit",
            "Return slot",
            "Returned at (UTC)",
        ]
    )
    for item in items:
        move = item.move
        returned = item.returned.move if hasattr(item, "returned") else None
        row = (
            transfer.number,
            move.from_path["nodes"][0]["code"],
            move.from_path["unit"]["code"],
            move.from_path["slot"],
            move.to_path["unit"]["code"],
            move.to_path["slot"],
            move.occurred_at.isoformat(),
            returned is not None,
            returned.to_path["unit"]["code"] if returned else None,
            returned.to_path["slot"] if returned else None,
            returned.occurred_at.isoformat() if returned else None,
        )
        writer.writerow([safe_cell(value) for value in row])
    AuditEvent.objects.create(
        actor=actor,
        action="storage.exported",
        object_type="storage.export",
        object_id="transfer-moves",
        after={"kind": "transfer-moves", "transfer": transfer.number, "rows": len(items)},
    )
    return buffer.getvalue().encode("utf-8")
