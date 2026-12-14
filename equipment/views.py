"""Equipment pages: lists, the equipment and excursion records, the readings import page, CSV
exports and attachment downloads. Forms and actions are in equipment.action_views.

Views handle transport: role check at entry, filters through equipment.lists, calling
equipment.services and showing its errors. Every rule is enforced again by the service; a control
hidden here is a courtesy, not the gate.
"""

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Page, Paginator
from django.db.models import Exists, OuterRef, Q, Subquery
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import has_role, require_role, staff_role_required
from core.attachments import download_response
from core.audit import history_page
from core.grids import GridRequest, export_error_response
from core.models import Attachment
from core.register_dates import carried_inputs, cutoff_error_body, invalid_cutoffs, moment_text
from specimens.models import Hold

from . import exports, lists, queries, services
from .forms import ExcursionHoldsForm, ImportCommitForm, apply_errors
from .models import (
    Equipment,
    Excursion,
    ExcursionEvent,
    LN2Entry,
    ReadingImport,
    ReadingImportCommit,
    ServiceEvent,
)

READ = services.READ_ROLES
OPERATE = services.OPERATE_ROLES
MANAGE = services.MANAGE_ROLES
SERVICE_PAGE_SIZE = 50
EXCURSION_READINGS_PER_PAGE = 50
RECENT = 20  # rows of a log shown on the equipment record; the full log is its list
IMPORT_PREVIEW_PAGE_SIZE = 50


def flags(user):
    """Which controls to render. Services and view decorators still enforce every action."""
    return {"can_manage": has_role(user, *MANAGE), "can_operate": has_role(user, *OPERATE)}


def may_correct(user, entry):
    """Managers correct any entry; operators the entries they recorded (as the service rules)."""
    if has_role(user, *MANAGE):
        return True
    return has_role(user, *OPERATE) and entry.recorded_by_id == user.pk


def superseded(model):
    """Annotations for correctable entries: whether a newer row corrects it, and which."""
    newer = model.objects.filter(corrects=OuterRef("pk"))
    return {"is_superseded": Exists(newer), "superseded_by": Subquery(newer.values("pk")[:1])}


# --- lists ----------------------------------------------------------------------------------


def chips(request, form):
    """Removable filter chips from the validated filters (defaults are not active filters)."""
    result = []
    for name, value in form.cleaned_data.items():
        if name in {"sort", "page", "per_page", "q"} or value in (None, "", "all", False):
            continue
        field = form.fields[name]
        if value is True:
            display = "Yes"
        elif isinstance(value, datetime):
            display = moment_text(value)
        elif hasattr(field, "queryset"):
            display = str(value)
        elif hasattr(field, "choices"):
            display = dict((str(k), v) for k, v in field.choices).get(str(value), value)
        else:
            display = value
        params = request.GET.copy()
        params.pop(name, None)
        params.pop("page", None)
        result.append(
            {"label": field.label, "value": str(display), "remove_url": "?" + params.urlencode()}
        )
    return result


def grid_response(request, spec, template, *, extra=None, more=None):
    try:
        grid = GridRequest.parse(request.GET, spec.columns, spec.default_sort)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    data = request.GET.copy()
    data["q"] = grid.query
    form, queryset = lists.filtered(spec, data, request.user)
    page_obj = Paginator(lists.ordered(spec, queryset, grid.sort), grid.per_page).get_page(
        grid.page_number
    )
    active = chips(request, form) if form.is_valid() else []
    cleaned = getattr(form, "cleaned_data", {})
    more = spec.more if more is None else more
    export_url = ""
    over_limit = page_obj.paginator.count > exports.EXPORT_CAP
    if form.is_valid() and not over_limit:
        query = {k: data[k] for k in form.fields if data.get(k) and k not in exports.PAGING}
        query["sort"] = grid.sort
        export_url = reverse("equipment:export", args=[spec.key], query=query)
    return render(
        request,
        template,
        {
            "page_title": spec.title,
            "page_obj": page_obj,
            "filter_form": form,
            "q": grid.query,
            "sort": grid.sort,
            "active_filters": active,
            "filtered": bool(active or grid.query),
            "inline": [form[name] for name in spec.inline if name in form.fields],
            "more": [form[name] for name in more if name in form.fields],
            "more_open": any(cleaned.get(name) for name in more),
            "noun": spec.noun,
            # A cutoff carried by a Repository indicators link (ExcursionFilter's *_until).
            "carried": carried_inputs(request, form, grid.sort),
            "invalid_cutoffs": invalid_cutoffs(request, form),
            "error_body": cutoff_error_body(form),
            "export_url": export_url,
            "exceeded_export_limit": f"{exports.EXPORT_CAP:,}" if over_limit else "",
            **flags(request.user),
            **(extra or {}),
        },
    )


