"""Repository indicators 4 to 6 (equipment.indicators, quality.indicators; docs/product.md, 6.4):
temperature excursions, deviations and inventory accuracy.

Excursions and deviations are opened, closed and reopened through their services under a set
clock, so their timelines hold the close and reopen entries the page reads. Audits and
not-found picks are written directly with explicit times; their history tables accept inserts.
The repository time zone is America/New_York, whose clocks go back on 2026-11-01. All data is
synthetic.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from django.apps import apps
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.indicators import elapsed, indicators_context, period
from distribution.models import AllocationEvent
from distribution.tests import conftest as distribution_fixtures
from distribution.tests.conftest import allocate, approved_request
from equipment import services as equipment_services
from equipment.models import Excursion
from equipment.tests import conftest as equipment_fixtures
from equipment.tests.test_services import close, in_review, reopen
from quality import deviation_services
from quality.models import AuditFinalization, Deviation, InventoryAudit
from quality.tests.test_deviations import create, review, submit

people = distribution_fixtures.people
world = distribution_fixtures.world
dist = distribution_fixtures.dist
tank = equipment_fixtures.tank

pytestmark = pytest.mark.django_db

ZONE = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=ZONE)
MICROSECOND = timedelta(microseconds=1)
URL = "/dashboards/indicators/"
KEYS = ("excursions", "deviations", "inventory-accuracy")
NBSP = "\N{NO-BREAK SPACE}"


@pytest.fixture(autouse=True)
def repository_time_zone(settings):
    settings.TIME_ZONE = ZONE.key


def local(*args):
    return datetime(*args, tzinfo=ZONE)


def at(moment):
    """Run the services as if the clock read `moment`."""
    return patch("django.utils.timezone.now", return_value=moment)


def section(user, key, now=NOW):
    context = indicators_context(user, now=now)
    found = {s["key"]: s for s in context["sections"]}[key]
    assert not found["error"]
    return found


def headings(found):
    return [column["label"] for column in found["columns"]]


def figures(found, span):
    """{column heading: cell} of the month or total `span` ("2026-11", "recent", "prior")."""
    row = next(row for row in found["rows"] + found["totals"] if row["span"].key == span)
    return dict(zip(headings(found), row["cells"], strict=True))


def values(found, span):
    """The row as plain values: counts as numbers, times and shares as text, a dash as ""."""
    return {
        heading: cell["value"] if "value" in cell else cell["text"].replace(NBSP, " ")
        for heading, cell in figures(found, span).items()
    }


def links(found):
    """(span key, heading, cell) for every linked count of a section."""
    return [
        (row["span"].key, heading, cell)
        for row in found["rows"] + found["totals"]
        for heading, cell in zip(headings(found), row["cells"], strict=True)
        if cell["kind"] == "link"
    ]


def toolbar(page):
    """The register's filter form: what its Apply button resubmits."""
    start = page.index('<form class="vr-grid-toolbar"')
    return page[start : page.index("</form>", start)]


def assert_registers_agree(client, user, keys=KEYS, now=NOW):
    """Every linked count is the number of rows its register lists for that link."""
    client.force_login(user)
    checked = 0
    for key in keys:
        for span, heading, cell in links(section(user, key, now=now)):
            response = client.get(cell["url"])
            assert response.status_code == 200, cell["url"]
            page_obj = response.context["page_obj"]
            assert page_obj.paginator.count == cell["value"], (key, span, heading, cell["url"])
            assert len(page_obj.object_list) == min(cell["value"], 25), (key, span, heading)
            checked += 1
    return checked


# --- builders -------------------------------------------------------------------------------


def excursion(people, tank, opened):
    """An excursion opened and submitted for review at `opened`."""
    with at(opened):
        return in_review(people, tank)


def close_at(people, record, moment):
    with at(moment):
        return close(people["manager"], record)


def reopen_at(people, record, moment):
    with at(moment):
        return reopen(people["manager"], record)


def reclose_at(people, record, moment):
    with at(moment):
        record.refresh_from_db()
        submitted = equipment_services.submit_excursion(
            actor=people["technician"], excursion_id=record.pk, expected_revision=record.revision
        )
        return close(people["manager"], submitted)


def deviation(people, created, closed=None):
    with at(created):
        report = create(people, complete=True)
    return close_deviation(people, report, closed) if closed else report


def close_deviation(people, report, moment):
    with at(moment):
        report.refresh_from_db()
        return review(people, submit(people, report))


