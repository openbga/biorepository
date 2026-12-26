"""Specimen lists, record pages, documents and downloads.

Views handle transport: the role check at entry, filter and form binding, calling
specimens.queries / services / importing / exports / labels and showing their errors. Every rule
is enforced again by those modules. Action forms live in specimens.action_views.
"""

from urllib.parse import urlencode

from django.apps import apps
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.roles import can_approve_disposal, has_role, staff_role_required
from core.audit import history_page
from core.grids import GridRequest, active_filters, export_error_response
from core.register_dates import carried_inputs, cutoff_error_body, invalid_cutoffs
from core.timezones import format_recorded_time
from storage import pathbar
from storage import queries as storage_queries
from storage.forms import apply_errors

from . import (
    arrivals,
    exports,
    importing,
    labels,
    pull_list,
    queries,
    record_links,
    searches,
    services,
    visits,
)
from .action_views import refusal
from .list_forms import (
    CatalogueFilter,
    CatalogueForm,
    ImportCommitForm,
    ImportUploadForm,
    RemoveSearchForm,
    RetentionReviewForm,
    SavedSearchForm,
    SavedSpecimenFilter,
    SpecimenFilter,
    disposal_selection,
    import_selection,
    label_ids,
)
from .models import (
    Collection,
    CustodyEvent,
    DisposalRequest,
    Hold,
    ImportBatch,
    ImportCommit,
    QuantityEntry,
    RetentionReview,
    Specimen,
    SpecimenContainerType,
    SpecimenIdentifier,
    SpecimenType,
    ThawEvent,
)
from .services import (
    CATALOGUE_NOUNS,
    CATALOGUES,
    DISPOSAL_SCOPES,
    MANAGE_ROLES,
    OPERATE_ROLES,
    READ_ROLES,
    USE_SCOPES,
    catalogue_in_use,
    never_stored,
    request_state,
    save_specimen_catalogue,
)

READ = READ_ROLES
OPERATE = OPERATE_ROLES
MANAGE = MANAGE_ROLES


def flags(user):
    """Which controls to render. Services and view decorators still enforce every action."""
    return {
        "can_operate": has_role(user, *OPERATE),
        "can_manage": has_role(user, *MANAGE),
        "can_approve": can_approve_disposal(user),
    }


def _grid(request, columns, default_sort):
    """GridRequest for the query string, or None for an invalid page size."""
    try:
        return GridRequest.parse(request.GET, columns, default_sort)
    except ValueError:
        return None


def _page(queryset, grid):
    return Paginator(queryset, grid.per_page).get_page(grid.page_number)


def _export_action(form, page_obj, sort, route, *, args=None):
    if not form.is_valid():
        return {"export_url": None}
    if page_obj.paginator.count > exports.MAX_ROWS:
        return {"export_url": None, "exceeded_export_limit": f"{exports.MAX_ROWS:,}"}
    # Rebind the same inputs on download: some fields take a code, others a primary key.
    query = {key: form.data[key] for key in form.filters()}
    return {"export_url": reverse(route, args=args, query={**query, "sort": sort})}


def _csv(content, name):
    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


def _stamp():
    return timezone.localtime().strftime("%Y%m%d-%H%M")


def _list_url(request, route="specimens:specimen-list"):
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("per_page", None)
    return reverse(route, query=query)


# --- specimens ------------------------------------------------------------------------------


def _storage_path(user, specimen, location, checkout):
    """The path bar: down to the position it is in, or, while it is checked out, the position it
    left (shown freed). Nothing for a specimen never stored, distributed or disposed."""
    if location:
        return pathbar.levels(location)
    if checkout is None:
        return []
    moves = storage_queries.movement_history(actor=user, occupancy_id=specimen.occupancy_id)
    last = moves[len(moves) - 1] if moves else None
    if last is None or last.event.kind != "check_out" or not last.from_path:
        return []
    return pathbar.levels(last.from_path, freed=True)


def _with_names(rows):
    """Add each catalogue entry's current name beside the code a validated row recorded: one
    query per catalogue for the whole preview. The rows themselves are left as validated."""
    for column, model in (
        ("specimen_type", SpecimenType),
        ("container_type", SpecimenContainerType),
        ("collection_code", Collection),
        *importing.DETAIL_CATALOGUES.items(),
    ):
        ids = {row[column]["id"] for row in rows if isinstance(row.get(column), dict)}
        found = model.objects.filter(pk__in=ids).values_list("pk", "name") if ids else ()
        names = {str(pk): name for pk, name in found}
        for row in rows:
            ref = row.get(column)
            if isinstance(ref, dict):
                row[column] = {**ref, "name": names.get(ref["id"], "")}
    return rows


def _search_actions(request, form, sort, search):
    if form.is_valid():
        parameters = form.parameters(sort)
    elif search:
        parameters = {"saved": search.pk}
    else:
        parameters = request.GET.copy()
        parameters.pop("remove", None)
    admin = has_role(request.user, "admin")
    items = (
        searches.visible_to(request.user)
        .select_related("owner")
        .only("name", "shared", "owner__username")
    )
    for item in items:
        if item.owner_id == request.user.pk or admin:
            item.edit_url = reverse("specimens:search-edit", args=[item.pk], query=parameters)
    return {
        "saved_searches": items,
        "save_search_url": reverse("specimens:search-create", query=parameters)
        if form.is_valid()
        else None,
    }


