"""Repository indicators for managers (docs/product.md, 6.4): monthly figures from event history.

The page is a list of sections. Each section is registered here with the app that owns its
records and a loader in that app's `indicators` module, called as `loader(period, user)`, so a
later indicator adds one registration (and its template, if it needs another table shape)
without rewriting the page. A section whose app is not installed is absent; one whose
calculation fails shows its error in place.

Periods are calendar months in the repository time zone (`TIME_ZONE`): the last 12 complete
months and the current month up to the moment shown as "Figures calculated", one row each, with
a total for the 12 complete months beside the total for the 12 months before them. Elapsed
times are calendar time, reported as the median and 90th percentile (linear interpolation at
rank (n - 1) x p between the closest ranks, as PostgreSQL's `percentile_cont`) with the number
of cases. Everything is calculated on request; nothing is stored.

Two table shapes serve the sections: `duration_table` (one elapsed time per section) and
`figures_table` (any mix of linked counts, counts, elapsed times and shares, one column each);
a section can also show several figures tables under one definition (`TABLES`).
A count that a register can reproduce links to it through `span_url`; a figure counted at the
end of a span (`open_at_end`) and a share are never links.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction

from django.apps import apps
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from accounts.roles import require_role

from .dashboards import _read

ROLES = ("manager",)  # admin implies manager
MONTHS_SHOWN = 12  # complete months, plus the current month to date
DURATIONS = "core/_indicator_durations.html"
FIGURES = "core/_indicator_table.html"
TABLES = "core/_indicator_tables.html"  # several figures tables under one definition


@dataclass(frozen=True)
class IndicatorSection:
    key: str
    title: str
    app: str
    loader: str  # function name in `<app>.indicators`
    template: str = DURATIONS


SECTIONS = (
    IndicatorSection(
        "decision-time", "Request decision time", "distribution", "request_decision_time"
    ),
    IndicatorSection(
        "dispatch-time", "Approval to dispatch", "distribution", "approval_to_dispatch"
    ),
    IndicatorSection("specimen-flow", "Specimen flow", "specimens", "specimen_flow", TABLES),
    IndicatorSection("excursions", "Temperature excursions", "equipment", "excursions", FIGURES),
    IndicatorSection("deviations", "Deviations", "quality", "deviations", FIGURES),
    IndicatorSection(
        "inventory-accuracy", "Inventory accuracy", "quality", "inventory_accuracy", FIGURES
    ),
    IndicatorSection(
        "receipt-exceptions",
        "Recipient-reported exceptions",
        "distribution",
        "receipt_exceptions",
        FIGURES,
    ),
)


# --- period ---------------------------------------------------------------------------------


_MICROSECOND = timedelta(microseconds=1)


@dataclass(frozen=True)
class Span:
    """Local calendar months from `start` (inclusive) to `end` (exclusive), both instants in UTC.

    The current month ends one microsecond (the stored precision) after `until`, the moment the
    figures are calculated, so nothing recorded after that moment counts, even when its time is
    later that day or month; its register link carries `until` as well. Bounds are instants:
    arithmetic and comparisons run on the UTC timeline, and only the link's dates are read in the
    repository time zone, so a clock change (a repeated or skipped local hour) never moves them."""

    key: str
    start: datetime
    end: datetime
    zone: object
    until: datetime | None = None  # the current month's calculation moment, else None

    @property
    def current(self):
        return self.until is not None

    @property
    def first_day(self):
        return timezone.localtime(self.start, self.zone).date()

    @property
    def last_day(self):
        """The last local day in the span: the month's last day, or today for the current month
        (whose link also stops at `until`)."""
        return timezone.localtime(self.end - _MICROSECOND, self.zone).date()

    def __contains__(self, moment):
        return self.start <= moment.astimezone(UTC) < self.end


@dataclass(frozen=True)
class Period:
    now: datetime  # the calculation moment, in the repository time zone, for display
    months: tuple  # Span per month, newest (the current month to date) first
    recent: Span  # the 12 complete months
    prior: Span  # the 12 months before them

    @property
    def start(self):
        return self.prior.start

    @property
    def end(self):
        return self.months[0].end

    @property
    def spans(self):
        """Every row of a section's table: the months, then the two totals."""
        return (*self.months, self.recent, self.prior)

    def month_index(self, moment):
        """Position in `months` of the month holding `moment`, or None outside the page."""
        if not self.start <= moment.astimezone(UTC) < self.end:
            return None
        local = timezone.localtime(moment, self.now.tzinfo)
        first = self.months[0].first_day
        index = (first.year - local.year) * 12 + (first.month - local.month)
        return index if 0 <= index < len(self.months) else None