def reopen_deviation(people, report, moment):
    with at(moment):
        report.refresh_from_db()
        return deviation_services.reopen_deviation(
            actor=people["manager"],
            deviation_id=report.pk,
            expected_revision=report.revision,
            reason="Synthetic evidence added",
        )


def audit(people, box, finalized=None, *, outcome="completed", counts=None):
    """An inventory audit of `box`, finalized at `finalized` (left open without it)."""
    record = InventoryAudit.objects.create(
        box=box,
        box_code=box.code,
        box_revision=box.revision,
        location={},
        positions=[],
        created_at=(finalized or NOW) - timedelta(hours=2),
        created_by=people["technician"],
        reason="Synthetic stock check",
    )
    if finalized is not None:
        completed = outcome == "completed"
        AuditFinalization.objects.create(
            audit=record,
            outcome=outcome,
            recorded_at=finalized,
            actor=people["technician"],
            reason="Synthetic finalization",
            counts=(counts or {"match": 10, "missing": 0, "unexpected": 0, "mismatch": 0})
            if completed
            else {},
        )
    return record


@pytest.fixture
def allocations(people, dist, world):
    """Two allocations of an approved request, to mark not found."""
    request = approved_request(people, dist, world)
    return allocate(people, request, dist.specimens[:2])


def not_found(people, allocation, occurred_at, recorded_at=None):
    return AllocationEvent.objects.create(
        allocation=allocation,
        kind=AllocationEvent.Kind.NOT_FOUND,
        actor=people["technician"],
        occurred_at=occurred_at,
        recorded_at=recorded_at or occurred_at,
        reason="Synthetic pick: tube not at its position",
    )


# --- excursions -----------------------------------------------------------------------------


@pytest.fixture
def excursion_history(people, tank):
    """Excursions over four months, with a close, a reopening and a second close."""
    a = excursion(people, tank, local(2026, 9, 10, 9))
    close_at(people, a, local(2026, 9, 12, 9))
    # Closed in September, reopened in October, closed again in November: November's close.
    b = excursion(people, tank, local(2026, 9, 20, 9))
    close_at(people, b, local(2026, 9, 25, 9))
    reopen_at(people, b, local(2026, 10, 5, 9))
    reclose_at(people, b, local(2026, 11, 3, 9))
    # Closed in October and reopened in November, not closed again: no close in any month.
    c = excursion(people, tank, local(2026, 10, 15, 9))
    close_at(people, c, local(2026, 10, 20, 9))
    reopen_at(people, c, local(2026, 11, 10, 9))
    # 22:00 local on 2026-10-31 is already 2026-11-01 in UTC: October locally. Awaiting review.
    d = excursion(people, tank, local(2026, 10, 31, 22))
    # Opened in the 12 months before, never closed.
    e = excursion(people, tank, local(2025, 6, 1, 9))
    # Opened and closed before the page's first month: never on the page.
    f = excursion(people, tank, local(2024, 5, 1, 9))
    close_at(people, f, local(2024, 6, 1, 9))
    g = excursion(people, tank, local(2026, 12, 2, 9))
    close_at(people, g, local(2026, 12, 5, 9))
    # Opened at the end of November, closed an hour later in December.
    h = excursion(people, tank, local(2026, 11, 30, 23, 30))
    close_at(people, h, local(2026, 12, 1, 0, 30))
    return {"a": a, "b": b, "c": c, "d": d, "e": e, "f": f, "g": g, "h": h}


def test_excursions_count_openings_and_time_the_latest_close(people, excursion_history):
    found = section(people["manager"], "excursions")
    assert headings(found) == [
        "Opened",
        "Closed",
        "Median",
        "90th percentile",
        "Open at month end",
    ]
    assert values(found, "2026-09") == {
        "Opened": 2,
        "Closed": 1,  # a; b's September close was replaced by its November one
        "Median": "2 d 0 h",
        "90th percentile": "2 d 0 h",
        "Open at month end": 1,  # e; a and b were closed
    }
    assert values(found, "2026-10") == {
        "Opened": 2,  # c, and d at 22:00 on the 31st
        "Closed": 0,  # c's close was undone by its reopening
        "Median": "",
        "90th percentile": "",
        "Open at month end": 3,  # b (reopened on the 5th), d, e; c was closed then
    }
    assert values(found, "2026-11") == {
        "Opened": 1,  # h
        # b, from its opening on 2026-09-20 to its latest close, across the clock change.
        "Closed": 1,
        "Median": "44 d 1 h",
        "90th percentile": "44 d 1 h",
        "Open at month end": 4,  # c (reopened on the 10th), d, e, h (closed after midnight)
    }
    assert values(found, "2026-12") == {
        "Opened": 1,  # g
        "Closed": 2,  # g after 3 d and h after 1 h
        "Median": "1 d 12 h",
        "90th percentile": "2 d 16 h",
        "Open at month end": 3,  # c, d, e at the moment the figures were calculated
    }
    assert values(found, "2026-08")["Open at month end"] == 1  # e, before the others existed
    assert values(found, "recent") == {
        "Opened": 5,
        "Closed": 2,  # a (2 d) and b (44 d 1 h), pooled
        "Median": "23 d 0 h",
        "90th percentile": "39 d 20 h",
        "Open at month end": 4,  # at the end of its last month, November
    }
    assert values(found, "prior") == {
        "Opened": 1,
        "Closed": 0,
        "Median": "",
        "90th percentile": "",
        "Open at month end": 1,
    }
    # Times are machine-readable to the minute; only the two counts a register lists are links.
    november = figures(found, "2026-11")
    assert november["Median"]["iso"] == "P44DT1H0M"
    assert [h for h, cell in november.items() if cell["kind"] == "link"] == ["Opened", "Closed"]


