"""The authorized selection behind the deviation register and its download."""

from datetime import date

from django.db.models import Q

from core.grids import GridRequest
from core.register_dates import on_local_dates

from .deviation_forms import FilterForm
from .deviation_services import deviations
from .models import Deviation

COLUMNS = {
    "number": "pk",
    "title": "title",
    "status": "status",
    "observed": "occurred_at",
    "updated": "updated_at",
}


def deviation_selection(*, actor, params):
    rows = deviations(actor=actor)
    grid = GridRequest.parse(params, COLUMNS, "-updated")
    if "\x00" in grid.query:
        raise ValueError("Search contains an invalid character. Enter the search again.")
    form = FilterForm(params, actor=actor)
    if not form.is_valid():
        return grid, form, rows.none()

    if status := form.cleaned_data["status"]:
        rows = rows.filter(status=status)
    if form.cleaned_data.get("awaiting_me"):
        rows = rows.filter(status=Deviation.Status.AWAITING_REVIEW).exclude(
            Q(created_by=actor) | Q(submitted_by=actor)
        )
    cleaned = form.cleaned_data
    for event in ("created", "closed"):
        # A deviation has a close time only while it is closed (quality_dev_closure), so a
        # close bound selects closed deviations by their latest close.
        bounds = (cleaned[f"{event}_from"], cleaned[f"{event}_to"], cleaned[f"{event}_until"])
        rows = on_local_dates(rows, f"{event}_at", *bounds)
    if grid.query:
        query = Q(title__icontains=grid.query) | Q(description__icontains=grid.query)
        number = grid.query.upper().removeprefix("DEV-")
        if number.isdecimal() and len(number) <= 15:
            query |= Q(pk=int(number))
        rows = rows.filter(query)
    return grid, form, rows


def applied_filters(grid, form):
    return {
        key: value.isoformat() if isinstance(value, date) else value
        for key, value in {**form.cleaned_data, "q": grid.query}.items()
        if value
    }
