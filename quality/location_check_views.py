"""Location check pages: register, CSV, record, list PDF, draw, complete and cancel."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import has_role, staff_role_required
from core.audit import events_for
from core.grids import active_filters, export_error_response

from . import deviation_services
from . import location_check_documents as documents
from . import location_check_exports as exports
from . import location_check_services as services
from .location_check_forms import (
    LocationCheckCancelForm,
    LocationCheckCompleteForm,
    LocationCheckCreateForm,
    apply_errors,
)
from .location_check_lists import (
    COLUMNS,
    applied_filters,
    check_selection,
    discrepancies_display,
    scope_units_display,
)
from .models import MAX_LOCATION_CHECK_SPECIMENS, LocationCheck

LIST_TITLE = "Location checks"


@staff_role_required(*services.READ_ROLES)
@require_GET
def location_check_list(request):
    try:
        grid, form, rows = check_selection(actor=request.user, params=request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page = grid.page(rows, COLUMNS)
    over_limit = page.paginator.count > exports.EXPORT_CAP
    export_url = None
    if form.is_valid() and not over_limit:
        selection = {**applied_filters(grid, form), "sort": grid.sort}
        export_url = reverse("quality:location-check-export", query=selection)
    for check in page:
        check.units_display = scope_units_display(check)
        check.discrepancies = discrepancies_display(check)
    return render(
        request,
        "quality/location_check_list.html",
        {
            "page_title": LIST_TITLE,
            "page_obj": page,
            "export_url": export_url,
            "exceeded_export_limit": f"{exports.EXPORT_CAP:,}" if over_limit else "",
            "filter_form": form,
            "inline": [form["status"]],
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": active_filters(request, form) if form.is_valid() else [],
            "filtered": bool(grid.query or request.GET.get("status")),
            "can_operate": has_role(request.user, *services.OPERATE_ROLES),
            "noun": "location checks",
        },
    )


@staff_role_required(*services.READ_ROLES)
@require_GET
def location_check_export(request):
    try:
        content = exports.export_checks(actor=request.user, params=request.GET)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route="quality:location-check-list")
    response = FileResponse(
        content,
        as_attachment=True,
        filename="location-checks.csv",
        content_type="text/csv; charset=utf-8",
    )
    response["Cache-Control"] = "no-store"
    return response


def _check(request, pk):
    try:
        return services.get_location_check(actor=request.user, check_id=pk)
    except LocationCheck.DoesNotExist:
        raise Http404 from None


def _crumbs(check=None, current=None):
    result = [(LIST_TITLE, reverse("quality:location-check-list"))]
    if check:
        result.append((check.number, reverse("quality:location-check-detail", args=[check.pk])))
    if current:
        result.append((current, ""))
    return result


def _specimen_rows(check, final):
    """The frozen sample in location order, with each specimen's recorded result if any."""
    results = {}
    if final is not None and final.outcome == "completed":
        results = {row["specimen_id"]: row for row in final.results}
    labels = services.RESULTS
    return [
        {
            **row,
            "result": results.get(row["specimen_id"]),
            "result_label": labels.get(results.get(row["specimen_id"], {}).get("result"), ""),
        }
        for row in check.specimens
    ]


@staff_role_required(*services.READ_ROLES)
@require_GET
def location_check_detail(request, pk):
    check = _check(request, pk)
    final = getattr(check, "finalization", None)
    completed = final is not None and final.outcome == "completed"
    can_operate = has_role(request.user, *services.OPERATE_ROLES)
    deviations = deviation_services.deviations(actor=request.user).filter(location_check=check)
    return render(
        request,
        "quality/location_check_detail.html",
        {
            "page_title": check.number,
            "check": check,
            "final": final,
            "completed": completed,
            "discrepancies": services.discrepancy_count(final.counts) if completed else None,
            "counts": [(label, final.counts.get(key, 0)) for key, label in services.RESULTS.items()]
            if completed
            else [],
            "rows": _specimen_rows(check, final),
            "units": scope_units_display(check),
            "can_operate": can_operate,
            "deviations": deviations.order_by("-created_at", "-pk"),
            "new_deviation_url": (
                reverse("quality:deviation-create", query={"location_check": check.pk})
                if can_operate
                else ""
            ),
            "toc": [
                ("draw-heading", "Draw"),
                ("specimens-heading", "Sampled specimens"),
                ("deviations-heading", "Deviations"),
                ("history-heading", "History"),
            ],
            "history": events_for(check).order_by("occurred_at", "pk"),
        },
    )


