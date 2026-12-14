"""Quality sections of Repository indicators (core.indicators; docs/product.md, 6.4).

5. Deviations: the deviations created in the month (when the report was created, not when the
   deviation was observed); those closed in the month, by their latest close, timed from the
   creation to that close; and the deviations not closed at the end of the month (open or
   awaiting review), read from each report's close and reopen events. A deviation closed,
   reopened and not closed again has no close; one closed again counts once, in the month of
   its latest close, as the Deviations register's close-date filter lists it.
6. Inventory accuracy: the box inventory audits completed in the month (cancelled and open
   audits are not counted, audit_lists.completed_audits), the distinct boxes they audited, the
   positions they checked and the share of those recorded as missing, unexpected or mismatched,
   all from the counts saved when each audit was completed. With distribution installed, also
   the allocations marked "Not found at its location" during picking in the month
   (distribution.indicators.not_found_picks).

Deviations read two queries (the reports that can touch the page's months, and their close and
reopen events); inventory accuracy reads one for the audits and one for the picks, whatever the
number of months or records.
"""

from django.apps import apps
from django.db.models import Q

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
    share_cell,
    span_url,
)

from .audit_lists import completed_audits
from .deviation_services import deviations as readable_deviations
from .models import DeviationEvent
from .services import audits as readable_audits

# Drill-down: the date-range filters of the Deviations and Inventory audits registers
# (quality.deviation_forms.FilterForm, quality.forms.FilterForm): local dates in TIME_ZONE,
# both ends inclusive, and for the current month the instant the figures were calculated.
# This is the only place the indicators page names them.
DEVIATIONS = "quality:deviation-list"
CREATED = ("created_from", "created_to", "created_until")
CLOSED = ("closed_from", "closed_to", "closed_until")
AUDITS = "quality:audit-list"
COMPLETED = ("completed_from", "completed_to", "completed_until")
DISCREPANCIES = ("missing", "unexpected", "mismatch")


def deviations(period, user):
    # Closed before the page's first month and never reopened since: closed throughout.
    relevant = (
        readable_deviations(actor=user)
        .select_related(None)
        .filter(created_at__lt=period.end)
        .filter(~Q(closed_at__lt=period.start) | Q(created_at__gte=period.start))
    )
    # A deviation has a close time only while it is closed (quality_dev_closure); reopening
    # clears it, so `closed_at` is the latest close.
    records = list(relevant.order_by().values_list("pk", "created_at", "closed_at"))
    changes = [
        (key, moment, kind == DeviationEvent.Kind.CLOSED)
        for key, moment, kind in DeviationEvent.objects.filter(
            deviation__in=relevant,
            kind__in=(DeviationEvent.Kind.CLOSED, DeviationEvent.Kind.REOPENED),
            recorded_at__lt=period.end,
        )
        .order_by()
        .values_list("deviation_id", "recorded_at", "kind")
    ]
    created = bucket(period, ((created_at, key) for key, created_at, _ in records))
    times = bucket(
        period,
        ((closed_at, closed_at - created_at) for _, created_at, closed_at in records if closed_at),
    )
    ordered = [sorted(values) for values in times]
    still_open = open_at_end(period, records, changes)
    spans = period.spans
    return figures_table(
        period,
        [
            (
                "Created",
                [
                    link_cell(len(keys), span_url(span, DEVIATIONS, *CREATED), "deviations created")
                    for span, keys in zip(spans, created, strict=True)
                ],
            ),
            (
                "Closed",
                [
                    link_cell(len(values), span_url(span, DEVIATIONS, *CLOSED), "deviations closed")
                    for span, values in zip(spans, ordered, strict=True)
                ],
            ),
            ("Median", [duration_cell(percentile(values, MEDIAN)) for values in ordered]),
            (P90_HEADING, [duration_cell(percentile(values, P90)) for values in ordered]),
            ("Open at month end", [count_cell(count) for count in still_open]),
        ],
        labels={
            "definition": "Deviations created in the month, and those closed in it, by their "
            "latest close, timed from the creation of the report to that close. Open at month "
            "end counts the deviations not closed then: open or awaiting review.",
            "counts": "Created and Closed open Deviations; the other figures are not links.",
            "empty_title": "No deviations",
            "empty": "No deviations were created, closed or open in these months.",
        },
    )


def inventory_accuracy(period, user):
    completed = list(
        completed_audits(readable_audits(actor=user).select_related(None))
        .filter(
            finalization__recorded_at__gte=period.start, finalization__recorded_at__lt=period.end
        )
        .order_by()
        .values_list("pk", "box_id", "finalization__recorded_at", "finalization__counts")
    )
    audits = bucket(period, ((moment, key) for key, _, moment, _ in completed))
    boxes = bucket(period, ((moment, box) for _, box, moment, _ in completed))
    # The counts saved at completion: one result per position checked.
    checked = bucket(period, ((moment, sum(counts.values())) for *_, moment, counts in completed))
    differing = bucket(
        period,
        (
            (moment, sum(counts.get(result, 0) for result in DISCREPANCIES))
            for *_, moment, counts in completed
        ),
    )
    spans = period.spans
    columns = [
        (
            "Audits",
            [
                link_cell(len(keys), span_url(span, AUDITS, *COMPLETED), "audits completed")
                for span, keys in zip(spans, audits, strict=True)
            ],
        ),
        ("Boxes", [count_cell(len(set(found))) for found in boxes]),
        ("Positions", [count_cell(sum(values)) for values in checked]),
        (
            "No match",
            [
                share_cell(sum(part), sum(whole))
                for part, whole in zip(differing, checked, strict=True)
            ],
        ),
    ]
    picks = ""
    if apps.is_installed("distribution"):
        from distribution.indicators import not_found_picks

        not_found = bucket(period, not_found_picks(period, user))
        columns.append(("Not found in picking", [count_cell(len(set(keys))) for keys in not_found]))
        picks = (
            " Not found in picking counts the allocations marked Not found at its location "
            "when picking for a request in the month."
        )
    return figures_table(
        period,
        columns,
        labels={
            "definition": "Box inventory audits completed in the month, the boxes they audited, "
            "the positions they checked and the share of those positions recorded as missing, "
            "unexpected or mismatched. Cancelled audits are not counted." + picks,
            "counts": "Audits opens Inventory audits; the other figures are not links.",
            "empty_title": "No completed audits",
            "empty": "No inventory audit was completed in these months"
            + (" and no allocation was marked not found." if picks else "."),
        },
    )