def test_an_excursion_closed_before_the_page_and_reopened_since_is_open_again(people, tank):
    """The excursions the page reads are bounded by its months, but one closed years ago and
    reopened inside them is read, with the close and reopen entries that precede the page."""
    old = excursion(people, tank, local(2023, 3, 1, 9))
    close_at(people, old, local(2023, 3, 5, 9))
    reopen_at(people, old, local(2026, 10, 10, 9))
    found = section(people["manager"], "excursions")
    assert values(found, "2026-09")["Open at month end"] == 0
    assert values(found, "2026-10")["Open at month end"] == 1
    assert values(found, "2026-12")["Open at month end"] == 1
    assert values(found, "recent")["Opened"] == 0
    reclose_at(people, old, local(2026, 11, 2, 9))
    found = section(people["manager"], "excursions")
    assert values(found, "2026-10")["Open at month end"] == 1  # still open at the end of October
    assert values(found, "2026-11")["Open at month end"] == 0
    november = values(found, "2026-11")
    assert (november["Closed"], november["Median"]) == (1, "1342 d 0 h")  # from its opening


# --- deviations -----------------------------------------------------------------------------


@pytest.fixture
def deviation_history(people):
    # Created at 22:00 local on 2026-10-31 (2026-11-01 in UTC), closed two days later.
    a = deviation(people, local(2026, 10, 31, 22), closed=local(2026, 11, 2, 22))
    # Closed in November, reopened, closed again in December: December's close.
    b = deviation(people, local(2026, 11, 5, 9), closed=local(2026, 11, 6, 9))
    reopen_deviation(people, b, local(2026, 11, 20, 9))
    close_deviation(people, b, local(2026, 12, 4, 9))
    # Created ten minutes into November; observed 20 minutes earlier, in October.
    c = deviation(people, local(2026, 11, 1, 0, 10))
    d = deviation(people, local(2026, 12, 1, 9))
    # Closed in November and reopened in December, not closed again: no close in any month.
    e = deviation(people, local(2026, 11, 12, 9), closed=local(2026, 11, 14, 9))
    reopen_deviation(people, e, local(2026, 12, 2, 9))
    return {"a": a, "b": b, "c": c, "d": d, "e": e}


def test_deviations_count_creation_and_time_the_latest_close(people, deviation_history):
    found = section(people["manager"], "deviations")
    assert headings(found) == [
        "Created",
        "Closed",
        "Median",
        "90th percentile",
        "Open at month end",
    ]
    assert values(found, "2026-10") == {
        "Created": 1,
        "Closed": 0,
        "Median": "",
        "90th percentile": "",
        "Open at month end": 1,
    }
    assert values(found, "2026-11") == {
        "Created": 3,  # b, c, e
        "Closed": 1,  # a, 2 d and the repeated hour; b's and e's November closes were undone
        "Median": "2 d 1 h",
        "90th percentile": "2 d 1 h",
        "Open at month end": 2,  # b (reopened on the 20th) and c; e was closed then
    }
    assert values(found, "2026-12") == {
        "Created": 1,
        "Closed": 1,  # b, from its creation on 2026-11-05 to its latest close
        "Median": "29 d 0 h",
        "90th percentile": "29 d 0 h",
        "Open at month end": 3,  # c, d and e (reopened on the 2nd)
    }
    assert values(found, "recent") == {
        "Created": 4,
        "Closed": 1,
        "Median": "2 d 1 h",
        "90th percentile": "2 d 1 h",
        "Open at month end": 2,
    }
    assert values(found, "prior")["Open at month end"] == 0
    # The creation counts, not the observation: c was observed in October.
    observed = Deviation.objects.get(pk=deviation_history["c"].pk).occurred_at
    assert observed < local(2026, 11, 1) and values(found, "2026-10")["Created"] == 1