def _month_start(year, month, zone):
    """The instant (UTC) local midnight begins the month."""
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return datetime(year, month, 1, tzinfo=zone).astimezone(UTC)


def period(now=None):
    """The page's months in the repository time zone, for the moment `now` (default: now)."""
    # TIME_ZONE itself, as the registers' date filters use, whatever zone a request activated.
    zone = timezone.get_default_timezone()
    now = timezone.localtime(now or timezone.now(), zone)
    until = now.astimezone(UTC)
    # starts[0] is the start of next month, starts[1] the current month's, and so on back.
    starts = [_month_start(now.year, now.month + 1 - i, zone) for i in range(2 * MONTHS_SHOWN + 2)]

    def month(begin, end, until=None):
        return Span(f"{timezone.localtime(begin, zone):%Y-%m}", begin, end, zone, until)

    months = (
        month(starts[1], until + _MICROSECOND, until),
        *(month(starts[i + 1], starts[i]) for i in range(1, MONTHS_SHOWN + 1)),
    )
    recent = Span("recent", starts[MONTHS_SHOWN + 1], starts[1], zone)
    prior = Span("prior", starts[2 * MONTHS_SHOWN + 1], starts[MONTHS_SHOWN + 1], zone)
    return Period(now=now, months=months, recent=recent, prior=prior)


def span_url(span, route, start, end, until, extra=None):
    """The register `route` filtered to the span's records by its date-range filter (query
    parameters `start` and `end`: the span's local days, both inclusive) and, for the current
    month, its `until` cutoff: the moment the figures were calculated, so the register lists
    the records counted and none recorded later that day. `extra` adds the register's other
    filters (a mapping of query parameters), placed first."""
    query = {**(extra or {}), start: f"{span.first_day:%Y-%m-%d}", end: f"{span.last_day:%Y-%m-%d}"}
    if span.until is not None:
        # Repository-local time with its UTC offset: readable, and exact in a repeated hour.
        query[until] = timezone.localtime(span.until, span.zone).isoformat()
    return reverse(route, query=query)


def bucket(period, pairs):
    """The values of (moment, value) pairs falling in each of `period.spans`, in that order."""
    found = [[] for _ in period.spans]
    totals = tuple(enumerate((period.recent, period.prior), start=len(period.months)))
    for moment, value in pairs:
        index = period.month_index(moment)
        if index is not None:
            found[index].append(value)
        for position, span in totals:
            if moment in span:
                found[position].append(value)
    return found


def open_at_end(period, records, changes):
    """How many records were open (not closed) at the end of each of `period.spans`; for the
    current month, at the moment the figures were calculated.

    `records` are (key, opened, closed) rows: when the record was opened and its current close
    (None while it is open). `changes` are their (key, moment, closed) close and reopen events.
    A record is open from its opening to a close and from each reopening to the next close, so
    one closed, reopened and closed again counts as open in between. The record's own close is
    its latest, whatever the events hold."""
    history = {key: [] for key, _, _ in records}
    for key, moment, closed in changes:
        if key in history:
            history[key].append((moment, not closed))  # a reopening sorts after a close it ties
    counts = [0] * len(period.spans)
    for key, opened, closed_at in records:
        moves = sorted(history[key])
        if closed_at is not None:
            moves.append((closed_at, False))
        for position, span in enumerate(period.spans):
            if opened >= span.end:
                continue
            is_open = True
            for moment, state in moves:
                if moment >= span.end:
                    break
                is_open = state
            counts[position] += is_open
    return counts


# --- elapsed times --------------------------------------------------------------------------

MEDIAN = Fraction(1, 2)
P90 = Fraction(9, 10)


def percentile(ordered, fraction):
    """`fraction` percentile of ascending timedeltas, interpolating between the closest ranks."""
    if not ordered:
        return None
    rank = fraction * (len(ordered) - 1)
    low = int(rank)
    if low + 1 >= len(ordered):
        return ordered[low]
    span = (ordered[low + 1] - ordered[low]) // _MICROSECOND
    return ordered[low] + round(span * (rank - low)) * _MICROSECOND


@dataclass(frozen=True)
class Timing:
    cases: int
    median: timedelta | None
    p90: timedelta | None


def timing(durations):
    ordered = sorted(durations)
    return Timing(len(ordered), percentile(ordered, MEDIAN), percentile(ordered, P90))