@staff_role_required(*READ)
def specimen_list(request):
    search = None
    if "saved" in request.GET:
        try:
            search = get_object_or_404(searches.visible_to(request.user), pk=request.GET["saved"])
        except ValidationError as exc:
            raise Http404 from exc
        # Use the ordinary register links, chips and paging from here on. Only the
        # reader's page size carries over. Never merge in other filters from the URL.
        parameters = QueryDict(urlencode(search.parameters), mutable=True)
        if "per_page" in request.GET:
            parameters["per_page"] = request.GET["per_page"]
        request.GET = parameters
        request.vr_saved_params = getattr(request, "vr_saved_params", set()) - {"sort"}
    grid = _grid(request, queries.SPECIMEN_SORTS, "accession")
    if grid is None:
        return HttpResponseBadRequest("Invalid page size. Choose 25, 50 or 100.")
    form = (
        SavedSpecimenFilter(request.GET, references=search.references)
        if search
        else SpecimenFilter(request.GET)
    )
    if form.is_valid():
        queryset = queries.specimen_queryset(form.filters(), grid.sort)
        if form.definitions:
            queryset = queries.with_field_values(queryset)
        chips = active_filters(request, form, checked="Yes")
    else:
        queryset, chips = Specimen.objects.none(), []  # never widen an invalid filter
    page_obj = _page(queryset, grid)
    rows = queries.with_identifiers(list(page_obj.object_list))
    recorded_visits = queries.recorded_visits(rows)
    # How long each checked-out row has been out, for its clock: one query for the page.
    out_since = {
        pk: (occurred_at, kind)
        for pk, occurred_at, kind in CustodyEvent.objects.filter(
            pk__in=[row.open_checkout_id for row in rows if row.open_checkout_id]
        ).values_list("pk", "occurred_at", "kind")
    }
    now = timezone.now()
    for row in rows:
        row.study_visit = recorded_visits.get(row.visit_id)
        fields = {item["code"]: item for item in getattr(row, "current_fields", ())}
        row.field_cells = [(d, fields.get(d.code)) for d in form.definitions]
        since, kind = out_since.get(row.open_checkout_id, (None, None))
        row.out_for = queries.format_duration(now - since) if since else ""
        row.returned = kind == CustodyEvent.Kind.RETURN  # in hand after a return, as on the record
    page_obj.object_list = rows
    return render(
        request,
        "specimens/specimen_list.html",
        {
            "page_title": "Specimens",
            "page_obj": page_obj,
            "filter_form": form,
            "q": request.GET.get("q", "").strip(),
            "sort": grid.sort,
            "active_filters": chips,
            "filtered": bool(chips),
            "inline": [form[name] for name in SpecimenFilter.INLINE],
            "definitions": form.definitions,
            "more": [form[name] for name in form.more],
            "more_open": any(form[name].value() for name in form.more),
            # The event cutoff a Repository indicators link carries (SpecimenFilter.HIDDEN).
            "carried": carried_inputs(request, form, grid.sort),
            "invalid_cutoffs": invalid_cutoffs(request, form),
            "error_body": cutoff_error_body(form)
            or " ".join(form.non_field_errors())
            or "Correct the highlighted filter above. No results are shown until every filter "
            "is valid.",
            **_search_actions(request, form, grid.sort, search),
            **_export_action(form, page_obj, grid.sort, "specimens:export"),
            "max_labels": labels.MAX_LABELS,
            **flags(request.user),
        },
    )


def _search_summary(request, filters):
    if not filters.is_valid():
        return "Some filters are no longer available."
    for key, definition in filters.field_definitions.items():
        if definition.unit:
            filters.fields[key].label += f" ({definition.unit})"
    chips = active_filters(request, filters, checked="Yes")
    sort = filters.cleaned_data["sort"]
    label = {
        "accession": "Specimen ID",
        "registered_at": "Registered",
        "collected_at": "Collected",
        "quantity": "Amount",
    }.get(sort.lstrip("-"), sort.lstrip("-").capitalize())
    direction = "descending" if sort.startswith("-") else "ascending"
    criteria = ", ".join(f"{chip['label']} {chip['value']}" for chip in chips) or "All specimens"
    return f"{criteria} · {label} {direction}"


@staff_role_required(*READ)
@require_http_methods(["GET", "POST"])
def search_form(request, pk=None):
    search = get_object_or_404(searches.editable_by(request.user), pk=pk) if pk else None
    parameters = request.GET.copy()
    if search is None:
        parameters.setdefault("sort", "accession")
    removing = search is not None and parameters.pop("remove", None) == ["1"]
    data = request.POST if request.method == "POST" else None
    current = SavedSpecimenFilter(parameters)
    if removing:
        title = submit = "Remove search"
        form = RemoveSearchForm(data, initial={"expected_revision": search.revision})
    else:
        title = "Edit saved search" if search else "Save search"
        submit = "Save changes" if search else title
        form = SavedSearchForm(data, search=search, current=current)
    back = reverse("specimens:specimen-list", query=parameters)
    if not search and not form.is_bound and not current.is_valid():
        messages.error(request, "Choose current filters on Specimens and apply them before saving.")
        return redirect(back)
    if form.is_bound and form.is_valid():
        values = form.cleaned_data
        try:
            if removing:
                searches.remove(
                    actor=request.user, pk=pk, expected_revision=values["expected_revision"]
                )
            else:
                searches.save(
                    actor=request.user,
                    pk=pk,
                    expected_revision=values.get("expected_revision"),
                    name=values["name"],
                    shared=values["shared"],
                    parameters=parameters if not search or values.get("replace") else None,
                    references=values["references"] or {},
                )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(request, "Search removed." if removing else "Search saved.")
            if parameters.get("saved") == str(pk) and (
                removing or search.owner_id != request.user.pk and not values["shared"]
            ):
                return redirect("specimens:specimen-list")
            return redirect(back)
    return render(
        request,
        "specimens/search_form.html",
        {
            "page_title": title,
            "form": form,
            "submit": submit,
            "back": back,
            "search": search,
            "removing": removing,
            "remove_url": reverse(
                "specimens:search-edit", args=[pk], query={**parameters.dict(), "remove": "1"}
            )
            if search
            else None,
            "current": _search_summary(request, current) if current.is_valid() else "",
            "previous": _search_summary(
                request, SavedSpecimenFilter(search.parameters, references=search.references)
            )
            if search
            else "",
        },
    )


@staff_role_required(*READ)
@require_GET
def lookup(request):
    """Try the specimen ID, then current other identifiers, then location codes."""
    text = request.GET.get("q", "")
    url = reverse("specimens:specimen-list")
    found = queries.lookup_specimens(actor=request.user, text=text)
    if len(found) == 1:
        return redirect("specimens:specimen-detail", pk=found[0].pk)
    value = text.strip()
    if found:
        messages.info(request, f"Several specimens carry the identifier {value}.")
        return redirect(f"{url}?{urlencode({'identifier': value})}")
    if not value:
        return redirect(url)
    matches = queries.lookup_locations(actor=request.user, text=value)
    if len(matches) == 1:
        kind, item = matches[0]
        return redirect(_location_url(kind, item.pk))
    if matches:
        return redirect("specimens:location-matches", code=matches[0][1].code)
    messages.warning(
        request, f"No specimen has the ID or identifier {value}. No location has this code."
    )
    return redirect(f"{url}?{urlencode({'q': value})}")


@staff_role_required(*READ)
@require_GET
def export(request):
    form = SpecimenFilter(request.GET)
    if not form.is_valid():
        messages.error(request, "These filters cannot be applied. Correct them, then export.")
        return redirect(_list_url(request))
    sort = request.GET.get("sort", "accession")
    if sort.removeprefix("-") not in queries.SPECIMEN_SORTS:
        sort = "accession"
    try:
        content = exports.export_specimens(actor=request.user, filters=form.filters(), sort=sort)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(_list_url(request))
    return _csv(content, f"specimens-{_stamp()}.csv")


def _action(label, route, pk, reason="", query=""):
    url = reverse(f"specimens:{route}", args=[pk]) + (f"?{query}" if query else "")
    return {"label": label, "url": url, "reason": reason, "key": route.replace("-", "_")}


