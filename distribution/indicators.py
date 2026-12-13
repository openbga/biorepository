"""Distribution sections of Repository indicators (core.indicators; docs/product.md, 6.4).

1. Request decision time: each request decision recorded in the month (approved, rejected or
   returned for changes), timed from the submission it decided to the decision being recorded.
   A request cancelled before a decision has no decision and is not counted.
2. Approval to dispatch: each shipment dispatched in the month (request_lists.counted_dispatches,
   the Shipments register's own rule, so cancelled shipments are excluded), timed from the latest
   approval of its request recorded strictly before the dispatch time to the dispatch. A shipment
   whose request has no approval recorded before then is listed but not timed.

Each section reads its records in one query, whatever the number of months or records. The
linked count is the number of distinct records the register lists for the same dates; it can
differ from the cases (a request decided twice in a month is one row of the register).
"""

from django.db.models import OuterRef, Subquery
from django.urls import reverse

from core.indicators import duration_table

from .models import RequestDecision, Shipment
from .request_lists import counted_dispatches

# Drill-down: the date-range filters of the Requests and Shipments registers
# (distribution.request_lists): local dates in TIME_ZONE, both ends inclusive, rows distinct
# requests or shipments. This is the only place the indicators page names them.
REGISTER_DATES = {
    "request": ("distribution:request-list", "decided_from", "decided_to"),
    "shipment": ("distribution:shipment-list", "dispatched_from", "dispatched_to"),
}


def register_url(register, first_day, last_day):
    """The register filtered to records whose date falls between the two local days."""
    route, start, end = REGISTER_DATES[register]
    return f"{reverse(route)}?{start}={first_day:%Y-%m-%d}&{end}={last_day:%Y-%m-%d}"


def request_decision_time(period, user):
    decisions = list(
        RequestDecision.objects.filter(recorded_at__gte=period.start, recorded_at__lt=period.end)
        .order_by()  # duration_table buckets and sorts; the default ordering is unused
        .values_list("recorded_at", "submission__submitted_at", "submission__request_id")
    )
    return duration_table(
        period,
        cases=[(decided, decided - submitted) for decided, submitted, _ in decisions],
        records=[(decided, request) for decided, _, request in decisions],
        link=lambda first, last: register_url("request", first, last),
        labels={
            "cases": "Cases",
            "records": "Requests decided",
            "noun": "requests",
            "definition": "Each decision recorded in the month, including returns for changes, "
            "timed from the submission it decided.",
            "counts": "Requests decided counts each request once and opens Requests; Cases "
            "counts each decision.",
            "empty_title": "No request decisions",
            "empty": "No request decisions were recorded in these months.",
        },
    )


def approval_to_dispatch(period, user):
    latest_approval = (
        RequestDecision.objects.filter(
            submission__request=OuterRef("request"),
            decision=RequestDecision.Decision.APPROVE,
            recorded_at__lt=OuterRef("dispatched_at"),
        )
        .order_by("-recorded_at")
        .values("recorded_at")[:1]
    )
    shipments = list(
        counted_dispatches(Shipment.objects)
        .filter(dispatched_at__gte=period.start, dispatched_at__lt=period.end)
        .annotate(approved_at=Subquery(latest_approval))
        .order_by()
        .values_list("pk", "dispatched_at", "approved_at")
    )
    return duration_table(
        period,
        cases=[
            (dispatched, dispatched - approved)
            for _, dispatched, approved in shipments
            if approved is not None
        ],
        records=[(dispatched, pk) for pk, dispatched, _ in shipments],
        link=lambda first, last: register_url("shipment", first, last),
        labels={
            "cases": "Cases",
            "records": "Shipments dispatched",
            "noun": "shipments",
            "definition": "Each shipment dispatched in the month, timed from the latest approval "
            "of its request recorded before the dispatch.",
            "counts": "Shipments dispatched counts each dispatch and opens Shipments; Cases "
            "counts those with an approval recorded before the dispatch.",
            "empty_title": "No dispatches",
            "empty": "No shipments were dispatched in these months.",
        },
    )
