"""A single filtered selection for the incoming shipment register and its CSV."""

from django.core.exceptions import ValidationError
from django.db import transaction

from accounts.roles import require_role
from core.audit import record_event
from core.grids import GridRequest
from core.register_dates import on_local_dates
from core.timezones import format_recorded_time

from .exports import MAX_ROWS, register_csv
from .incoming_forms import IncomingRegisterFilter
from .incoming_models import IncomingShipment
from .models import OutputRecord
from .services import READ_ROLES

SORTS = {
    "number": "id",
    "status": "status",
    "institution": "receipt__institution__code",
    "reference": "receipt__sender_reference",
    "received": "receipt__received_at",
    "tracking": "receipt__tracking",
    "packages_expected": "receipt__packages_expected",
    "packages_received": "receipt__packages_received",
    "specimens_expected": "receipt__specimens_expected",
    "specimens_received": "receipt__specimens_received",
}

CSV_COLUMNS = (
    ("Incoming shipment", lambda shipment: shipment.number),
    ("Status", lambda shipment: shipment.get_status_display()),
    ("Sending institution", lambda shipment: str(shipment.receipt.institution)),
    ("Sender's reference", lambda shipment: shipment.receipt.sender_reference),
    ("Received at", lambda shipment: format_recorded_time(shipment.receipt.received_at)),
    ("Tracking number", lambda shipment: shipment.receipt.tracking),
    ("Packages expected", lambda shipment: shipment.receipt.packages_expected),
    ("Packages received", lambda shipment: shipment.receipt.packages_received),
    ("Specimens expected", lambda shipment: shipment.receipt.specimens_expected),
    ("Specimens received", lambda shipment: shipment.receipt.specimens_received),
)


def selection(params):
    grid = GridRequest.parse(params, SORTS, "-received")
    form = IncomingRegisterFilter(params)
    if not form.is_valid():
        return form, grid, IncomingShipment.objects.none()
    filters = form.cleaned_data
    rows = IncomingShipment.objects.select_related("receipt__institution")
    if filters["status"]:
        rows = rows.filter(status=filters["status"])
    if filters["institution"]:
        rows = rows.filter(receipt__institution=filters["institution"])
    return (
        form,
        grid,
        on_local_dates(
            rows, "receipt__received_at", filters["received_from"], filters["received_to"]
        ),
    )


def selection_params(form, grid):
    query = {name: form.data[name] for name in form.fields if form.cleaned_data[name]}
    return {**query, "sort": grid.sort}


def export_incoming_shipments(*, actor, params):
    require_role(actor, *READ_ROLES)
    form, grid, rows = selection(params)
    if not form.is_valid():
        raise ValidationError(
            "These filters cannot be applied. Correct them, then export.", code="invalid_filters"
        )
    if params.keys() - (form.fields.keys() | {"sort", "page", "per_page"}):
        raise ValidationError("Unknown filter.", code="invalid")

    content, total = register_csv(grid.ordered(rows, SORTS), CSV_COLUMNS, limit=MAX_ROWS)
    filters = selection_params(form, grid)
    details = {"list": "incoming-shipments", "sort": filters.pop("sort"), "filters": filters}
    with transaction.atomic():
        record = OutputRecord.objects.create(
            kind=OutputRecord.Kind.EXPORT, actor=actor, count=total, details=details
        )
        record_event(
            actor=actor,
            action="distribution.exported",
            obj=record,
            after={**details, "rows": total},
            reason="Download",
        )
    return content