DISTRIBUTED_REASON = "Distributed: it is outside the repository until its return is recorded."


def _hold_reason(holds, scopes, blocks):
    """Why the first active hold of these scopes blocks the action, or ""."""
    hold = next((h for h in holds if h.scope in scopes), None)
    if hold is None:
        return ""
    label = hold.get_scope_display().lower()
    if hold.reference:
        return (
            f"An active {label} ({hold.reference}) {blocks}. It is released through that workflow."
        )
    return f"An active {label} {blocks}. A repository manager can release it."


def _record_actions(specimen, user, state, holds=()):
    """(destructive, primary, more) header actions for the specimen's state and the user's roles.

    A control the role can never use is left out; one the state blocks carries the reason.
    `holds` are the active holds: use and all-use holds block use, disposal and all-use holds
    block disposal. A distributed specimen only takes holds and record corrections.
    """
    if not has_role(user, *OPERATE):
        return None, None, []
    manage = has_role(user, *MANAGE)
    pk = specimen.pk
    if specimen.is_disposed:
        more = [_action("Correct specimen", "correct", pk)] if manage else []
        return None, None, more
    away = DISTRIBUTED_REASON if specimen.is_distributed else ""
    use_hold = _hold_reason(holds, USE_SCOPES, "blocks this")
    available = specimen.status == Specimen.Status.AVAILABLE
    in_hand = state["checked_out"] or (not state["placed"] and state["never_stored"])
    primary = None
    if state["checked_out"]:
        primary = _action("Record check-in", "check-in", pk)
    elif state["placed"]:
        primary = _action("Record check-out", "check-out", pk, use_hold)
    elif available and state["never_stored"]:
        primary = _action("Place in storage", "place", pk)

    def use_reason():
        if away:
            return away
        if use_hold:
            return use_hold
        if not available:
            return "Nothing is left on hand."
        if not in_hand:
            return "It is in storage. Record a check-out first."
        return ""

    more = [
        _action("Make aliquots or derivatives", "derive", pk, use_reason()),
        _action("Record custody transfer", "transfer", pk, away or use_hold),
        _action("Record consumption", "consume", pk, use_reason()),
        _action("Record observed thaw", "thaw-record", pk, away),
        _action("Place hold", "hold-add", pk),
        _action("Add identifier", "identifier-add", pk),
        _action(
            "Relocate",
            "relocate",
            pk,
            away or ("" if state["placed"] else "It is not in a storage position."),
        ),
    ]
    if manage:
        more += [
            _action("Correct specimen", "correct", pk),
            _action("Adjust amount", "adjust", pk, away),
        ]
    destructive_reason = away or _hold_reason(holds, DISPOSAL_SCOPES, "blocks disposal")
    if not destructive_reason and state["open_request"]:
        destructive_reason = "A disposal request is already open."
    destructive = _action("Request disposal", "disposal-request", pk, destructive_reason)
    return destructive, primary, more


def distribution_links(specimen):
    """Links into the optional distribution app, [] when it is not installed or lacks a route.

    Specimens never imports distribution: only URL names are resolved.
    """
    if not apps.is_installed("distribution"):
        return []
    wanted = [
        ("Requests for this specimen", "distribution:request-list", "specimen", specimen.accession),
        (
            "Shipments of this specimen",
            "distribution:shipment-list",
            "specimen",
            specimen.accession,
        ),
    ]
    if specimen.participant_id:
        code = specimen.participant.code
        wanted.append(
            (
                f"Consent records of participant {code}",
                "distribution:consent-list",
                "participant",
                code,
            )
        )
    links = []
    for label, name, key, value in wanted:
        try:
            target = reverse(name)
        except NoReverseMatch:
            continue
        links.append({"label": label, "url": f"{target}?{urlencode({key: value})}"})
    return links


def _custody_roots(custody):
    """Mark each custody event with the kind of the event its correction chain starts from."""
    by_pk = {event.pk: event for event in custody}
    for event in custody:
        root = event
        while root.corrects_id and root.corrects_id in by_pk:
            root = by_pk[root.corrects_id]
        event.root_kind = root.kind