# --- inventory accuracy ---------------------------------------------------------------------


@pytest.fixture
def audit_history(people, world, allocations):
    counts = {"match": 17, "missing": 1, "unexpected": 1, "mismatch": 1}
    # Two audits of one box and one of another in November; 22:00 on the 30th is December in UTC.
    audit(people, world.box, local(2026, 11, 4, 9), counts=counts)
    audit(people, world.box, local(2026, 11, 30, 22))
    audit(people, world.box2, local(2026, 11, 12, 9), counts={"match": 5, "missing": 1})
    # Cancelled and open audits are not counted, whatever their dates.
    audit(people, world.box2, local(2026, 11, 13, 9), outcome="cancelled")
    audit(people, world.box2)
    audit(people, world.box, local(2026, 12, 2, 9), counts={"match": 8, "mismatch": 0})
    audit(people, world.box, local(2025, 3, 3, 9), counts={"match": 3, "unexpected": 1})
    first, second = allocations
    # The same allocation marked not found twice in November is one allocation; marked again in
    # December it counts there too, and once in a total that holds both.
    not_found(people, first, local(2026, 11, 6, 9))
    not_found(people, first, local(2026, 11, 7, 9))
    not_found(people, second, local(2026, 11, 30, 23))
    not_found(people, first, local(2026, 12, 3, 9))
    not_found(people, second, local(2025, 12, 1, 0))  # the first instant of the 12 months


def test_inventory_accuracy_reads_the_counts_saved_at_completion(people, audit_history):
    found = section(people["manager"], "inventory-accuracy")
    assert headings(found) == [
        "Audits",
        "Boxes",
        "Positions",
        "No match",
        "Not found in picking",
    ]
    assert values(found, "2026-11") == {
        "Audits": 3,
        "Boxes": 2,
        "Positions": 36,  # 20 + 10 + 6
        "No match": "11.1%",  # 3 + 0 + 1 of 36
        "Not found in picking": 2,
    }
    assert values(found, "2026-12") == {
        "Audits": 1,
        "Boxes": 1,
        "Positions": 8,
        "No match": "0.0%",
        "Not found in picking": 1,
    }
    assert values(found, "2026-10") == {
        "Audits": 0,
        "Boxes": 0,
        "Positions": 0,
        "No match": "",  # nothing to take a share of
        "Not found in picking": 0,
    }
    # Totals pool the audits: distinct boxes and allocations, and the share of all positions.
    assert values(found, "recent") == {
        "Audits": 3,
        "Boxes": 2,
        "Positions": 36,
        "No match": "11.1%",
        "Not found in picking": 2,
    }
    assert values(found, "prior") == {
        "Audits": 1,
        "Boxes": 1,
        "Positions": 4,
        "No match": "25.0%",
        "Not found in picking": 0,
    }
    cells = figures(found, "2026-11")
    assert [h for h, cell in cells.items() if cell["kind"] == "link"] == ["Audits"]


def test_a_not_found_mark_recorded_after_the_figures_is_left_out(people, allocations):
    first, second = allocations
    not_found(people, first, NOW - timedelta(hours=1))
    # Entered with an earlier pick time but recorded after the calculation moment.
    not_found(people, second, NOW - timedelta(hours=2), recorded_at=NOW + timedelta(minutes=5))
    found = section(people["manager"], "inventory-accuracy")
    assert values(found, "2026-12")["Not found in picking"] == 1


def test_the_picking_column_needs_distribution(people, world, monkeypatch):
    audit(people, world.box, local(2026, 11, 4, 9))
    installed = apps.is_installed
    monkeypatch.setattr(
        apps, "is_installed", lambda name: name != "distribution" and installed(name)
    )
    context = indicators_context(people["manager"], now=NOW)
    found = {s["key"]: s for s in context["sections"]}
    assert "decision-time" not in found and "dispatch-time" not in found
    accuracy = found["inventory-accuracy"]
    assert headings(accuracy) == ["Audits", "Boxes", "Positions", "No match"]
    assert "picking" not in accuracy["labels"]["definition"]


