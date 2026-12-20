"""Specimen section of Repository indicators (core.indicators; docs/product.md, 6.4).

3. Specimen flow: the specimens registered, dispatched, disposed and returned in the month, from
   their registration, dispatch, disposal and return custody events by occurrence time, in the
   repository time zone. Events are read as each specimen's History presents them
   (queries.flow_events): a custody correction amends the destination or custodians of the event
   it corrects, never its kind or time, so a corrected event counts once, in the month it
   occurred, and the correction itself is not an event. A specimen counts once per column and
   span however many such events it has there, as the Specimens register lists it once.
   Aliquots and derivatives are counted with primaries and again in a table of their own.

An event recorded after the figures were calculated is left out, whatever occurrence time it
carries. Two queries, counted and grouped by PostgreSQL (by month, then by total), whatever the
number of months, events or specimens.
"""

from django.db.models import BooleanField, Case, Count, Value, When
from django.db.models.functions import TruncMonth
from django.utils import timezone

from accounts.roles import require_role
from core.indicators import figures_table, link_cell, span_url

from .models import CustodyEvent, Specimen
from .queries import flow_events
from .services import READ_ROLES

# Drill-down: the Specimens register's event filter (specimens.list_forms.SpecimenFilter):
# the event kind, its local dates in TIME_ZONE (both inclusive) and the instant the figures
# were calculated. Rows are distinct specimens. The aliquot and derivative
# table adds the lineage filter. This is the only place the indicators page names them.
REGISTER = "specimens:specimen-list"
EVENT_DATES = ("event_from", "event_to", "event_until")
DERIVED = (("lineage", "derived"),)
# Event kind, column heading (with the shorter form a phone shows where the longest headings set
# the table's width: core/_indicator_heading.html), and the verb of a count's accessible name.
FLOW = (
    (CustodyEvent.Kind.REGISTER, ("Registered", "Reg."), "registered"),
    (CustodyEvent.Kind.DISPATCH, ("Dispatched", "Sent"), "dispatched"),
    (CustodyEvent.Kind.DISPOSE, "Disposed", "disposed"),
    (CustodyEvent.Kind.RETURN, "Returned", "returned"),
)


def _counts(period):
    """{(span key, kind, derived): distinct specimens} for the months and the two totals."""
    zone = period.recent.zone
    events = (
        flow_events()
        .filter(
            kind__in=[kind for kind, _, _ in FLOW],
            occurred_at__gte=period.start,
            occurred_at__lt=period.end,
            recorded_at__lt=period.end,
        )
        .annotate(
            derived=Case(
                When(specimen__derivation_kind=Specimen.Kind.PRIMARY, then=Value(False)),
                default=Value(True),
                output_field=BooleanField(),
            )
        )
        .order_by()
    )
    counts = {}
    # A specimen has one lineage, so primaries plus the rest is every specimen, counted once.
    monthly = (
        events.annotate(month=TruncMonth("occurred_at", tzinfo=zone))
        .values_list("month", "kind", "derived")
        .annotate(specimens=Count("specimen", distinct=True))
    )
    for month, kind, derived, specimens in monthly:
        counts[(f"{timezone.localtime(month, zone):%Y-%m}", kind, derived)] = specimens
    totals = (
        events.filter(occurred_at__lt=period.recent.end)
        .annotate(
            span=Case(
                When(occurred_at__gte=period.recent.start, then=Value(period.recent.key)),
                default=Value(period.prior.key),
            )
        )
        .values_list("span", "kind", "derived")
        .annotate(specimens=Count("specimen", distinct=True))
    )
    for span, kind, derived, specimens in totals:
        counts[(span, kind, derived)] = specimens
    return counts


def _table(period, counts, key, title, lineages, *, noun, extra=(), empty):
    """One table of the section: a linked count per flow event for the specimens of `lineages`
    (False for primaries, True for aliquots and derivatives)."""
    columns = [
        (
            heading,
            [
                link_cell(
                    sum(counts.get((span.key, kind, derived), 0) for derived in lineages),
                    span_url(
                        span,
                        REGISTER,
                        *EVENT_DATES,
                        extra={"event": kind, **dict(extra)},
                        cutoff=period.now,
                    ),
                    f"{noun} {verb}",
                )
                for span in period.spans
            ],
        )
        for kind, heading, verb in FLOW
    ]
    table = figures_table(period, columns, labels={"empty": empty})
    return {"key": key, "title": title, **table}


def specimen_flow(period, user):
    require_role(user, *READ_ROLES)
    counts = _counts(period)
    tables = [
        _table(
            period,
            counts,
            "all",
            "All specimens",
            (False, True),
            noun="specimens",
            empty="No specimens were registered, dispatched, disposed or returned in these months.",
        ),
        _table(
            period,
            counts,
            "derived",
            "Aliquots and derivatives",
            (True,),
            noun="aliquots and derivatives",
            extra=DERIVED,
            empty="No aliquots or derivatives were registered, dispatched, disposed or returned "
            "in these months.",
        ),
    ]
    return {
        "tables": tables,
        "labels": {
            "definition": "Specimens with a registration, dispatch, disposal or return in the "
            "month, by when it occurred. A corrected event counts as the specimen's History "
            "shows it: once, in the month it occurred. All specimens includes the aliquots and "
            "derivatives, which the second table also shows on their own.",
            "counts": "Each count opens Specimens filtered to that event and those dates; a "
            "specimen counts once in a column however many such events it has there.",
            "empty_title": "No specimen flow",
            "empty": "No specimens were registered, dispatched, disposed or returned in these "
            "months.",
        },
        "empty": all(table["empty"] for table in tables),
    }