@staff_role_required(*READ)
def specimen_detail(request, pk):
    specimen = get_object_or_404(
        queries.with_flags(
            Specimen.objects.select_related(
                "specimen_type",
                "container_type",
                "unit",
                "participant",
                "collection",
                "collection_method",
                "additive",
                "processing_method",
                "parent",
                "registered_by",
                "custodian",
                "occupancy",
                "open_checkout__to_custodian",
                "open_checkout__actor",
            )
        ),
        pk=pk,
    )
    user = request.user
    zone = timezone.get_default_timezone()
    occupancy = specimen.occupancy
    location = queries.locations_for(actor=user, specimens=[specimen]).get(specimen.pk)
    ledger = list(
        QuantityEntry.objects.filter(specimen=specimen)
        .select_related("actor", "unit")
        .order_by("occurred_at", "recorded_at", "id")
    )
    reversed_ids = {e.reverses_id for e in ledger if e.reverses_id}
    for entry in ledger:
        entry.reversible = (
            entry.kind in (QuantityEntry.Kind.CONSUME, QuantityEntry.Kind.ADJUST)
            and entry.pk not in reversed_ids
        )
        entry.reversed = entry.pk in reversed_ids
    custody = list(
        CustodyEvent.objects.filter(specimen=specimen)
        .select_related("actor", "from_custodian", "to_custodian", "corrects", "move_event")
        .order_by("occurred_at", "recorded_at", "id")
    )
    registered_at = next(
        (event.occurred_at for event in custody if event.kind == CustodyEvent.Kind.REGISTER),
        specimen.registered_at,
    )
    corrected = {e.corrects_id for e in custody if e.corrects_id}
    for event in custody:
        event.corrected = event.pk in corrected
        event.occurrence_time = format_recorded_time(event.occurred_at, zone)
        if event.corrects_id:
            event.corrects_time = format_recorded_time(event.corrects.occurred_at, zone)
    _custody_roots(custody)
    thaws = list(
        ThawEvent.objects.filter(specimen=specimen)
        .select_related("actor", "corrects")
        .order_by("occurred_at", "recorded_at", "id")
    )
    thaw_corrected = {e.corrects_id for e in thaws if e.corrects_id}
    for event in thaws:
        event.corrected = event.pk in thaw_corrected
    holds = list(
        Hold.objects.filter(specimen=specimen)
        .select_related("actor", "release__actor")
        .order_by("occurred_at", "recorded_at", "id")
    )
    for hold in holds:
        hold.released = getattr(hold, "release", None)
    active_holds = [h for h in holds if h.released is None]
    disposals = queries.disposal_requests(specimen)
    open_request = next((r for r in disposals if r.state in ("pending", "approved")), None)
    state = {
        "placed": occupancy.position_id is not None,
        "checked_out": bool(specimen.open_checkout_id),
        "never_stored": never_stored(specimen),
        "open_request": open_request,
    }
    destructive, primary, more = _record_actions(specimen, user, state, active_holds)
    timeout = queries.time_out_of_storage(specimen)
    checkout = specimen.open_checkout
    returned = checkout is not None and checkout.kind == CustodyEvent.Kind.RETURN
    # While distributed, the open time away names where it was sent.
    away_now = next((a for a in timeout.away if a.ended is None), None)
    initial = next((e for e in ledger if e.kind == QuantityEntry.Kind.INITIAL), None)
    execution = getattr(specimen, "disposal", None)
    can_operate = has_role(user, *OPERATE)
    live = can_operate and not specimen.is_disposed
    field_rows = queries.specimen_fields(actor=user, specimen=specimen)
    children = list(
        Specimen.objects.filter(parent=specimen)
        .select_related("specimen_type", "unit", "occupancy")
        .order_by("accession")
    )
    for entry in ledger:
        entry.reversible = entry.reversible and not specimen.is_distributed
    # Current identifiers first, by kind; then the ended ones, kept for the record.
    identifiers = sorted(
        SpecimenIdentifier.objects.filter(specimen=specimen).select_related(
            "kind", "recorded_by", "ended__actor"
        ),
        key=lambda item: (item.ended_id is not None, item.kind.code, item.recorded_at),
    )
    return render(
        request,
        "specimens/specimen_detail.html",
        {
            "page_title": specimen.accession,
            "specimen": specimen,
            "collected_time": format_recorded_time(specimen.collected_at, zone),
            "collection_interval": queries.format_duration(
                specimen.processing_started_at - specimen.collected_at
            )
            if specimen.processing_started_at
            else "",
            "processing_start": format_recorded_time(specimen.processing_started_at, zone),
            "processing_end": format_recorded_time(specimen.processing_completed_at, zone),
            "location": location,
            "storage_path": _storage_path(user, specimen, location, checkout),
            "out_of_storage": {"duration": queries.format_duration(timeout.total)}
            if timeout.open
            else None,
            "state": state,
            # Equipment is optional: its excursion list filters by the specimens it captured.
            "excursions_url": reverse("equipment:excursion-list")
            + "?"
            + urlencode({"specimen": specimen.accession})
            if apps.is_installed("equipment")
            else "",
            "destructive": destructive,
            "primary": primary,
            "more": more,
            "card_actions": {a["key"]: a for a in more if not a["reason"]} if live else {},
            "identifiers": identifiers,
            "children": children,
            "store_children": live
            and any(
                child.occupancy.position_id is None
                and child.status == Specimen.Status.AVAILABLE
                and not child.open_checkout_id
                for child in children
            ),
            "ledger": ledger,
            "initial": initial,
            "custody": custody,
            "thaws": thaws,
            "holds": holds,
            "active_holds": active_holds,
            "returned": returned,
            "away_now": away_now,
            "arrival": arrivals.shown(user, specimen),
            "distribution_links": distribution_links(specimen),
            "distribution_rows": record_links.distribution_rows(user, specimen),
            "record_sections": record_links.record_sections(user, specimen),
            "disposals": disposals,
            "open_request": open_request,
            "execution": execution,
            "timeout": timeout,
            "unplaced_running": state["never_stored"] and not specimen.is_disposed,
            "thaw": queries.thaw_summary(specimen),
            "registration_occurred_at": registered_at,
            "registration_time": format_recorded_time(registered_at, zone),
            "recording_time": format_recorded_time(specimen.registered_at, zone)
            if registered_at != specimen.registered_at
            else None,
            "history": queries.specimen_history(actor=user, specimen_id=specimen.pk),
            "live": live,
            "field_rows": field_rows,
            "record_fields": live
            and not specimen.is_distributed
            and any(not row[1] for row in field_rows),
            **flags(user),
        },
    )


# --- disposal requests ----------------------------------------------------------------------


@staff_role_required(*READ)
def disposal_list(request):
    try:
        grid, form, rows = disposal_selection(request.user, request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page_obj = _page(rows, grid)
    page_obj.object_list = queries.with_states(page_obj.object_list)
    chips = active_filters(request, form, checked="Yes") if form.is_valid() else []
    inline = [form["state"], form["category"], form["mine"]]
    if "awaiting_me" in form.fields:
        inline.append(form["awaiting_me"])
    over_limit = page_obj.paginator.count > exports.MAX_ROWS
    export_url = None
    if form.is_valid() and not over_limit:
        export_url = reverse(
            "specimens:disposal-export", query={**form.filters(), "sort": grid.sort}
        )
    return render(
        request,
        "specimens/disposal_list.html",
        {
            "page_title": "Disposal requests",
            "export_url": export_url,
            "exceeded_export_limit": f"{exports.MAX_ROWS:,}" if over_limit else "",
            "page_obj": page_obj,
            "filter_form": form,
            "q": request.GET.get("q", "").strip(),
            "sort": grid.sort,
            "active_filters": chips,
            "filtered": bool(chips),
            "inline": inline,
            **flags(request.user),
        },
    )


@staff_role_required(*READ)
@require_GET
def disposal_export(request):
    try:
        content = exports.export_disposals(actor=request.user, params=request.GET)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route="specimens:disposal-list")
    return _csv(content, "disposal-requests.csv")


@staff_role_required(*READ)
def disposal_detail(request, pk):
    row = get_object_or_404(
        DisposalRequest.objects.select_related(
            "specimen__occupancy",
            "specimen__unit",
            "specimen__specimen_type",
            "requested_by",
            "decision__actor",
            "execution__actor",
        ),
        pk=pk,
    )
    specimen = queries.with_flags(Specimen.objects.filter(pk=row.specimen_id)).get()
    state = request_state(row, specimen, row.specimen.occupancy)
    user = request.user
    operate = has_role(user, *OPERATE)
    requester = row.requested_by_id == user.pk
    decision = getattr(row, "decision", None)
    execution = getattr(row, "execution", None)
    # Approval and recording need the material here and no disposal or all-use hold.
    held_reason = refusal(services.require_in_custody, specimen) or refusal(
        services.require_no_disposal_hold, specimen
    )
    timeline = [
        {
            "title": "Disposal requested",
            "at": row.recorded_at,
            "actor": row.requested_by,
            "reason": row.reason,
            "detail": f"Method: {row.method} · Destination: {row.destination}",
        }
    ]
    if decision:
        timeline.append(
            {
                "title": f"Disposal {decision.get_decision_display().lower()}",
                "at": decision.recorded_at,
                "actor": decision.actor,
                "reason": decision.reason,
                "detail": "",
            }
        )
    if execution:
        timeline.append(
            {
                "title": "Disposal recorded",
                "at": execution.occurred_at,
                "actor": execution.actor,
                "reason": execution.reason,
                "detail": "",
            }
        )
    title = f"Disposal request for {row.specimen.accession}"
    return render(
        request,
        "specimens/disposal_detail.html",
        {
            "page_title": title,
            "req": row,
            "specimen": row.specimen,
            "state": state,
            "decision": decision,
            "execution": execution,
            "requester": requester,
            "can_decide": operate and can_approve_disposal(user) and not requester,
            # Only an undecided request can be cancelled (one decision per request); an approved
            # one is recorded, or goes out of date when the specimen changes.
            "can_cancel": operate and decision is None and (requester or has_role(user, *MANAGE)),
            "can_execute": operate and state == "approved",
            "held_reason": held_reason,
            "timeline": timeline,
            **flags(user),
        },
    )


