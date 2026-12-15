"""Authorized pages and downloads for incoming shipments."""

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.forms.utils import pretty_name
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.roles import has_role, staff_role_required
from core.attachments import download_response
from core.audit import history_page
from core.grids import active_filters, export_error_response
from core.models import Attachment
from core.timezones import format_recorded_time

from . import incoming_documents as documents
from . import incoming_register
from . import incoming_services as services
from .incoming_forms import (
    IncomingCorrectionForm,
    IncomingDiscrepancyForm,
    IncomingReceiptForm,
    IncomingResolutionForm,
    IncomingVerificationForm,
)
from .incoming_models import IncomingDiscrepancy, IncomingReceiptAttachment, IncomingShipment
from .incoming_services import record_incoming_shipment
from .request_views import _action, _files, _post
from .services import MANAGE_ROLES, OPERATE_ROLES, READ_ROLES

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
    # The version first: a correction's other changes are made to it.
    "receipt_version": "Receipt version",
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
    "verified_at": "Verified at",
    "verification_note": "Verification note",
    "discrepancy": "Discrepancy",
    "discrepancy_kind": "Kind",
    "discrepancy_reference": "Sender's specimen reference",
    "discrepancy_specimen": "Registered specimen",
    "discrepancy_note": "Note",
    "discrepancies_resolved": "Discrepancies resolved",
    "verification": "Verification",
}
HISTORY_TITLES = {
    "distribution.incoming_shipment_recorded": "Incoming shipment recorded",
    "distribution.incoming_specimens_linked": "Specimens registered from it",
    "distribution.incoming_verification_recorded": "Verification recorded",
    "distribution.incoming_discrepancy_recorded": "Discrepancy recorded",
    "distribution.incoming_discrepancy_resolved": "Discrepancy resolved",
    "distribution.incoming_shipment_closed": "Incoming shipment closed",
    "distribution.incoming_receipt_corrected": "Receipt corrected",
    "distribution.incoming_report_generated": "Verification report generated",
}
VERIFICATION_STATES = {
    "carried": "Carried to the corrected version",
    "needs_verifying": "To verify again",
}
PLAIN_HISTORY_KEYS = {
    "specimens_registered",
    "import",
    "verification_note",
    "discrepancy",
    "discrepancy_reference",
    "discrepancy_specimen",
    "discrepancy_note",
    "discrepancies_resolved",
    "receipt_version",
}
SPECIMENS_PER_PAGE = 100


def history_value(key, value):
    if value is None:
        return ""
    if key == "attachments":
        return ", ".join(file["name"] for file in value)
    if key == "specimens":
        return ", ".join(value)
    if key in PLAIN_HISTORY_KEYS:
        return str(value)
    if key in ("received_at", "verified_at"):
        return format_recorded_time(value)
    if key == "discrepancy_kind":
        return dict(IncomingDiscrepancy.Kind.choices).get(value, value)
    if key == "status":
        return dict(IncomingShipment.Status.choices).get(value, value)
    if key == "verification":
        return VERIFICATION_STATES.get(value, value)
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
    verification = services.current_verification(shipment)
    discrepancies = list(
        shipment.discrepancies.select_related("specimen", "recorded_by", "resolution__resolved_by")
    )
    for discrepancy in discrepancies:
        discrepancy.recorded_time = format_recorded_time(discrepancy.recorded_at)
        discrepancy.resolution_record = getattr(discrepancy, "resolution", None)
        if discrepancy.resolution_record:
            discrepancy.resolved_time = format_recorded_time(
                discrepancy.resolution_record.resolved_at
            )
        discrepancy.resolve_url = (
            reverse("distribution:incoming-discrepancy-resolve", args=[shipment.pk, discrepancy.pk])
            if can_operate and is_open and not discrepancy.resolution_record
            else None
        )
    operate = can_operate and is_open
    close_reason = services.close_reason(shipment) if operate else ""
    report_blocker = services.report_blocker(shipment)
    versions = services.receipt_versions(shipment)
    verified_versions = set(shipment.verifications.values_list("receipt_id", flat=True))
    for version in versions:
        version.recorded_time = format_recorded_time(version.recorded_at)
        version.is_verified = version.pk in verified_versions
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
            "verification": verification,
            "verified_at": format_recorded_time(verification.verified_at) if verification else "",
            "discrepancies": discrepancies,
            "unresolved": sum(1 for d in discrepancies if not d.resolution_record),
            "blockers": services.close_blockers(shipment) if is_open else [],
            "verify_url": reverse("distribution:incoming-shipment-verify", args=[shipment.pk])
            if operate and verification is None
            else None,
            "discrepancy_url": reverse(
                "distribution:incoming-discrepancy-create", args=[shipment.pk]
            )
            if operate
            else None,
            "close_url": reverse("distribution:incoming-shipment-close", args=[shipment.pk])
            if operate and not close_reason
            else None,
            "close_reason": close_reason,
            "report_url": reverse("distribution:incoming-shipment-report", args=[shipment.pk]),
            "report_blocker": report_blocker,
            "correct_url": reverse("distribution:incoming-receipt-correct", args=[shipment.pk])
            if has_role(request.user, *MANAGE_ROLES)
            else None,
            "versions": versions if len(versions) > 1 else [],
            "history": history,
            "changes": [
                (event, HISTORY_TITLES.get(event.action, "Incoming shipment changed"), changes)
                for event in reversed(history)
                for changes in [history_changes(event)]
            ],
        },
    )


