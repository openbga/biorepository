"""Authorized pages and downloads for incoming shipments."""

from django import forms
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.forms.utils import pretty_name
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import has_role, staff_role_required
from core.attachments import download_response
from core.audit import history_page
from core.grids import active_filters, export_error_response
from core.models import Attachment
from core.timezones import format_recorded_time

from . import incoming_register
from .incoming_forms import IncomingReceiptForm
from .incoming_models import IncomingReceiptAttachment, IncomingShipment
from .incoming_services import record_incoming_shipment
from .request_views import _action, _files, _post
from .services import OPERATE_ROLES, READ_ROLES

LIST = "distribution:incoming-shipment-list"
DETAIL = "distribution:incoming-shipment-detail"
TITLE = "Incoming shipments"


@staff_role_required(*READ_ROLES)
@require_GET
def register(request):
    try:
        form, grid, rows = incoming_register.selection(request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page = grid.page(rows, incoming_register.SORTS)
    chips = active_filters(request, form) if form.is_valid() else []
    for shipment in page:
        shipment.arrival_time = format_recorded_time(shipment.receipt.received_at)
    limit = incoming_register.MAX_ROWS
    too_many = page.paginator.count > limit
    export_url = None
    if form.is_valid() and not too_many:
        export_url = reverse(
            "distribution:incoming-shipment-export",
            query=incoming_register.selection_params(form, grid),
        )
    can_create = has_role(request.user, *OPERATE_ROLES)
    return render(
        request,
        "distribution/incoming/list.html",
        {
            "page_title": TITLE,
            "page_obj": page,
            "filter_form": form,
            "inline": [form["status"], form["institution"]],
            "more": [form["received_from"], form["received_to"]],
            "more_open": any(request.GET.get(key) for key in ("received_from", "received_to")),
            "active_filters": chips,
            "sort": grid.sort,
            "export_url": export_url,
            "exceeded_export_limit": f"{limit:,}" if too_many else None,
            "create_url": reverse("distribution:incoming-shipment-create") if can_create else None,
            "create_label": "New incoming shipment",
        },
    )


@staff_role_required(*OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def create(request):
    back = reverse(LIST)
    title = "New incoming shipment"
    form = IncomingReceiptForm(_post(request), _files(request))
    return _action(
        request,
        form,
        title=title,
        submit="Record receipt",
        back_url=back,
        crumbs=[(TITLE, back), (title, None)],
        run=lambda data: record_incoming_shipment(actor=request.user, **data),
        success=lambda shipment: f"Recorded the receipt of {shipment.number}.",
        done_url=lambda shipment: reverse(DETAIL, args=[shipment.pk]),
    )


HISTORY_LABELS = {
    "status": "Status",
    "institution": "Sending institution",
    **{
        name: field.label or pretty_name(name)
        for name, field in IncomingReceiptForm.base_fields.items()
        if name not in ("institution", "attachments")
    },
    "attachments": "Attachments",
    "specimens_registered": "Specimens registered",
    "specimens": "Specimens",
    "import": "Import",
}
HISTORY_TITLES = {
    "distribution.incoming_shipment_recorded": "Incoming shipment recorded",
    "distribution.incoming_specimens_linked": "Specimens registered from it",
}
SPECIMENS_PER_PAGE = 100


def history_value(key, value):
    if value is None:
        return ""
    if key == "attachments":
        return ", ".join(file["name"] for file in value)
    if key == "specimens":
        return ", ".join(value)
    if key in ("specimens_registered", "import"):
        return str(value)
    if key == "received_at":
        return format_recorded_time(value)
    if key == "status":
        return dict(IncomingShipment.Status.choices).get(value, value)
    field = IncomingReceiptForm.base_fields[key]
    if key == "institution" or not isinstance(field, forms.ChoiceField):
        return str(value)
    return str(dict(field.choices).get(value, value))


def history_changes(event):
    """Changed values in the receipt form's order; keys this page does not know are left out."""
    return [
        (label, history_value(key, event.before.get(key)), history_value(key, event.after[key]))
        for key, label in HISTORY_LABELS.items()
        if key in event.after
    ]


@staff_role_required(*READ_ROLES)
@require_GET
def detail(request, pk):
    shipment = get_object_or_404(
        IncomingShipment.objects.select_related("receipt__institution", "receipt__recorded_by"),
        pk=pk,
    )
    receipt = shipment.receipt
    history = history_page(shipment, request.GET.get("history_page"))
    links = shipment.specimen_links.select_related(
        "specimen__specimen_type", "import_batch", "linked_by"
    ).defer("import_batch__normalized_rows", "import_batch__errors", "import_batch__warnings")
    specimens = Paginator(links, SPECIMENS_PER_PAGE).get_page(request.GET.get("specimens_page"))
    for link in specimens:
        link.linked_time = format_recorded_time(link.linked_at)
    can_operate = has_role(request.user, *OPERATE_ROLES)
    is_open = shipment.status == IncomingShipment.Status.OPEN
    return render(
        request,
        "distribution/incoming/detail.html",
        {
            "page_title": shipment.number,
            "shipment": shipment,
            "receipt": receipt,
            "received_at": format_recorded_time(receipt.received_at),
            "recorded_at": format_recorded_time(receipt.recorded_at),
            "files": receipt.attachment_links.select_related("attachment").defer(
                "attachment__data"
            ),
            "specimens": specimens,
            "can_open_imports": can_operate,
            "register_url": reverse(
                "specimens:specimen-create", query={"incoming_shipment": shipment.pk}
            )
            if can_operate and is_open
            else None,
            "history": history,
            "changes": [
                (event, HISTORY_TITLES.get(event.action, "Incoming shipment changed"), changes)
                for event in reversed(history)
                for changes in [history_changes(event)]
            ],
        },
    )


@staff_role_required(*READ_ROLES)
@require_GET
def attachment(request, pk, link):
    record = get_object_or_404(IncomingReceiptAttachment, receipt__incomingshipment=pk, pk=link)
    return download_response(Attachment.objects.with_data().get(pk=record.attachment_id))


@staff_role_required(*READ_ROLES)
@require_GET
def export(request):
    try:
        content = incoming_register.export_incoming_shipments(
            actor=request.user, params=request.GET
        )
    except ValidationError as exc:
        return export_error_response(request, exc, list_route=LIST)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="incoming-shipments.csv"'
    response["Cache-Control"] = "no-store"
    return response