@pytest.mark.parametrize(
    ("missing", "absent"),
    [("equipment", {"excursions"}), ("quality", {"deviations", "inventory-accuracy"})],
)
def test_a_section_whose_app_is_not_installed_is_absent(people, monkeypatch, missing, absent):
    installed = apps.is_installed
    monkeypatch.setattr(apps, "is_installed", lambda name: name != missing and installed(name))
    keys = {s["key"] for s in indicators_context(people["manager"], now=NOW)["sections"]}
    others = {"decision-time", "dispatch-time", "specimen-flow", "receipt-exceptions"}
    assert keys == others | set(KEYS) - absent


@pytest.mark.parametrize("key", KEYS)
def test_a_failed_section_shows_its_error_in_place(client, people, monkeypatch, key):
    def unavailable(period, user):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    app, loader = {
        "excursions": ("equipment", "excursions"),
        "deviations": ("quality", "deviations"),
        "inventory-accuracy": ("quality", "inventory_accuracy"),
    }[key]
    monkeypatch.setattr(f"{app}.indicators.{loader}", unavailable)
    client.force_login(people["manager"])
    response = client.get(URL)
    assert response.status_code == 200
    sections = {s["key"]: s for s in response.context["sections"]}
    assert [k for k, s in sections.items() if s["error"]] == [key]
    assert response.content.decode().count("This indicator could not be calculated") == 1


def test_sections_with_no_records_read_as_empty(client, people):
    client.force_login(people["manager"])
    response = client.get(URL)
    sections = {s["key"]: s for s in response.context["sections"]}
    assert all(sections[key]["empty"] for key in KEYS)
    html = response.content.decode()
    assert "No temperature excursions were opened, closed or open in these months." in html
    assert "No deviations were created, closed or open in these months." in html
    assert "No inventory audit was completed in these months" in html


# --- drill-down -----------------------------------------------------------------------------


def test_linked_counts_equal_the_rows_the_registers_show(
    client, people, excursion_history, deviation_history, audit_history
):
    """Every month and both totals of every linked figure: opened, closed, created, closed and
    completed, with records either side of local midnight and reopened ones."""
    # 13 months and 2 totals of 5 linked figures.
    assert assert_registers_agree(client, people["manager"]) == 15 * 5
    seen = {
        (key, span, heading): cell["value"]
        for key in KEYS
        for span, heading, cell in links(section(people["manager"], key))
    }
    assert seen["excursions", "2026-10", "Opened"] == 2
    assert seen["excursions", "2026-11", "Closed"] == 1
    assert seen["excursions", "2026-12", "Closed"] == 2
    assert seen["excursions", "recent", "Opened"] == 5
    assert seen["deviations", "2026-11", "Created"] == 3
    assert seen["deviations", "2026-12", "Closed"] == 1
    assert seen["inventory-accuracy", "2026-11", "Audits"] == 3
    assert seen["inventory-accuracy", "prior", "Audits"] == 1


LIFECYCLE = """
select
  (select count(*) from {table} x where x.{opened} >= %(s)s and x.{opened} < %(e)s),
  (select count(*) from {table} x
    where x.status = 'closed' and x.closed_at >= %(s)s and x.closed_at < %(e)s),
  (select percentile_cont(0.5) within group (order by x.closed_at - x.{opened}) from {table} x
    where x.status = 'closed' and x.closed_at >= %(s)s and x.closed_at < %(e)s),
  (select percentile_cont(0.9) within group (order by x.closed_at - x.{opened}) from {table} x
    where x.status = 'closed' and x.closed_at >= %(s)s and x.closed_at < %(e)s),
  (select count(*) from {table} x where x.{opened} < %(e)s and coalesce(
     (select v.kind from {events} v where v.{record} = x.id and v.kind in ('closed', 'reopened')
        and v.{at} < %(e)s order by v.{at} desc limit 1), 'reopened') <> 'closed')
"""
AUDITED = """
select count(*), count(distinct a.box_id),
  coalesce(sum((select sum(value::int) from jsonb_each_text(f.counts))), 0),
  coalesce(sum((select sum(value::int) from jsonb_each_text(f.counts) where key <> 'match')), 0)
from quality_auditfinalization f join quality_inventoryaudit a on a.id = f.audit_id
where f.outcome = 'completed' and f.recorded_at >= %(s)s and f.recorded_at < %(e)s
"""
PICKS = """
select count(distinct allocation_id) from distribution_allocationevent
where kind = 'not_found' and occurred_at >= %(s)s and occurred_at < %(e)s
"""


def direct(sql, span):
    with connection.cursor() as cursor:
        cursor.execute(sql, {"s": span.start, "e": span.end})
        return cursor.fetchone()


