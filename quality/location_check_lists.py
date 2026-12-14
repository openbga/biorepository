"""Selection shared by the location checks register and its CSV."""

from django.db.models import Q

from core.grids import GridRequest

from .location_check_forms import LocationCheckFilterForm
from .location_check_services import discrepancy_count, location_checks

COLUMNS = {
    "number": "pk",
    "requested": "requested",
    "pool": "pool_size",
    "created": "created_at",
}


def check_selection(*, actor, params):
    # The register shows the draw's summary, not the frozen specimen list.
    rows = (
        location_checks(actor=actor)
        .select_related(None)
        .select_related("created_by", "finalization")
        .only(
            "requested",
            "pool_size",
            "scope",
            "reason",
            "created_at",
            "created_by__first_name",
            "created_by__last_name",
            "created_by__username",
            "finalization__outcome",
            "finalization__counts",
        )
    )
    grid = GridRequest.parse(params, COLUMNS, "-created")
    if "\x00" in grid.query:
        raise ValueError("Search contains an invalid character. Enter the search again.")
    form = LocationCheckFilterForm(params)
    if not form.is_valid():
        return grid, form, rows.none()
    status = form.cleaned_data["status"]
    if status == "open":
        rows = rows.filter(finalization__isnull=True)
    elif status:
        rows = rows.filter(finalization__outcome=status)
    if grid.query:
        query = (
            Q(reason__icontains=grid.query)
            | Q(scope__units__contains=[{"code": grid.query.upper()}])
            | Q(specimens__contains=[{"accession": grid.query.upper()}])
        )
        number = grid.query.upper().removeprefix("LCK-")
        if number.isdecimal() and len(number) <= 15:
            query |= Q(pk=int(number))
        rows = rows.filter(query)
    return grid, form, rows


def applied_filters(grid, form):
    return {key: value for key, value in {"q": grid.query, **form.cleaned_data}.items() if value}


def discrepancies_display(check):
    """The number of discrepancies of a completed check; blank while open or once cancelled."""
    final = getattr(check, "finalization", None) if check.status == "completed" else None
    return discrepancy_count(final.counts) if final is not None else ""


def scope_units_display(check):
    return ", ".join(unit["code"] for unit in check.scope["units"]) or "All storage"