# --- imports --------------------------------------------------------------------------------


@staff_role_required(*OPERATE)
def import_list(request):
    try:
        grid, form, rows = import_selection(request.GET)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    page_obj = _page(rows, grid)
    now = timezone.now()
    for batch in page_obj:
        batch.state = batch.state_at(now, error_total=batch.error_total)
    chips = active_filters(request, form, checked="Yes") if form.is_valid() else []
    over_limit = page_obj.paginator.count > exports.MAX_ROWS
    export_url = None
    if form.is_valid() and not over_limit:
        export_url = reverse("specimens:import-export", query={"q": grid.query, "sort": grid.sort})
    return render(
        request,
        "specimens/import_list.html",
        {
            "page_title": "Imports",
            "export_url": export_url,
            "exceeded_export_limit": f"{exports.MAX_ROWS:,}" if over_limit else "",
            "page_obj": page_obj,
            "filter_form": form,
            "q": request.GET.get("q", "").strip(),
            "sort": grid.sort,
            "active_filters": chips,
            "filtered": bool(chips),
            **flags(request.user),
        },
    )


@staff_role_required(*OPERATE)
@require_GET
def import_export(request):
    try:
        content = exports.export_imports(actor=request.user, params=request.GET)
    except ValidationError as exc:
        return export_error_response(request, exc, list_route="specimens:import-list")
    return _csv(content, "specimen-imports.csv")


@staff_role_required(*OPERATE)
@require_http_methods(["GET", "POST"])
def import_upload(request):
    form = ImportUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        try:
            batch = importing.validate_import(
                actor=request.user, csv_bytes=upload.read(), filename=upload.name
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            if batch.total_errors:
                noun = "error" if batch.total_errors == 1 else "errors"
                messages.warning(
                    request, f"The file has {batch.total_errors} {noun}. Nothing was registered."
                )
            else:
                messages.success(
                    request, f"The file is valid: {batch.row_count} rows ready to register."
                )
            return redirect("specimens:import-detail", pk=batch.pk)
    collections = Collection.objects.filter(is_active=True).in_bulk()
    return render(
        request,
        "specimens/import_upload.html",
        {
            "page_title": "Upload CSV",
            "form": form,
            "columns": importing.COLUMNS,
            "visit_choices": {
                entry.code: options
                for key, options in visits.choices(request.user).items()
                if (entry := collections.get(key))
            },
            "identifier_columns": importing.identifier_columns(),
            "field_columns": importing.field_columns(),
            "required": importing.REQUIRED,
        },
        status=422 if request.method == "POST" and form.errors else 200,
    )


@staff_role_required(*OPERATE)
@require_GET
def import_template(request):
    return _csv(importing.template_csv().encode("utf-8"), "specimen-import-template.csv")


@staff_role_required(*OPERATE)
def import_detail(request, pk):
    batch = get_object_or_404(ImportBatch.objects.select_related("actor", "commit__actor"), pk=pk)
    state = batch.state_at(timezone.now(), error_total=batch.total_errors)
    if batch.schema_version > importing.SCHEMA_VERSION:
        return render(
            request,
            "specimens/import_detail.html",
            {
                "page_title": batch.name,
                "batch": batch,
                "state": state,
                "newer_format": importing.NEWER_FORMAT,
                **flags(request.user),
            },
        )
    quantity_recheck = importing.quantity_recheck_message(batch) if state == "valid" else ""
    commit = getattr(batch, "commit", None) if state == "committed" else None
    created = []
    label_groups = []
    unplaced = 0
    if commit:
        specimens = Specimen.objects.filter(pk__in=commit.specimen_ids).select_related(
            "specimen_type", "unit"
        )
        by_id = {str(specimen.pk): specimen for specimen in specimens}
        # Commit records one ID per validated row, in the same order.
        created = [
            (by_id[pk], row)
            for pk, row in zip(commit.specimen_ids, batch.normalized_rows, strict=True)
            if pk in by_id
        ]
        count = len(commit.specimen_ids)
        unplaced = specimens.filter(
            occupancy__position__isnull=True, status="available", open_checkout__isnull=True
        ).count()
        label_groups = [
            (group, start + 1, min(start + labels.MAX_LABELS, count))
            for group, start in enumerate(range(0, count, labels.MAX_LABELS), start=1)
        ]
    may_commit = batch.actor_id == request.user.pk or has_role(request.user, *MANAGE)
    form = ImportCommitForm(initial={"expected_sha256": batch.sha256}, actor=request.user)
    return render(
        request,
        "specimens/import_detail.html",
        {
            "page_title": batch.name,
            "batch": batch,
            "state": state,
            "quantity_recheck": quantity_recheck,
            "file_errors": [e for e in batch.errors if not e.get("line")],
            "row_errors": [e for e in batch.errors if e.get("line")],
            "totals": importing.reconciliation_rows(batch),
            "has_lineage": any(row.get("parent_row_key") for row in batch.normalized_rows),
            "has_identifiers": any(row.get("identifiers") for row in batch.normalized_rows),
            "has_fields": any(row.get("fields") for row in batch.normalized_rows),
            "has_details": any(
                row.get(key) for row in batch.normalized_rows for key in importing.DETAIL_COLUMNS
            ),
            "rows": _with_names(
                [
                    dict(
                        row,
                        lineage_label=Specimen.Kind(row["derivation"]).label
                        if row.get("derivation") in Specimen.Kind.values
                        else row.get("derivation", "Primary"),
                        times=(
                            format_recorded_time(row.get("collected_at")),
                            format_recorded_time(row.get("processing_started_at")),
                            format_recorded_time(row.get("processing_completed_at")),
                        ),
                    )
                    for row in batch.normalized_rows
                ]
            ),
            "commit": commit,
            "created": created,
            "label_groups": label_groups,
            "unplaced": unplaced,
            "may_commit": may_commit,
            "form": form,
            "has_shipment_field": arrivals.FIELD in form.fields,
            **flags(request.user),
        },
    )


@staff_role_required(*OPERATE)
@require_GET
def import_totals(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    try:
        content = exports.export_import_totals(actor=request.user, batch=batch)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.messages[0])
    return _csv(content, "specimen-import-totals.csv")


@staff_role_required(*OPERATE)
@require_GET
def import_rows(request, pk):
    batch = get_object_or_404(ImportBatch.objects.select_related("commit"), pk=pk)
    try:
        content = exports.export_import_rows(actor=request.user, batch=batch)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.messages[0], content_type="text/plain; charset=utf-8")
    return _csv(content, "specimen-import-rows.csv")