def test_every_row_and_total_matches_a_direct_count(
    people, excursion_history, deviation_history, audit_history
):
    """Each month and both totals of the three sections against plain SQL over the stored
    records: counts, PostgreSQL's own interpolated percentiles over the pooled cases, the state
    at the end of the span read from the latest close or reopen entry, and the saved counts."""
    user = people["manager"]
    tables = (
        ("excursions", "Opened", "equipment_excursion", "opened_at", "equipment_excursionevent")
        + ("excursion_id", "occurred_at"),
        ("deviations", "Created", "quality_deviation", "created_at", "quality_deviationevent")
        + ("deviation_id", "recorded_at"),
    )
    spans = period(NOW).spans
    for key, heading, table, opened, events, record, moment in tables:
        found = section(user, key)
        sql = LIFECYCLE.format(table=table, opened=opened, events=events, record=record, at=moment)
        for span in spans:
            began, closed, median, p90, still_open = direct(sql, span)
            assert values(found, span.key) == {
                heading: began,
                "Closed": closed,
                "Median": elapsed(median).replace(NBSP, " "),
                "90th percentile": elapsed(p90).replace(NBSP, " "),
                "Open at month end": still_open,
            }, (key, span.key)
    found = section(user, "inventory-accuracy")
    for span in spans:
        audits, boxes, positions, differing = direct(AUDITED, span)
        share = Decimal(100 * differing) / positions if positions else None
        assert values(found, span.key) == {
            "Audits": audits,
            "Boxes": boxes,
            "Positions": positions,
            "No match": "" if share is None else f"{share.quantize(Decimal('0.1'))}%",
            "Not found in picking": direct(PICKS, span)[0],
        }, span.key
    # The histories put something in the current month, both totals and the months between.
    assert values(found, "prior")["Audits"] == 1 and values(found, "recent")["Audits"] == 3


CUTOFFS = (
    ("excursions", "Opened", "opened", "Opened up to"),
    ("excursions", "Closed", "closed", "Closed up to"),
    ("deviations", "Created", "created", "Created up to"),
    ("deviations", "Closed", "closed", "Closed up to"),
    ("inventory-accuracy", "Audits", "completed", "Completed up to"),
)


def cutoff_records(people, tank, world, moment):
    """One excursion, deviation and audit opened or created and closed or completed at `moment`."""
    close_at(people, excursion(people, tank, moment), moment)
    deviation(people, moment, closed=moment)
    audit(people, world.box, moment)


def test_the_current_month_stops_when_the_figures_are_calculated(
    client, people, tank, world, monkeypatch
):
    """Nothing recorded after the time shown as Figures calculated counts, later today or later
    in the month, and the current month's links (register and CSV) stop at the same moment."""
    # At the calculation moment itself, one microsecond after it, later that day, a week later.
    for moment in (
        local(2026, 12, 2, 9),
        NOW,
        NOW + MICROSECOND,
        NOW + timedelta(hours=3),
        local(2026, 12, 20, 9),
    ):
        cutoff_records(people, tank, world, moment)

    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW.astimezone(UTC))
    client.force_login(people["manager"])
    response = client.get(URL)
    assert response.status_code == 200
    html = response.content.decode()
    assert 'datetime="2026-12-13T12:00:00-05:00"' in html
    sections = {s["key"]: s for s in response.context["sections"]}
    until = "2026-12-13T12%3A00%3A00-05%3A00"
    for key, heading, field, label in CUTOFFS:
        found = sections[key]
        assert found["rows"][0]["span"].current
        cell = figures(found, "2026-12")[heading]
        assert cell["value"] == 2, (key, heading)  # 2026-12-02 and the calculation moment
        assert cell["url"].endswith(
            f"{field}_from=2026-12-01&{field}_to=2026-12-13&{field}_until={until}"
        ), cell["url"]
        assert cell["url"].replace("&", "&amp;") in html
        listed = client.get(cell["url"])
        assert listed.context["page_obj"].paginator.count == 2, (key, heading)
        page = listed.content.decode()
        # The cutoff shows as a removable filter, the toolbar keeps it and the CSV applies it.
        assert f"{label}:</span> 2026-12-13 12:00:00 EST" in page, (key, heading)
        assert f'<input type="hidden" name="{field}_until"' in toolbar(page), (key, heading)
        assert f"{field}_until={until}" in listed.context["export_url"], (key, heading)
        download = client.get(listed.context["export_url"])
        assert download.status_code == 200, (key, heading)
        content = (
            b"".join(download.streaming_content) if download.streaming else download.content
        ).decode()
        assert len(content.strip().splitlines()) == 1 + 2, (key, heading)
        # Complete months and totals link by date alone.
        assert "_until=" not in figures(found, "2026-11")[heading]["url"]
        assert "_until=" not in figures(found, "recent")[heading]["url"]
    # Open at month end is the state at the calculation moment: what was opened or created by
    # then and not closed by then (the records closed at their own opening never were open).
    assert values(sections["excursions"], "2026-12")["Open at month end"] == 0
    assert values(sections["inventory-accuracy"], "2026-12")["Positions"] == 20