@staff_role_required(*READ)
def equipment_list(request):
    return grid_response(request, lists.SPECS["equipment"], "equipment/equipment_list.html")


@staff_role_required(*READ)
def due_list(request):
    return grid_response(request, lists.SPECS["due"], "equipment/due_list.html")


def _create_url(request, name):
    """The create form's URL, preselecting the equipment the list is filtered to."""
    url = reverse(name)
    try:
        return f"{url}?equipment={uuid.UUID(request.GET.get('equipment', ''))}"
    except ValueError:
        return url


@staff_role_required(*READ)
def ln2_list(request):
    return grid_response(
        request,
        lists.SPECS["ln2"],
        "equipment/ln2_list.html",
        extra={"create_url": _create_url(request, "equipment:ln2-create")},
    )


@staff_role_required(*READ)
def reading_list(request):
    return grid_response(
        request,
        lists.SPECS["reading"],
        "equipment/reading_list.html",
        extra={"create_url": _create_url(request, "equipment:reading-create")},
    )


@staff_role_required(*READ)
def excursion_list(request):
    spec = lists.SPECS["excursion"]
    more = (
        spec.more
        if has_role(request.user, *MANAGE)
        else tuple(name for name in spec.more if name != "awaiting_me")
    )
    return grid_response(request, spec, "equipment/excursion_list.html", more=more)


def import_state(batch, now=None):
    if hasattr(batch, "state"):
        return batch.state
    if _committed(batch):
        return "committed"
    if batch.errors or not batch.row_count:
        return "rejected"
    if batch.expires_at < (now or timezone.now()):
        return "expired"
    return "validated"


def _committed(batch):
    try:
        return batch.commit is not None
    except ReadingImport.commit.RelatedObjectDoesNotExist:
        return False


@staff_role_required(*READ)
def import_list(request):
    return grid_response(request, lists.SPECS["import"], "equipment/import_list.html")


# --- CSV and attachments --------------------------------------------------------------------


@staff_role_required(*READ)
@require_GET
def export(request, kind):
    if kind not in lists.EXPORT_KINDS:
        raise Http404
    params = request.GET.copy()
    sort = params.pop("sort", [""])[-1]
    try:
        content = exports.export_list(actor=request.user, kind=kind, filters=params, sort=sort)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route=f"equipment:{kind}-list")
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="equipment-{kind}.csv"'
    response["Cache-Control"] = "no-store"
    return response


ATTACHMENT_MODELS = {"service": ServiceEvent, "excursion-event": ExcursionEvent}


@staff_role_required(*READ)
@require_GET
def attachment(request, kind, pk):
    model = ATTACHMENT_MODELS.get(kind)
    if model is None:
        raise Http404
    # Authorized through the referring record; an Attachment has no route of its own.
    obj = get_object_or_404(model.objects.only("pk", "attachment"), pk=pk)
    if not obj.has_attachment:
        raise Http404
    return download_response(Attachment.objects.with_data().get(pk=obj.attachment_id))


# --- equipment record -----------------------------------------------------------------------


def equipment_crumbs(equipment=None, *rest):
    trail = [("Equipment", reverse("equipment:equipment-list"))]
    if equipment is not None:
        trail.append((equipment.code, reverse("equipment:equipment-detail", args=[equipment.pk])))
    return [*trail, *rest]


