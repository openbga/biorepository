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

7. Recipient-reported exceptions: the receipts of shipments received in the month (the received
   time on the receipt, by occurrence as the other counts), the items they cover and the share
   of those items with a receipt exception (missing, damaged, arrived thawed, does not match,
   other). A receipt is read as the shipment presents it after any correction: its latest
   version recorded before the figures were calculated gives the received time and the
   exceptions, so a corrected receipt counts once. No register lists receipt items, so none of
   these figures is a link. One query, with each version's items and exceptions counted.

`not_found_picks` supplies the picking figure of the inventory accuracy section, which the
quality app owns (quality.indicators).
"""

from django.db.models import Count, OuterRef, Subquery

from accounts.roles import require_role
from core.indicators import bucket, count_cell, duration_table, figures_table, share_cell, span_url

from .models import AllocationEvent, RequestDecision, Shipment, ShipmentItem, ShipmentReceipt
from .request_lists import counted_dispatches
from .services import READ_ROLES

# Drill-down: the date-range filters of the Requests and Shipments registers
# (distribution.request_lists): local dates in TIME_ZONE, both ends inclusive, rows distinct
# requests or shipments, and for the current month the instant the figures were calculated
# (inclusive), so the register lists the records counted and none recorded later that day.
# This is the only place the indicators page names them.
REGISTER_DATES = {
    "request": ("distribution:request-list", "decided_from", "decided_to", "decided_until"),
    "shipment": (
        "distribution:shipment-list",
        "dispatched_from",
        "dispatched_to",
        "dispatched_until",
    ),
}


def register_url(register, span):
    """The register filtered to the span's records: recorded on its local days and, for the
    current month, at or before the moment the figures were calculated."""
    return span_url(span, *REGISTER_DATES[register])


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
        link=lambda span: register_url("request", span),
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
        link=lambda span: register_url("shipment", span),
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


def not_found_picks(period, user):
    """(moment, allocation) for each time an allocation was marked "Not found at its location"
    during picking, by the pick time entered; one query. An allocation marked more than once in
    a span is one allocation there. A mark recorded after the figures were calculated is left
    out, whatever pick time it carries."""
    require_role(user, *READ_ROLES)
    return list(
        AllocationEvent.objects.filter(
            kind=AllocationEvent.Kind.NOT_FOUND,
            occurred_at__gte=period.start,
            occurred_at__lt=period.end,
            recorded_at__lt=period.end,
        )
        .order_by()
        .values_list("occurred_at", "allocation_id")
    )


def receipt_exceptions(period, user):
    require_role(user, *READ_ROLES)
    # Every version recorded by the calculation moment of the receipts that were, in some
    # version, received in the page's months; the latest version decides.
    items = (
        ShipmentItem.objects.filter(shipment=OuterRef("shipment"))
        .order_by()
        .values("shipment")
        .annotate(count=Count("id"))
        .values("count")
    )
    versions = (
        ShipmentReceipt.objects.filter(recorded_at__lt=period.end)
        .filter(
            shipment__in=ShipmentReceipt.objects.filter(
                recorded_at__lt=period.end,
                received_at__gte=period.start,
                received_at__lt=period.end,
            ).values("shipment_id")
        )
        .annotate(exceptions_count=Count("exceptions"), items_count=Subquery(items))
        .order_by("recorded_at", "id")
        .values_list("shipment_id", "received_at", "items_count", "exceptions_count")
    )
    # Ordered by recording, so each shipment keeps its latest version.
    latest = {shipment: (received, *figures) for shipment, received, *figures in versions}
    received = [(moment, shipment) for shipment, (moment, _, _) in latest.items()]
    covered = [(moment, count) for moment, count, _ in latest.values()]
    excepted = [(moment, found) for moment, _, found in latest.values()]
    receipts = bucket(period, received)
    item_counts = [sum(values) for values in bucket(period, covered)]
    exception_counts = [sum(values) for values in bucket(period, excepted)]
    return figures_table(
        period,
        [
            ("Receipts", [count_cell(len(keys)) for keys in receipts]),
            ("Items", [count_cell(count) for count in item_counts]),
            ("With exception", [count_cell(count) for count in exception_counts]),
            (
                "Share",
                [
                    share_cell(part, whole)
                    for part, whole in zip(exception_counts, item_counts, strict=True)
                ],
            ),
        ],
        labels={
            "definition": "Receipts of shipments received in the month, the items they cover "
            "and the share of those items the recipient reported missing, damaged, arrived "
            "thawed, not matching the manifest or with another exception. A corrected receipt "
            "counts once, as last corrected.",
            "counts": "No figure here is a link: no register lists receipt items.",
            "empty_title": "No receipts",
            "empty": "No receipts were recorded for shipments received in these months.",
        },
    )