def test_open_at_the_calculation_moment_ignores_later_closes(people, tank):
    """Closed three hours after the figures: open when they were calculated, and not among the
    closed; opened after them: not on the page."""
    open_then = excursion(people, tank, local(2026, 12, 2, 9))
    close_at(people, open_then, NOW + timedelta(hours=3))
    excursion(people, tank, NOW + timedelta(hours=1))
    report = deviation(people, local(2026, 12, 2, 9), closed=NOW + timedelta(hours=3))
    assert report.status == "closed"
    for key, opened in (("excursions", "Opened"), ("deviations", "Created")):
        current = values(section(people["manager"], key), "2026-12")
        assert (current[opened], current["Closed"], current["Open at month end"]) == (1, 0, 1)


@pytest.mark.parametrize(
    ("moment", "counted"),
    [
        # 01:59:59.999999 EDT, before clocks go back: 01:00 and 01:30 EDT (05:00 and 05:30
        # UTC) have occurred; the hour's second pass has not begun.
        (local(2026, 11, 1, 1, 59, 59, 999999), 2),
        # 01:30 EST, the repeated hour's second pass (06:30 UTC): 01:00 EDT, 01:30 EDT and
        # 01:15 EST (05:00, 05:30, 06:15 UTC) have occurred; 01:45 EST (06:45 UTC) has not.
        (local(2026, 11, 1, 1, 30).replace(fold=1), 3),
    ],
    ids=["first-pass-0159-edt", "second-pass-0130-est"],
)
def test_the_current_month_cutoff_holds_through_the_repeated_hour(
    client, people, tank, world, moment, counted
):
    """On 2026-11-01 New York repeats 01:00-02:00. Each pass through the hour counts what has
    occurred, and every link stops at the same instant, written in local time with its offset."""
    for minutes in (0, 30, 75, 105):  # 05:00, 05:30, 06:15 and 06:45 UTC
        cutoff_records(
            people, tank, world, datetime(2026, 11, 1, 5, tzinfo=UTC) + timedelta(minutes=minutes)
        )
    current = period(moment).months[0]
    assert current.end == moment.astimezone(UTC) + MICROSECOND
    client.force_login(people["manager"])
    for key, heading, field, _ in CUTOFFS:
        cell = figures(section(people["manager"], key, now=moment), "2026-11")[heading]
        assert cell["value"] == counted, (key, heading)
        assert cell["url"].endswith(f"{field}_until={quote(moment.isoformat())}"), cell["url"]
        assert client.get(cell["url"]).context["page_obj"].paginator.count == counted, (
            key,
            heading,
        )


def test_a_clock_change_month_keeps_its_local_boundaries(client, people, tank, world):
    """November 2026 is an hour longer than 30 days. Records in its first and last local
    minutes are November's, in the figures and in the registers."""
    for moment in (
        local(2026, 10, 31, 23, 59),
        local(2026, 11, 1, 0, 0),
        local(2026, 11, 1, 1, 30),  # first pass, EDT
        local(2026, 11, 1, 1, 30).replace(fold=1),  # second pass, EST
        local(2026, 11, 30, 23, 59),
        local(2026, 12, 1, 0, 0),
    ):
        cutoff_records(people, tank, world, moment)
    for key, heading, _, _ in CUTOFFS:
        found = section(people["manager"], key)
        assert figures(found, "2026-10")[heading]["value"] == 1, (key, heading)
        assert figures(found, "2026-11")[heading]["value"] == 4, (key, heading)
        assert figures(found, "2026-12")[heading]["value"] == 1, (key, heading)
    assert assert_registers_agree(client, people["manager"]) == 15 * 5
    # March 2026 is an hour shorter: its boundaries are local midnights too.
    spring = period(NOW).months[9]
    assert spring.key == "2026-03" and spring.end - spring.start == timedelta(days=31, hours=-1)


# --- cost -----------------------------------------------------------------------------------