def _service_page(events, selection):
    paginator = Paginator(events, SERVICE_PAGE_SIZE)
    if not selection.startswith("event-"):
        return paginator.get_page(selection)

    # A due date or correction links to an immutable row, even as its page number changes.
    try:
        event_id = uuid.UUID(selection.removeprefix("event-"))
    except ValueError:
        raise Http404 from None
    target = get_object_or_404(events.values("performed_on", "recorded_at"), pk=event_id)
    day, stamp = target["performed_on"], target["recorded_at"]
    ahead = (
        Q(performed_on__gt=day)
        | Q(performed_on=day, recorded_at__gt=stamp)
        | Q(performed_on=day, recorded_at=stamp, pk__gt=event_id)
    )
    preceding = events.filter(ahead)
    page_index, rows_before = divmod(preceding.count(), SERVICE_PAGE_SIZE)
    # Select the nearest preceding rows by key. A concurrent append between count and fetch
    # may move a numbered page boundary, but cannot push the linked row out of this result.
    neighbors = preceding.reverse().values("pk")[:rows_before]
    rows = events.filter(Q(pk__in=neighbors) | ~ahead)[:SERVICE_PAGE_SIZE]
    return Page(rows, page_index + 1, paginator)


@staff_role_required(*READ)
def equipment_detail(request, pk):
    equipment = get_object_or_404(
        queries.with_latest(Equipment.objects.select_related("storage_unit", "created_by")), pk=pk
    )
    user = request.user
    allowed = flags(user)
    due = queries.current_due(equipment)
    due_rows = [
        (label, due.get(kind))
        for kind, label in ServiceEvent.Kind.choices
        if kind in ServiceEvent.DUE_KINDS
    ]
    events = (
        ServiceEvent.objects.filter(equipment=equipment)
        .select_related("performed_by", "recorded_by", "corrects", "attachment")
        .defer("attachment__data")
        .annotate(**superseded(ServiceEvent))
        .order_by("-performed_on", "-recorded_at", "-id")
    )
    events = _service_page(events, request.GET.get("service_page", ""))
    for event in events:
        event.may_correct = (
            not event.is_superseded and not event.voided and may_correct(user, event)
        )
    ln2 = []
    if equipment.keeps_ln2_log:
        ln2 = list(
            queries.ln2_log(LN2Entry.objects.filter(equipment=equipment))
            .select_related("supply", "recorded_by")
            .order_by("-occurred_at", "-recorded_at", "-id")[:RECENT]
        )
    readings = []
    if equipment.takes_readings:
        readings = list(
            queries.effective_readings()
            .filter(equipment=equipment)
            .select_related("device", "recorded_by")
            .order_by("-measured_at", "-recorded_at", "-id")[:RECENT]
        )
    excursions = list(
        equipment.excursions.select_related("storage_unit").order_by("-started_at", "-id")
    )
    status_changes = list(
        equipment.status_changes.select_related("actor").order_by("-occurred_at", "-recorded_at")
    )
    open_for_entries = not equipment.is_retired
    retired_note = "Retired equipment takes no new entries. Change its status to record more."
    toc = [
        ("facts-heading", "Equipment"),
        ("limits-heading", "Limits"),
        ("due-heading", "Due dates"),
        ("service-heading", f"Service events ({events.paginator.count})"),
    ]
    if equipment.keeps_ln2_log:
        toc.append(("ln2-heading", "LN2 log"))
    if equipment.takes_readings:
        toc += [("readings-heading", "Temperature readings"), ("excursions-heading", "Excursions")]
    toc += [("status-heading", "Status history"), ("history-heading", "History")]
    return render(
        request,
        "equipment/equipment_detail.html",
        {
            "page_title": equipment.code,
            "equipment": equipment,
            "due_rows": due_rows,
            "events": events,
            "ln2": ln2,
            "readings": readings,
            "excursions": excursions,
            "status_changes": status_changes,
            "open_for_entries": open_for_entries,
            "retired_note": retired_note,
            "toc": toc,
            "history": history_page(equipment, request.GET.get("history_page")),
            "recent": RECENT,
            **allowed,
        },
    )


# --- excursion record -----------------------------------------------------------------------


def excursion_crumbs(excursion=None, *rest):
    trail = [("Temperature excursions", reverse("equipment:excursion-list"))]
    if excursion is not None:
        trail.append((excursion.number, reverse("equipment:excursion-detail", args=[excursion.pk])))
    return [*trail, *rest]


CHANGE_LABELS = {
    "started_at": "Started",
    "ended_at": "Ended",
    "extreme_value": "Extreme (°C)",
    "extreme_at": "Extreme reached at",
    "detection": "Detected by",
    "cause_category": "Cause category",
    "cause": "Cause",
    "action": "Action taken",
    "impact": "Impact assessment",
}
CHANGE_CHOICES = {
    "detection": dict(Excursion.Detection.choices),
    "cause_category": dict(Excursion.Cause.choices),
}