def elapsed(value):
    """A calendar duration for reading, to the minute: `12 min`, `5 h 4 min`, `3 d 2 h`, with a
    no-break space between each number and its unit."""
    if value is None:
        return ""
    minutes = round(value / timedelta(minutes=1))
    if minutes < 1:
        return "under 1\N{NO-BREAK SPACE}min"
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    # A number stays with its unit when a narrow column wraps the figure.
    if days:
        parts = ((days, "d"), (hours, "h"))
    elif hours:
        parts = ((hours, "h"), (minutes, "min"))
    else:
        parts = ((minutes, "min"),)
    return " ".join(f"{number}\N{NO-BREAK SPACE}{unit}" for number, unit in parts)


def iso_duration(value):
    """The same duration for a <time datetime> attribute (whole minutes)."""
    if value is None:
        return ""
    minutes = round(value / timedelta(minutes=1))
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    return f"P{days}DT{hours}H{minutes}M"


def duration_cells(result):
    return {
        "cases": result.cases,
        "median": elapsed(result.median),
        "median_iso": iso_duration(result.median),
        "p90": elapsed(result.p90),
        "p90_iso": iso_duration(result.p90),
    }


def duration_table(period, cases, records, link, *, labels):
    """Rows for a durations section (`core/_indicator_durations.html`).

    `cases` are (moment, elapsed) pairs counted in the month of `moment`; `records` are
    (moment, record key) pairs whose distinct keys per span are the linked register's rows, and
    `link(span)` is the register filtered to that span: its local dates `first_day` to
    `last_day`, and up to `until` for the current month."""
    rows = [
        {
            "span": span,
            **duration_cells(timing(values)),
            "records": len(set(keys)),
            "url": link(span),
        }
        for span, values, keys in zip(
            period.spans, bucket(period, cases), bucket(period, records), strict=True
        )
    ]
    months = len(period.months)
    return {
        "rows": rows[:months],
        "totals": rows[months:],
        "labels": labels,
        "empty": not any(r["records"] or r["cases"] for r in rows),
    }


# --- figures --------------------------------------------------------------------------------


def link_cell(count, url, noun):
    """A count the register at `url` lists: the only kind of cell that is a link."""
    return {"kind": "link", "value": count, "url": url, "noun": noun}


def count_cell(count):
    return {"kind": "count", "value": count}


def duration_cell(value):
    """An elapsed time, or a dash for None (no cases)."""
    return {"kind": "duration", "text": elapsed(value), "iso": iso_duration(value)}


def share_cell(part, whole):
    """`part` of `whole` as a percentage to one decimal place (ties to even), or a dash when
    there is nothing to take a share of."""
    if not whole:
        return {"kind": "share", "text": ""}
    share = (Decimal(100 * part) / Decimal(whole)).quantize(Decimal("0.1"), ROUND_HALF_EVEN)
    return {"kind": "share", "text": f"{share}%"}


# A heading and the shorter form a phone shows, where the heading's longest word would set the
# column's width (core/_indicator_heading.html).
P90_HEADING = ("90th percentile", "90th pct.")


def figures_table(period, columns, *, labels):
    """Rows for a figures section (`core/_indicator_table.html`). `columns` are (heading, cells)
    pairs, the cells one per span of `period.spans`; a heading is its text, or (text, shorter
    text for a phone). The section reads as empty when no count in it is above zero."""
    rows = [
        {"span": span, "cells": [cells[position] for _, cells in columns]}
        for position, span in enumerate(period.spans)
    ]
    months = len(period.months)
    headings = [(h, "") if isinstance(h, str) else h for h, _ in columns]
    return {
        "columns": [{"label": label, "short": short} for label, short in headings],
        "rows": rows[:months],
        "totals": rows[months:],
        "labels": labels,
        "empty": not any(cell.get("value") for row in rows for cell in row["cells"]),
    }


# --- page -----------------------------------------------------------------------------------


def _load(section, data_period, user):
    loader = import_string(f"{section.app}.indicators.{section.loader}")
    return loader(data_period, user)


def indicators_context(user, now=None):
    require_role(user, *ROLES)
    data_period = period(now)
    sections = []
    for section in SECTIONS:
        if not apps.is_installed(section.app):
            continue
        data = _read(section.key, _load, section, data_period, user)
        sections.append(
            {
                "key": section.key,
                "title": section.title,
                "template": section.template,
                "error": data is None,
                **(data or {}),
            }
        )
    return {
        "calculated_at": data_period.now,
        "period": data_period,
        "sections": sections,
        "toc": [(s["key"], s["title"]) for s in sections],
    }
