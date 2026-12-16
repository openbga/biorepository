"""Server pagination/sort and filter links for progressively enhanced HTML tables."""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse

from .register_dates import moment_text

PAGE_SIZES = (25, 50, 100)
LOCATION_PAGE_SIZES = (*PAGE_SIZES, 200)


def page_sizes_for(view_name):
    """Location registers support selecting a full 200-label batch on one page."""
    if view_name in {"storage:box-list", "storage:node-list"}:
        return LOCATION_PAGE_SIZES
    return PAGE_SIZES


class PageSizeForm(forms.Form):
    """The rows-per-page control of includes/pagination.html; GridRequest.parse checks the value."""

    per_page = forms.TypedChoiceField(
        label="Rows per page", choices=[(size, str(size)) for size in PAGE_SIZES], coerce=int
    )


# What this request's view did with the page size and sort in its query string, collected by
# GridRequest.parse while core.preferences.GridPreferenceMiddleware handles the request: the
# applied value, or None for a sort the view refused. The middleware remembers only applied
# values, so a value a view refuses is never saved.
ACCEPTED = ContextVar("vr_accepted_grid", default=None)


@dataclass(frozen=True)
class GridRequest:
    page_number: str
    per_page: int
    sort: str
    query: str

    @classmethod
    def parse(cls, params, columns, default_sort, *, view_name=""):
        sizes = page_sizes_for(view_name)
        options = ", ".join(map(str, sizes[:-1])) + f" or {sizes[-1]}"
        try:
            per_page = int(params.get("per_page", 25))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid page size. Choose {options}.") from exc
        if per_page not in sizes:
            raise ValueError(f"Invalid page size. Choose {options}.")
        sort = params.get("sort", default_sort)
        if sort.removeprefix("-") not in columns:
            sort = default_sort
        if (accepted := ACCEPTED.get()) is not None:
            if "per_page" in params:
                accepted["per_page"] = per_page
            if "sort" in params:
                accepted["sort"] = sort if sort == params["sort"] else None
        return cls(params.get("page", "1"), per_page, sort, params.get("q", "").strip())

    def ordered(self, queryset, columns):
        field = columns[self.sort.removeprefix("-")]
        return queryset.order_by(("-" if self.sort.startswith("-") else "") + field, "pk")

    def page(self, queryset, columns):
        return Paginator(self.ordered(queryset, columns), self.per_page).get_page(self.page_number)


def active_filters(request, form, *, checked="True"):
    """Build removable links from validated, named filters without a query DSL."""
    chips = []
    for name, value in form.cleaned_data.items():
        # An unchecked box (False) filters nothing: no chip.
        if (
            name in {"sort", "page", "per_page"}
            or value is False
            or value in (None, "", [], ())
            or (value == "all" and hasattr(form.fields[name], "choices"))
        ):
            continue
        field = form.fields[name]
        label = field.label or name.replace("_", " ").capitalize()
        display = checked if value is True else value
        if isinstance(value, datetime):
            display = moment_text(value)  # a register cutoff, in repository time
        elif hasattr(field, "choices") and not hasattr(field, "queryset"):
            display = dict(field.choices).get(value, value)
        params = request.GET.copy()
        params.pop(name, None)
        params.pop("page", None)
        for saved in getattr(request, "vr_saved_params", ()):
            params.pop(saved, None)  # added from the user's saved settings; re-added on arrival
        chips.append(
            {"label": label, "value": str(display), "remove_url": "?" + params.urlencode()}
        )
    return chips


def export_error_response(request, error, *, list_route):
    message = " ".join(error.messages)
    if error.code not in ("invalid_filters", "export_limit"):
        return HttpResponseBadRequest(message, content_type="text/plain; charset=utf-8")
    messages.error(request, message)
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("per_page", None)
    return redirect(reverse(list_route, query=query))