def test_query_count_does_not_grow_with_records_or_months(client, people, tank, world, allocations):
    client.force_login(people["manager"])

    def measure():
        with CaptureQueriesContext(connection) as captured:
            response = client.get(URL)
        assert response.status_code == 200
        assert not any(s["error"] for s in response.context["sections"])
        return len(captured)

    close_at(people, excursion(people, tank, local(2026, 11, 2, 9)), local(2026, 11, 3, 9))
    deviation(people, local(2026, 11, 2, 9), closed=local(2026, 11, 3, 9))
    audit(people, world.box, local(2026, 11, 2, 9))
    measure()  # warm the session
    before = measure()

    start = datetime.now(ZONE) - timedelta(days=700)
    for day in range(0, 700, 14):
        moment = start + timedelta(days=day)
        closed = moment + timedelta(hours=day % 50 + 1)
        record = excursion(people, tank, moment)
        close_at(people, record, closed)
        if day % 3 == 0:
            reopen_at(people, record, closed + timedelta(days=1))
        report = deviation(people, moment, closed=closed)
        if day % 3 == 0:
            reopen_deviation(people, report, closed + timedelta(days=1))
        audit(people, world.box if day % 2 else world.box2, closed)
        not_found(people, allocations[day % 2], closed)
    assert Excursion.objects.count() > 50
    assert measure() == before
    # The sections' own reads: one for each request section and for receipt exceptions, and
    # two for each of specimen flow, excursions, deviations and inventory accuracy, whatever
    # the history. (The rest are the account's roles and the savepoint around each section.)
    with CaptureQueriesContext(connection) as captured:
        indicators_context(people["manager"])
    reads = [
        query["sql"]
        for query in captured
        if query["sql"].startswith("SELECT") and "auth_group" not in query["sql"]
    ]
    assert len(reads) == 11, [sql[:70] for sql in reads]


# --- registers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "field", "label"),
    [
        ("/equipment/excursions/", "opened", "Opened up to"),
        ("/equipment/excursions/", "closed", "Closed up to"),
        ("/quality/deviations/", "created", "Created up to"),
        ("/quality/deviations/", "closed", "Closed up to"),
        ("/quality/audits/", "completed", "Completed up to"),
    ],
)
@pytest.mark.parametrize("cutoff", ["not-a-time", "2026-12-13T12:00:00"])
def test_an_invalid_carried_cutoff_shows_its_error_and_can_be_removed_alone(
    client, people, tank, world, path, field, label, cutoff
):
    """The cutoff has no control, so its error is shown in words with a link that drops only
    it; the register stays empty until then, and its CSV is refused."""
    cutoff_records(people, tank, world, local(2026, 12, 2, 9))
    client.force_login(people["manager"])
    query = f"{field}_from=2026-12-01&{field}_to=2026-12-13&{field}_until={cutoff}"
    response = client.get(f"{path}?{query}")
    assert response.status_code == 200
    assert response.context["page_obj"].paginator.count == 0
    assert not response.context["export_url"]
    page = response.content.decode()
    assert f"{label}: Use a date and time with a UTC offset" in page
    assert "Remove the invalid limit above, or clear the filters." in page
    remove = f"?{field}_from=2026-12-01&amp;{field}_to=2026-12-13"
    assert f'<a href="{remove}">Remove {label.lower()}</a>' in page
    # Following it keeps the dates and lists the record.
    kept = client.get(f"{path}{remove.replace('&amp;', '&')}")
    assert kept.context["page_obj"].paginator.count == 1
    assert f"{label}:" not in kept.content.decode()


def test_a_cutoff_survives_apply_and_its_chip_removes_only_it(client, people, tank):
    """The toolbar's Apply resubmits the cutoff with the sort; the chip's link drops it and
    keeps the dates."""
    close_at(people, excursion(people, tank, local(2026, 12, 2, 9)), local(2026, 12, 3, 9))
    client.force_login(people["manager"])
    until = quote("2026-12-13T12:00:00-05:00")
    query = f"closed_from=2026-12-01&closed_to=2026-12-13&closed_until={until}&sort=number"
    page = client.get(f"/equipment/excursions/?{query}").content.decode()
    form = toolbar(page)
    assert '<input type="hidden" name="sort" value="number">' in form
    assert '<input type="hidden" name="closed_until" value="2026-12-13T12:00:00-05:00"' in form
    assert 'href="?closed_from=2026-12-01&amp;closed_to=2026-12-13&amp;sort=number"' in page
    # Without a cutoff the toolbar carries its usual sort and nothing else hidden.
    plain = toolbar(
        client.get("/equipment/excursions/?closed_from=2026-12-01&sort=number").content.decode()
    )
    assert 'name="closed_until"' not in plain and 'name="sort" value="number"' in plain
