"""Equipment section of Repository indicators (core.indicators; docs/product.md, 6.4).

4. Temperature excursions: the excursion records opened in the month (when the record was
   opened, not when the temperature left its limits); the excursions closed in the month, by
   their latest close, timed from the opening of the record to that close; and the excursions
   not closed at the end of the month (open or awaiting review), read from the close and reopen
   entries of each timeline.

An excursion closed, reopened and not closed again has no close: it is not among the closed of
any month and is open from its reopening. One closed again counts once, in the month of its
latest close, as the Excursions register's close-date filter lists it (lists.closed_excursions).

Two queries, whatever the number of months or records: the excursions that can touch the page's
months (opened in them, or not closed before they begin) and those excursions' close and reopen
entries.
"""

from django.db.models import Q

from accounts.roles import require_role
from core.indicators import (
    MEDIAN,
    P90,
    P90_HEADING,
    bucket,
    count_cell,
    duration_cell,
    figures_table,
    link_cell,
    open_at_end,
    percentile,
    span_url,
)

from .lists import closed_excursions
from .models import Excursion, ExcursionEvent
from .services import READ_ROLES

# Drill-down: the Excursions register's date-range filters (equipment.lists.ExcursionFilter):
# local dates in TIME_ZONE, both ends inclusive, and for the current month the instant the
# figures were calculated. This is the only place the indicators page names them.
REGISTER = "equipment:excursion-list"
OPENED = ("opened_from", "opened_to", "opened_until")
CLOSED = ("closed_from", "closed_to", "closed_until")


def excursions(period, user):
    require_role(user, *READ_ROLES)  # the register's own gate
    # Closed before the page's first month and never reopened since: closed throughout.
    relevant = Excursion.objects.filter(opened_at__lt=period.end).filter(
        ~Q(pk__in=closed_excursions(Excursion.objects).filter(closed_at__lt=period.start))
        | Q(opened_at__gte=period.start)
    )
    # The latest close of an excursion that is closed now (lists.closed_excursions); reopening
    # clears it, and a close time left on an excursion that is not closed is not a close.
    records = [
        (key, opened_at, closed_at if status == Excursion.Status.CLOSED else None)
        for key, opened_at, closed_at, status in relevant.order_by().values_list(
            "pk", "opened_at", "closed_at", "status"
        )
    ]
    changes = [
        (key, moment, kind == ExcursionEvent.Kind.CLOSED)
        for key, moment, kind in ExcursionEvent.objects.filter(
            excursion__in=relevant,
            kind__in=(ExcursionEvent.Kind.CLOSED, ExcursionEvent.Kind.REOPENED),
            occurred_at__lt=period.end,
        )
        .order_by()
        .values_list("excursion_id", "occurred_at", "kind")
    ]
    opened = bucket(period, ((opened_at, key) for key, opened_at, _ in records))
    times = bucket(
        period,
        ((closed_at, closed_at - opened_at) for _, opened_at, closed_at in records if closed_at),
    )
    ordered = [sorted(values) for values in times]
    still_open = open_at_end(period, records, changes)
    spans = period.spans
    return figures_table(
        period,
        [
            (
                "Opened",
                [
                    link_cell(len(keys), span_url(span, REGISTER, *OPENED), "excursions opened")
                    for span, keys in zip(spans, opened, strict=True)
                ],
            ),
            (
                "Closed",
                [
                    link_cell(len(values), span_url(span, REGISTER, *CLOSED), "excursions closed")
                    for span, values in zip(spans, ordered, strict=True)
                ],
            ),
            ("Median", [duration_cell(percentile(values, MEDIAN)) for values in ordered]),
            (P90_HEADING, [duration_cell(percentile(values, P90)) for values in ordered]),
            ("Open at month end", [count_cell(count) for count in still_open]),
        ],
        labels={
            "definition": "Excursion records opened in the month, and those closed in it, by "
            "their latest close, timed from the opening of the record to that close. Open at "
            "month end counts the excursions not closed then: open or awaiting review.",
            "counts": "Opened and Closed open Temperature excursions; the other figures are "
            "not links.",
            "empty_title": "No excursions",
            "empty": "No temperature excursions were opened, closed or open in these months.",
        },
    )