def _shipment_facts(shipment):
    receipt = shipment.receipt
    return [
        ("Incoming shipment", shipment.number),
        ("Sending institution", str(receipt.institution)),
        ("Sender's reference", receipt.sender_reference),
        ("Received at", format_recorded_time(receipt.received_at)),
    ]


def _shipment(pk):
    return get_object_or_404(IncomingShipment.objects.select_related("receipt__institution"), pk=pk)


def _not_open(shipment):
    if shipment.status == IncomingShipment.Status.OPEN:
        return ""
    status = shipment.get_status_display().lower()
    return f"{shipment.number} is {status}. Nothing more can be recorded on it."


@staff_role_required(*OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def verify(request, pk):
    shipment = _shipment(pk)
    back = reverse(DETAIL, args=[shipment.pk])
    title = "Record verification"
    blocked = _not_open(shipment)
    if not blocked and services.current_verification(shipment) is not None:
        blocked = f"The verification of {shipment.number} is already recorded."
    return _action(
        request,
        IncomingVerificationForm(
            _post(request), initial={"expected_version": shipment.receipt.version}
        ),
        title=title,
        submit="Record verification",
        back_url=back,
        crumbs=[(TITLE, reverse(LIST)), (shipment.number, back), (title, None)],
        run=lambda data: services.record_verification(
            actor=request.user, shipment_id=shipment.pk, **data
        ),
        success=f"Recorded the verification of {shipment.number}.",
        done_url=back,
        blocked=blocked,
        facts=[
            *_shipment_facts(shipment),
            ("Receipt version", str(shipment.receipt.version)),
            (
                "Packages expected / received",
                f"{shipment.receipt.packages_expected} / {shipment.receipt.packages_received}",
            ),
            (
                "Specimens expected / received",
                f"{shipment.receipt.specimens_expected} / {shipment.receipt.specimens_received}",
            ),
        ],
        notes=[
            "Record this once you have checked the containers and specimen labels against the "
            "sender's manifest. Record each difference found as a discrepancy."
        ],
    )


@staff_role_required(*OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def discrepancy_create(request, pk):
    shipment = _shipment(pk)
    back = reverse(DETAIL, args=[shipment.pk])
    title = "Record discrepancy"
    return _action(
        request,
        IncomingDiscrepancyForm(
            _post(request),
            shipment=shipment,
            initial={"expected_version": shipment.receipt.version},
        ),
        title=title,
        submit="Record discrepancy",
        back_url=back,
        crumbs=[(TITLE, reverse(LIST)), (shipment.number, back), (title, None)],
        run=lambda data: services.record_discrepancy(
            actor=request.user, shipment_id=shipment.pk, **data
        ),
        success=lambda discrepancy: f"Recorded {discrepancy.label.lower()} on {shipment.number}.",
        done_url=back,
        blocked=_not_open(shipment),
        facts=[*_shipment_facts(shipment), ("Receipt version", str(shipment.receipt.version))],
        notes=[
            "Name the specimen by the sender's reference, the registered specimen, or both. "
            "Recording a discrepancy changes no specimen; to hold an affected specimen, place a "
            "hold from its record."
        ],
    )


@staff_role_required(*OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def discrepancy_resolve(request, pk, discrepancy):
    shipment = _shipment(pk)
    record = get_object_or_404(
        IncomingDiscrepancy.objects.select_related("specimen", "recorded_by"),
        shipment=shipment,
        pk=discrepancy,
    )
    back = reverse(DETAIL, args=[shipment.pk])
    title = "Resolve discrepancy"
    blocked = _not_open(shipment)
    if not blocked and hasattr(record, "resolution"):
        blocked = f"{record.label} is already resolved."
    return _action(
        request,
        IncomingResolutionForm(_post(request)),
        title=title,
        submit="Resolve discrepancy",
        back_url=back,
        crumbs=[(TITLE, reverse(LIST)), (shipment.number, back), (title, None)],
        run=lambda data: services.resolve_discrepancy(
            actor=request.user,
            shipment_id=shipment.pk,
            discrepancy_id=record.pk,
            reason=data["reason"],
        ),
        success=f"Resolved {record.label.lower()} on {shipment.number}.",
        done_url=back,
        blocked=blocked,
        facts=[
            ("Incoming shipment", shipment.number),
            ("Discrepancy", record.label),
            ("Kind", record.get_kind_display()),
            ("Specimen", services.discrepancy_subject(record)),
            ("Note", record.note),
            (
                "Recorded",
                f"{format_recorded_time(record.recorded_at)} by {_name(record.recorded_by)}",
            ),
        ],
    )


def _name(user):
    return user.get_full_name() or user.get_username()


@staff_role_required(*OPERATE_ROLES)
@require_POST
def close(request, pk):
    shipment = _shipment(pk)
    try:
        services.close_incoming_shipment(actor=request.user, shipment_id=shipment.pk)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, f"Closed {shipment.number}.")
    return redirect(DETAIL, pk=shipment.pk)


@staff_role_required(*MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def correct(request, pk):
    shipment = get_object_or_404(
        IncomingShipment.objects.select_related("receipt__institution"), pk=pk
    )
    back = reverse(DETAIL, args=[shipment.pk])
    title = "Correct receipt"
    form = IncomingCorrectionForm(_post(request), _files(request), receipt=shipment.receipt)

    def run(data):
        values = dict(data)
        expected = values.pop("expected_revision")
        return services.correct_incoming_receipt(
            actor=request.user, shipment_id=shipment.pk, expected_version=expected, **values
        )

    def success(corrected):
        message = (
            f"Corrected the receipt of {corrected.number} (version {corrected.receipt.version})."
        )
        if services.current_verification(corrected) is None:
            message += " Verify the corrected version"
            message += (
                " before the shipment can close."
                if corrected.status == IncomingShipment.Status.OPEN
                else "."
            )
        return message

    return _action(
        request,
        form,
        title=title,
        submit="Save corrected version",
        back_url=back,
        crumbs=[(TITLE, reverse(LIST)), (shipment.number, back), (title, None)],
        run=run,
        success=success,
        done_url=back,
        revision=lambda: (
            IncomingShipment.objects.select_related("receipt").get(pk=shipment.pk).receipt.version
        ),
        facts=[
            ("Incoming shipment", shipment.number),
            ("Status", shipment.get_status_display()),
            ("Receipt version", str(shipment.receipt.version)),
        ],
        notes=[
            "The correction is saved as a new version with your reason; the earlier version and "
            "its verification stay in the history. If it changes anything staff verified (the "
            "sender, the sender's reference, a count or the files), the corrected version must be "
            "verified again and a closed shipment reopens until it is verified and closed again."
        ],
    )


@staff_role_required(*READ_ROLES)
@require_GET
def report_pdf(request, pk):
    shipment = _shipment(pk)
    back = reverse(DETAIL, args=[shipment.pk])
    try:
        shipment, pdf = documents.render_verification_report(
            actor=request.user, shipment_id=shipment.pk
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    except OSError:
        messages.error(request, "The verification report cannot be produced on this server now.")
        return redirect(back)
    response = HttpResponse(pdf, content_type="application/pdf")
    filename = f"verification-report-{shipment.number}-v{shipment.receipt.version}.pdf"
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    response["Cache-Control"] = "no-store"
    return response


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