def _display(name, value):
    if name == "manual_holds":
        return f"{len(value)} manual holds" if value else "None"
    if value in (None, ""):
        return ""
    if name in CHANGE_CHOICES:
        return CHANGE_CHOICES[name].get(value, value)
    if name.endswith("_at"):
        try:
            return timezone.localtime(datetime.fromisoformat(value)).strftime("%Y-%m-%d %H:%M")
        except TypeError, ValueError:
            return value
    return str(value)


def change_rows(event):
    rows = []
    for name, pair in (event.changes or {}).items():
        if isinstance(pair, list) and len(pair) == 2:
            rows.append(
                (
                    "Manual holds" if name == "manual_holds" else CHANGE_LABELS.get(name, name),
                    _display(name, pair[0]),
                    _display(name, pair[1]),
                )
            )
    return rows


def _per_page(request):
    try:
        size = int(request.GET.get("per_page", 25))
    except TypeError, ValueError:
        return 25
    return size if size in (25, 50, 100) else 25


@staff_role_required(*READ)
def excursion_detail(request, pk):
    excursion = get_object_or_404(
        Excursion.objects.select_related(
            "equipment", "storage_unit", "opened_by", "submitted_by", "closed_by"
        ),
        pk=pk,
    )
    user = request.user
    allowed = flags(user)
    rows, capture = queries.excursion_specimens(excursion, actor=user)
    specimens = Paginator(rows, _per_page(request)).get_page(request.GET.get("page"))
    readings = Paginator(
        queries.readings_during(excursion).select_related("recorded_by"),
        EXCURSION_READINGS_PER_PAGE,
    ).get_page(request.GET.get("reading_page"))
    events = list(
        excursion.events.select_related("actor", "attachment")
        .defer("attachment__data")
        .order_by("occurred_at", "id")
    )
    for event in events:
        event.change_rows = change_rows(event)
        provenance = (event.changes or {}).get("manual_holds")
        if (
            isinstance(provenance, list)
            and len(provenance) == 2
            and isinstance(provenance[1], list)
            and all(
                isinstance(item, dict) and {"specimen_id", "accession", "scope"} <= item.keys()
                for item in provenance[1]
            )
        ):
            event.manual_holds = [
                {**item, "scope_label": dict(Hold.Scope.choices).get(item["scope"], item["scope"])}
                for item in provenance[1]
            ]
        if event.kind == ExcursionEvent.Kind.CLOSED and "affected_specimens" in event.changes:
            count = event.changes["affected_specimens"]
            event.detail = f"{count} specimen{'s' if count != 1 else ''} captured as affected."
    status = excursion.status
    own_submission = status == Excursion.Status.REVIEW and excursion.submitted_by_id == user.pk
    toc = [
        ("facts-heading", "Excursion"),
        ("specimens-heading", f"Specimens ({len(rows)})"),
        ("readings-heading", f"Readings ({readings.paginator.count})"),
        ("timeline-heading", "Timeline"),
        ("history-heading", "History"),
    ]
    return render(
        request,
        "equipment/excursion_detail.html",
        {
            "page_title": excursion.number,
            "excursion": excursion,
            "specimens": specimens,
            "specimen_count": len(rows),
            "capture": capture,
            "computed_until": excursion.ended_at or timezone.now(),
            "readings": readings,
            "events": events,
            "own_submission": own_submission,
            "toc": toc,
            "history": history_page(excursion, request.GET.get("history_page")),
            **allowed,
        },
    )