@staff_role_required(*services.READ_ROLES)
@require_GET
def location_check_pdf(request, pk):
    check = _check(request, pk)
    back = reverse("quality:location-check-detail", args=[check.pk])
    try:
        check, pdf = documents.render_check_list(actor=request.user, check_id=check.pk)
    except OSError:
        messages.error(request, "The check list PDF cannot be produced on this server right now.")
        return redirect(back)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="location-check-{check.number}.pdf"'
    response["Cache-Control"] = "no-store"
    return response


@staff_role_required(*services.OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def location_check_create(request):
    form = LocationCheckCreateForm(
        request.POST if request.method == "POST" else None, actor=request.user
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            check = services.create_location_check(
                actor=request.user,
                requested=data["requested"],
                unit_ids=[unit.pk for unit in data["units"]],
                registered_from=data["registered_from"],
                reason=data["reason"],
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(
                request,
                f"{check.requested} specimen{'s' if check.requested != 1 else ''} drawn. "
                "Print the list to take to the freezers.",
            )
            return redirect("quality:location-check-detail", pk=check.pk)
    return render(
        request,
        "quality/form.html",
        {
            "page_title": "New location check",
            "form": form,
            "submit_label": "Draw specimens",
            "back_url": reverse("quality:location-check-list"),
            "crumbs": _crumbs(current="New location check"),
            "notes": [
                f"Draws 1 to {MAX_LOCATION_CHECK_SPECIMENS} specimens at random from those "
                "stored in the scope and freezes where each should be. You cannot choose or swap "
                "them. No storage or specimen records change."
            ],
        },
    )


def _disable_widgets(form):
    # Keep a rejected POST bound for review while the blocked branch and service prevent saving.
    for field in form.fields.values():
        field.widget.attrs["disabled"] = True


def _stale_notice(affected):
    count = len(affected)
    return (
        f"Storage changed for {count} sampled specimen{'s' if count != 1 else ''} since the "
        "draw. Cancel this check and start a new one; its draw stays on record."
    )


@staff_role_required(*services.OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def location_check_complete(request, pk):
    check = _check(request, pk)
    is_post = request.method == "POST"
    form = LocationCheckCompleteForm(request.POST if is_post else None, check=check)
    blocked, affected = "", []
    if check.status != "open":
        blocked = "This location check is already finalized. Start a new check."
    else:
        # Shown before any typing; completion repeats the check under the storage lock.
        affected = services.affected_specimens(actor=request.user, check=check)
        if affected:
            blocked = _stale_notice(affected)
    if blocked:
        _disable_widgets(form)
    elif is_post and form.is_valid():
        try:
            services.complete_location_check(
                actor=request.user,
                check_id=pk,
                results=form.cleaned_data["results"],
                reason=form.cleaned_data["reason"],
            )
        except services.StaleCheck as exc:
            affected = exc.affected
            blocked = _stale_notice(affected)
            _disable_widgets(form)
        except ValidationError as exc:
            if getattr(exc, "code", None) == "invalid_transition":
                blocked = " ".join(exc.messages)
                _disable_widgets(form)
            else:
                apply_errors(form, exc)
        else:
            messages.success(
                request,
                "Location check completed. Results are kept as evidence; no location or stock "
                "changed.",
            )
            return redirect("quality:location-check-detail", pk=pk)
    return render(
        request,
        "quality/location_check_complete.html",
        {
            "page_title": f"Complete {check.number}",
            "form": form,
            "check": check,
            "blocked": blocked,
            "affected": affected,
            "cancel_check_url": (
                reverse("quality:location-check-cancel", args=[pk]) if affected else ""
            ),
            "back_url": reverse("quality:location-check-detail", args=[pk]),
            "crumbs": _crumbs(check, "Complete check"),
        },
    )


@staff_role_required(*services.OPERATE_ROLES)
@require_http_methods(["GET", "POST"])
def location_check_cancel(request, pk):
    check = _check(request, pk)
    form = LocationCheckCancelForm(request.POST if request.method == "POST" else None)
    blocked = "This location check is already finalized." if check.status != "open" else ""
    if blocked:
        _disable_widgets(form)
    elif request.method == "POST" and form.is_valid():
        try:
            services.cancel_location_check(
                actor=request.user, check_id=pk, reason=form.cleaned_data["reason"]
            )
        except ValidationError as exc:
            apply_errors(form, exc)
            if getattr(exc, "code", None) == "invalid_transition":
                blocked = " ".join(exc.messages)
                _disable_widgets(form)
        else:
            messages.success(request, "Location check cancelled. Its draw remains on record.")
            return redirect("quality:location-check-detail", pk=pk)
    return render(
        request,
        "quality/form.html",
        {
            "page_title": f"Cancel {check.number}",
            "form": form,
            "blocked": blocked,
            "submit_label": "Cancel check",
            "destructive": True,
            "back_url": reverse("quality:location-check-detail", args=[pk]),
            "crumbs": _crumbs(check, "Cancel check"),
        },
    )