@staff_role_required(*OPERATE)
@require_GET
def import_receipt(request, pk):
    batch = get_object_or_404(ImportBatch.objects.select_related("commit"), pk=pk)
    try:
        content = exports.export_import_receipt(actor=request.user, batch=batch)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.messages[0], content_type="text/plain; charset=utf-8")
    return _csv(content, "specimen-import-receipt.csv")


@staff_role_required(*OPERATE)
@require_GET
def import_errors(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    try:
        content = exports.export_import_errors(actor=request.user, batch=batch)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.messages[0], content_type="text/plain; charset=utf-8")
    return _csv(content, "specimen-import-errors.csv")


@staff_role_required(*OPERATE)
@require_POST
def import_commit(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    form = ImportCommitForm(request.POST, actor=request.user)
    if not form.is_valid():
        if arrivals.FIELD in form.errors:
            messages.error(request, " ".join(form.errors[arrivals.FIELD]))
        else:
            messages.error(request, "Give a reason for the registration, then commit again.")
        return redirect("specimens:import-detail", pk=batch.pk)
    try:
        commit = importing.commit_import(
            actor=request.user,
            batch_id=batch.pk,
            expected_sha256=form.cleaned_data["expected_sha256"],
            reason=form.cleaned_data["reason"],
            incoming_shipment_id=form.cleaned_data.get(arrivals.FIELD) or None,
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        count = len(commit.specimen_ids)
        messages.success(request, f"Registered {count} specimen{'s' if count != 1 else ''}.")
    return redirect("specimens:import-detail", pk=batch.pk)


# --- labels ---------------------------------------------------------------------------------


def _label_symbol_options(request, query, symbology):
    return [
        {
            "label": label,
            "url": f"{request.path}?{urlencode([*query, ('symbology', value)])}",
            "current": value == symbology,
        }
        for value, label in labels.SYMBOLOGIES.items()
    ]


def _label_query(request, ids=()):
    return [
        *(("id", value) for value in ids),
        *(("symbology", value) for value in request.GET.getlist("symbology")),
    ]


def _import_label_group(pk, group):
    commit = get_object_or_404(
        ImportCommit.objects.select_related("batch").defer("batch__normalized_rows"),
        batch_id=pk,
    )
    count = len(commit.specimen_ids)
    start = (group - 1) * labels.MAX_LABELS
    if not commit.batch.is_valid or not 0 <= start < count:
        raise Http404
    end = min(start + labels.MAX_LABELS, count)
    return commit.batch, commit.specimen_ids[start:end], f"{start + 1}–{end} of {count}"


@staff_role_required(*OPERATE)
@require_GET
def import_label_preview(request, pk, group):
    batch, ids, label_range = _import_label_group(pk, group)
    return _render_label_preview(
        request,
        ids,
        pdf_route="specimens:import-label-pdf",
        pdf_args=[pk, group],
        batch=batch,
        label_range=label_range,
    )


@staff_role_required(*OPERATE)
@require_GET
def import_label_pdf(request, pk, group):
    _, ids, _ = _import_label_group(pk, group)
    return _label_pdf_response(
        request,
        ids,
        back=reverse(
            "specimens:import-label-preview", args=[pk, group], query=_label_query(request)
        ),
    )


LOCATION_LABELS = {"box": "Box", "unit": "Storage unit"}
LOCATION_LISTS = {"box": "Boxes", "node": "Racks and shelves", "unit": "Storage units"}


def _location_url(kind, pk):
    return reverse(
        f"storage:{kind}-detail", args=[pk], fragment="box-grid" if kind == "box" else None
    )


@staff_role_required(*READ)
@require_GET
def location_matches(request, code):
    matches = queries.lookup_locations(actor=request.user, text=code)
    if not matches:
        raise Http404
    return render(
        request,
        "specimens/location_matches.html",
        {
            "page_title": "Matching locations",
            "code": matches[0][1].code,
            "matches": [
                {
                    "item": item,
                    "label": item.get_kind_display() if kind == "node" else LOCATION_LABELS[kind],
                    "url": _location_url(kind, item.pk),
                }
                for kind, item in matches
            ],
        },
    )


@staff_role_required(*READ)
@require_GET
def location_label_preview(request, kind):
    if kind not in LOCATION_LISTS:
        raise Http404
    stock = labels.default_stock()
    rows, error, pdf_url, symbol_options = [], "", "", []
    try:
        ids = label_ids(request.GET.getlist("id"), noun="location")
        symbology = labels.select_symbology(request.GET.getlist("symbology"))
        rows = labels.location_rows(
            actor=request.user, kind=kind, ids=ids, stock=stock, symbology=symbology
        )
    except ValidationError as exc:
        error = " ".join(exc.messages)
    else:
        query = [("id", pk) for pk in ids]
        symbol_options = _label_symbol_options(request, query, symbology)
        for row in rows:
            row["url"] = _location_url(kind, row["pk"])
        if not any("problem" in row for row in rows):
            pdf_url = reverse(
                "specimens:location-label-pdf",
                args=[kind],
                query=[*query, ("symbology", symbology)],
            )
    return render(
        request,
        "specimens/location_label_preview.html",
        {
            "page_title": "Location labels",
            "stock": stock,
            "items": rows,
            "symbol_options": symbol_options,
            "error": error,
            "pdf_url": pdf_url,
            "list_url": reverse(f"storage:{kind}-list"),
            "list_title": LOCATION_LISTS[kind],
        },
    )


@staff_role_required(*READ)
@require_GET
def location_label_pdf(request, kind):
    if kind not in LOCATION_LISTS:
        raise Http404
    values = request.GET.getlist("id")
    try:
        ids = label_ids(values, noun="location")
        symbology = labels.select_symbology(request.GET.getlist("symbology"))
        pdf = labels.render_location_labels(
            actor=request.user, kind=kind, ids=ids, symbology=symbology
        )
    except (ValidationError, OSError) as exc:
        # The preview names each problem code in place, including very large selections.
        if isinstance(exc, OSError):
            messages.error(request, "The label PDF cannot be produced on this server right now.")
        elif len(exc.messages) == 1:
            messages.error(request, exc.messages[0])
        return redirect(
            reverse(
                "specimens:location-label-preview",
                args=[kind],
                query=_label_query(request, values),
            )
        )
    return _labels_response(pdf, "location-labels")


@staff_role_required(*READ)
@require_GET
def label_preview(request):
    try:
        ids = label_ids(request.GET.getlist("id"))
    except ValidationError as exc:
        return _render_label_preview(request, [], error=" ".join(exc.messages))
    return _render_label_preview(request, ids)


def _render_label_preview(
    request,
    ids,
    *,
    pdf_route="specimens:label-pdf",
    pdf_args=None,
    error="",
    batch=None,
    label_range="",
):
    stock = labels.default_stock()
    items, symbol_options, pdf_url = [], [], ""
    try:
        if not error:
            symbology = labels.select_symbology(request.GET.getlist("symbology"))
        specimens = [] if error else labels.label_specimens(ids)
    except ValidationError as exc:
        error = " ".join(exc.messages)
    except Specimen.DoesNotExist:
        error = "A label request names a specimen that does not exist."
    else:
        if specimens:
            query = [] if batch else [("id", pk) for pk in ids]
            symbol_options = _label_symbol_options(request, query, symbology)
            pdf_url = reverse(pdf_route, args=pdf_args, query=[*query, ("symbology", symbology)])
            for specimen in specimens:
                try:
                    symbol = labels.label_symbol(specimen.accession, stock, symbology)
                except ValidationError as exc:
                    symbol = {"problem": " ".join(exc.messages)}
                items.append({"specimen": specimen, **symbol})
    return render(
        request,
        "specimens/label_preview.html",
        {
            "page_title": "Labels",
            "stock": stock,
            "items": items,
            "symbol_options": symbol_options,
            "error": error,
            "printable": bool(items) and not any("problem" in item for item in items),
            "pdf_url": pdf_url,
            "batch": batch,
            "label_range": label_range,
        },
    )


@staff_role_required(*READ)
@require_GET
def label_pdf(request):
    values = request.GET.getlist("id")
    back = reverse("specimens:label-preview", query=_label_query(request, values))
    try:
        ids = label_ids(values)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    return _label_pdf_response(request, ids, back=back)


def _label_pdf_response(request, ids, *, back):
    try:
        symbology = labels.select_symbology(request.GET.getlist("symbology"))
        pdf = labels.render_labels(actor=request.user, specimen_ids=ids, symbology=symbology)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    except Specimen.DoesNotExist:
        messages.error(request, "A label request names a specimen that does not exist.")
        return redirect(back)
    except OSError:
        messages.error(request, "The label PDF cannot be produced on this server right now.")
        return redirect(back)
    return _labels_response(pdf, "labels")


def _labels_response(pdf, prefix):
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{prefix}-{_stamp()}.pdf"'
    response["Cache-Control"] = "no-store"
    return response


# --- pull list (Document) -------------------------------------------------------------------

PULL_TITLE = "Pull list"


@staff_role_required(*OPERATE)
@require_GET
def pull_list_page(request):
    """The specimens selected on the register in walking order, before retrieval.

    Shows each one's location and whether Record check-out would refuse it now. Viewing records
    nothing; Download PDF is audited, and Record check-out opens the batch check-out form.
    """
    values = request.GET.getlist("id")
    error, context = "", {"rows": (), "blocked_count": 0}
    try:
        context = pull_list.pull_list_context(actor=request.user, specimen_ids=values)
    except ValidationError as exc:
        error = " ".join(exc.messages)
    query = [("id", row.specimen.pk) for row in context["rows"]]
    available = sum(1 for row in context["rows"] if not row.refusal)
    # The next steps for the same selection: check in the ones out, relocate the ones stored.
    out = [("id", row.specimen.pk) for row in context["rows"] if row.specimen.open_checkout_id]
    stored = [("id", row.specimen.pk) for row in context["rows"] if row.path]
    return render(
        request,
        "specimens/pull_list.html",
        {
            **context,
            "page_title": PULL_TITLE,
            "error": error,
            "available": available,
            "pdf_url": reverse("specimens:pull-list-pdf", query=query) if query else "",
            "checkout_url": reverse("specimens:check-out-specimens", query=query)
            if available
            else "",
            "checkin_url": reverse("specimens:check-in-specimens", query=out) if out else "",
            "relocate_url": reverse("specimens:relocate-specimens", query=stored) if stored else "",
        },
    )


@staff_role_required(*OPERATE)
@require_GET
def pull_list_pdf(request):
    values = request.GET.getlist("id")
    back = reverse("specimens:pull-list", query=[("id", value) for value in values])
    try:
        pdf = pull_list.render_pull_list(actor=request.user, specimen_ids=values)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    except OSError:
        messages.error(request, "The pull list PDF cannot be produced on this server right now.")
        return redirect(back)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="pull-list-{_stamp()}.pdf"'
    response["Cache-Control"] = "no-store"
    return response


# --- catalogues -----------------------------------------------------------------------------

CATALOGUE_TABS = {
    # kind: (route prefix, tab label, New-button noun)
    "participant": ("participant", "Participants", "participant"),
    "collection": ("collection", "Collections", "collection"),
    "disposal_category": ("disposal-category", "Disposal reasons", "disposal reason category"),
    "specimen_type": ("specimen-type", "Specimen types", "specimen type"),
    "container_type": ("container-type", "Specimen containers", "specimen container"),
    "unit": ("unit", "Units", "unit"),
    "specimen_field": ("specimen-field", "Specimen fields", "specimen field"),
    "identifier_kind": ("identifier-kind", "Identifier kinds", "identifier kind"),
    "collection_method": ("collection-method", "Collection methods", "collection method"),
    "additive": ("additive", "Additives and preservatives", "additive or preservative"),
    "processing_method": ("processing-method", "Processing methods", "processing method"),
}


def _catalogue_sorts(kind):
    return {"code": "code"} if kind == "participant" else {"code": "code", "name": "name"}


def _catalogue_filter(kind, params):
    form = CatalogueFilter(params, kind=kind)
    if kind in {"collection", "disposal_category"}:
        if set(params) - (form.fields.keys() | {"page"}) or any(
            len(params.getlist(key)) != 1 for key in params
        ):
            form.add_error(
                None, "Clear the filters. This selection has unknown or repeated fields."
            )
        if params.get("sort", "code").removeprefix("-") not in _catalogue_sorts(kind):
            form.add_error(None, "Clear the filters and choose Code or Name to sort.")
        if kind == "collection" and params.get("review_due", "") not in {
            "",
            "on",
            "true",
            "false",
        }:
            form.add_error(None, "Clear the filters and select Review due again.")
    return form


@staff_role_required(*READ)
def catalogue_list(request, kind):
    if kind not in CATALOGUE_TABS:
        raise Http404
    prefix, tab, noun = CATALOGUE_TABS[kind]
    grid = _grid(request, _catalogue_sorts(kind), "code")
    if grid is None:
        return HttpResponseBadRequest("Invalid page size. Choose 25, 50 or 100.")
    form = _catalogue_filter(kind, request.GET)
    if form.is_valid():
        queryset = queries.catalogue_queryset(kind, form.filters(), grid.sort)
        chips = active_filters(request, form, checked="Yes")
    else:
        queryset, chips = CATALOGUES[kind].objects.none(), []
    page_obj = _page(queryset, grid)
    inline = [form["active"]]
    if kind == "collection":
        inline.append(form["review_due"])
        for collection in page_obj:
            if collection.review_outcome:
                collection.outcome_label = RetentionReview.Outcome(collection.review_outcome).label
    return render(
        request,
        "specimens/catalogue_list.html",
        {
            "page_title": "Specimen catalogues",
            "kind": kind,
            "tab": tab,
            "noun": noun,
            "plural": tab.lower(),
            "create_url": reverse(f"specimens:{prefix}-create"),
            "edit_route": f"specimens:{prefix}-edit",
            "page_obj": page_obj,
            "filter_form": form,
            "q": request.GET.get("q", "").strip(),
            "sort": grid.sort,
            "active_filters": chips,
            "filtered": bool(chips),
            "inline": inline,
            **_export_action(form, page_obj, grid.sort, "specimens:catalogue-export", args=[kind]),
            **flags(request.user),
        },
    )


@staff_role_required(*READ)
@require_GET
def catalogue_export(request, kind):
    if kind not in CATALOGUES:
        raise Http404
    form = _catalogue_filter(kind, request.GET)
    back = _list_url(request, f"specimens:{CATALOGUE_TABS[kind][0]}-list")
    if not form.is_valid():
        messages.error(request, "These filters cannot be applied. Correct them, then export.")
        return redirect(back)
    sort = request.GET.get("sort", "code")
    if sort.removeprefix("-") not in _catalogue_sorts(kind):
        sort = "code"
    try:
        content = exports.export_catalogue(
            actor=request.user, kind=kind, filters=form.filters(), sort=sort
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back)
    plural = "disposal-categories" if kind == "disposal_category" else kind.replace("_", "-") + "s"
    return _csv(content, f"specimen-{plural}-{_stamp()}.csv")


@staff_role_required(*MANAGE)
@require_GET
def catalogue_history(request, kind, pk):
    if kind not in CATALOGUE_TABS:
        raise Http404
    prefix, tab, _ = CATALOGUE_TABS[kind]
    obj = get_object_or_404(CATALOGUES[kind], pk=pk)
    return render(
        request,
        "core/catalogue_history.html",
        {
            "page_title": f"{obj.code} history",
            "section": "Specimen catalogues",
            "tab": tab,
            "list_url": reverse(f"specimens:{prefix}-list"),
            "edit_url": reverse(f"specimens:{prefix}-edit", args=[pk]),
            "history": history_page(obj, request.GET.get("history_page")),
        },
    )


@staff_role_required(*MANAGE)
@require_http_methods(["GET", "POST"])
def catalogue_edit(request, kind, pk=None):
    if kind not in CATALOGUE_TABS:
        raise Http404
    prefix, tab, noun = CATALOGUE_TABS[kind]
    obj = get_object_or_404(CATALOGUES[kind], pk=pk) if pk else None
    in_use = catalogue_in_use(kind, obj)
    form = CatalogueForm(request.POST or None, kind=kind, instance=obj, in_use=in_use)
    list_url = reverse(f"specimens:{prefix}-list")
    if request.method == "POST" and form.is_valid():
        try:
            saved = save_specimen_catalogue(
                actor=request.user,
                kind=kind,
                object_id=obj.pk if obj else None,
                expected_revision=form.cleaned_data.get("expected_revision") if obj else None,
                values=form.values(),
                reason=form.cleaned_data.get("reason", ""),
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            verb = "Saved" if obj else "Created"
            messages.success(request, f"{verb} {CATALOGUE_NOUNS[kind]} {saved.code}.")
            return redirect(list_url)
    title = f"Edit {obj.code}" if obj else f"New {noun}"
    frozen = {
        "unit": "code, dimension and fractional",
        "specimen_field": "code, type, unit and decimal places",
        "identifier_kind": "code and Unique values",
    }.get(kind, "code")
    return render(
        request,
        "specimens/catalogue_form.html",
        {
            "page_title": title,
            "form": form,
            "obj": obj,
            "tab": tab,
            "list_url": list_url,
            "submit_label": "Save changes" if obj else f"Create {noun}",
            "in_use_note": f"In use: its {frozen} can no longer change." if in_use else "",
            "kind": kind,
        },
        status=422 if request.method == "POST" and form.errors else 200,
    )


@staff_role_required(*READ)
@require_GET
def retention_reviews(request, pk):
    collection = get_object_or_404(queries.with_latest_review(Collection.objects.all()), pk=pk)
    reviews = collection.reviews.select_related("actor", "replacement")
    if collection.review_outcome:
        collection.outcome_label = RetentionReview.Outcome(collection.review_outcome).label
    return render(
        request,
        "specimens/retention_reviews.html",
        {
            "page_title": f"{collection.code} retention reviews",
            "collection": collection,
            "page_obj": Paginator(reviews, 25).get_page(request.GET.get("page")),
            **flags(request.user),
        },
    )


@staff_role_required(*MANAGE)
@require_http_methods(["GET", "POST"])
def retention_form(request, pk, review_id=None):
    collection = get_object_or_404(Collection, pk=pk)
    review = get_object_or_404(collection.reviews, pk=review_id) if review_id else None
    back = reverse("specimens:retention-list", args=[pk])
    if review and hasattr(review, "replacement"):
        messages.error(request, "A newer version exists. Open the current review to correct it.")
        return redirect(back)
    form = RetentionReviewForm(
        request.POST if request.method == "POST" else None, collection=collection, review=review
    )
    if form.is_bound and form.is_valid():
        try:
            services.record_retention_review(
                actor=request.user, collection_id=pk, corrects_id=review_id, **form.cleaned_data
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(request, f"Recorded the retention review for {collection.code}.")
            return redirect(back)
    return render(
        request,
        "specimens/retention_form.html",
        {
            "page_title": "Correct retention review" if review else "Record retention review",
            "back_url": back,
            "collection": collection,
            "form": form,
            "submit_label": "Save correction" if review else "Record review",
        },
        status=422 if form.errors else 200,
    )