@staff_role_required(*OPERATE)
@require_http_methods(["GET", "POST"])
def excursion_holds(request, pk):
    excursion = get_object_or_404(Excursion.objects.select_related("equipment"), pk=pk)
    query = request.GET.get("q", "").strip()[:100]
    candidates, capture = queries.excursion_hold_candidates(
        excursion, actor=request.user, query=query
    )
    page = Paginator(candidates, services.EXCURSION_HOLD_LIMIT).get_page(request.GET.get("page"))
    form = ExcursionHoldsForm(
        request.POST if request.method == "POST" else None,
        actor=request.user,
        excursion=excursion,
        candidates=page.object_list,
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            holds = services.place_excursion_holds(
                actor=request.user,
                excursion_id=excursion.pk,
                expected_revision=data["snapshot"]["revision"],
                specimen_ids=data["specimen_ids"],
                specimen_revisions=data["snapshot"]["specimens"],
                scope=data["scope"],
                reason=data["reason"],
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(
                request,
                f"Placed {len(holds)} manual hold{'s' if len(holds) != 1 else ''} "
                f"from {excursion.number}.",
            )
            return redirect("equipment:excursion-detail", pk=excursion.pk)
    if form.errors.get("specimen_ids"):
        form.fields["specimen_ids"].widget.attrs.update(
            {"aria-invalid": "true", "aria-describedby": "selection-note selection-errors"}
        )
    checkboxes = {str(widget.data["value"]): widget for widget in form["specimen_ids"]}
    for item in page.object_list:
        item["checkbox"] = checkboxes.get(str(item["specimen"].pk))
        if not item["selectable"]:
            item["checkbox"].data["attrs"].update(
                {
                    "disabled": True,
                    "aria-describedby": f"{item['checkbox'].id_for_label}-unavailable",
                }
            )
    if form.errors.get("specimen_ids") and checkboxes:
        next(iter(checkboxes.values())).data["attrs"]["autofocus"] = True
    return render(
        request,
        "equipment/excursion_holds.html",
        {
            "page_title": "Place holds",
            "excursion": excursion,
            "form": form,
            "crumbs": excursion_crumbs(excursion, ("Place holds", None)),
            "back_url": reverse("equipment:excursion-detail", args=[excursion.pk]),
            "page_obj": page,
            "q": query,
            "capture": capture,
            "has_selectable": any(item["selectable"] for item in page.object_list),
        },
        status=422 if request.method == "POST" and form.errors else 200,
    )


# --- readings import (Document page) --------------------------------------------------------


def import_crumbs(batch=None, *rest):
    trail = [
        ("Temperature readings", None),
        ("Imports", reverse("equipment:import-list")),
    ]
    if batch is not None:
        trail.append((batch.name, reverse("equipment:import-detail", args=[batch.pk])))
    return [*trail, *rest]


def _preview(rows, devices):
    result = []
    for row in rows:
        try:
            value = Decimal(row.get("value", ""))
        except InvalidOperation:
            value = row.get("value")
        result.append(
            {
                **row,
                "number": value,
                "device_code": devices.get(row.get("device") or "", ""),
            }
        )
    return result


@staff_role_required(*READ)
@require_http_methods(["GET", "POST"])
def import_detail(request, pk):
    batch = get_object_or_404(ReadingImport.objects.select_related("actor", "equipment"), pk=pk)
    form = ImportCommitForm(request.POST if request.method == "POST" else None)
    status = 200
    if request.method == "POST":
        require_role(request.user, *OPERATE)
        if form.is_valid():
            try:
                commit = services.commit_reading_import(
                    actor=request.user, batch_id=batch.pk, reason=form.cleaned_data["reason"]
                )
            except ValidationError as exc:
                apply_errors(form, exc)
            else:
                messages.success(
                    request,
                    f"Recorded {commit.reading_count} reading"
                    f"{'s' if commit.reading_count != 1 else ''} from {batch.name}.",
                )
                return redirect("equipment:import-detail", pk=batch.pk)
        status = 422
    commit = ReadingImportCommit.objects.select_related("actor").filter(batch=batch).first()
    state = "committed" if commit else import_state(batch)
    preview = Paginator(batch.normalized_rows, IMPORT_PREVIEW_PAGE_SIZE).get_page(
        request.GET.get("preview_page")
    )
    device_ids = {row.get("device") for row in preview if row.get("device")}
    devices = {str(e.pk): e.code for e in Equipment.objects.filter(pk__in=device_ids).only("code")}
    return render(
        request,
        "equipment/import_detail.html",
        {
            "page_title": batch.name,
            "crumbs": import_crumbs(None, (batch.name, None)),
            "batch": batch,
            "state": state,
            "commit": commit,
            "readings_url": reverse("equipment:reading-list", query={"source": batch.pk}),
            "rows": _preview(preview, devices),
            "preview_page": preview,
            "form": form,
            **flags(request.user),
        },
        status=status,
    )
