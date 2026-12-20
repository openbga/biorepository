"""Repository indicators 3 and 7 (specimens.indicators, distribution.indicators; docs/product.md,
6.4): specimen flow and recipient-reported exceptions.

Specimens are registered and derived through the services under the seed clock
(core.demo_clock.recorded_at), so each registration carries its occurrence and recorded times.
Dispatch, disposal and return custody events and receipts are written directly with explicit
times: their history tables accept inserts, and the services would require each step's
predecessor at the real time. The repository time zone is America/New_York, whose clocks go back
on 2026-11-01 and forward on 2026-03-08. All data is synthetic.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.demo_clock import recorded_at
from core.indicators import indicators_context, period
from distribution import services as distribution_services
from distribution.models import ReceiptException, ShipmentReceipt
from distribution.tests import conftest as distribution_fixtures
from distribution.tests.conftest import (
    allocate,
    dispatch,
    new_request,
    packed_shipment,
    pick,
    stored,
)
from specimens import services as specimen_services
from specimens.models import CustodyEvent, Specimen
from specimens.queries import specimen_history
from specimens.tests.conftest import child, derive, fresh, register

people = distribution_fixtures.people
world = distribution_fixtures.world
dist = distribution_fixtures.dist

pytestmark = pytest.mark.django_db

ZONE = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=ZONE)
URL = "/dashboards/indicators/"
FLOW = ("Registered", "Dispatched", "Disposed", "Returned")
KINDS = dict(zip(FLOW, ("register", "dispatch", "dispose", "return"), strict=True))


@pytest.fixture(autouse=True)
def repository_time_zone(settings):
    settings.TIME_ZONE = ZONE.key


def local(*args):
    return datetime(*args, tzinfo=ZONE)


def section(user, key, now=NOW):
    found = {s["key"]: s for s in indicators_context(user, now=now)["sections"]}[key]
    assert not found["error"]
    return found


def table(found, key):
    return next(t for t in found["tables"] if t["key"] == key)


def row(found, span):
    return next(r for r in found["rows"] + found["totals"] if r["span"].key == span)


def flow(found, span, which="all"):
    """{heading: count} of one row of the flow table `which` ("all" or "derived")."""
    shown = table(found, which)
    cells = row(shown, span)["cells"]
    return {c["label"]: cell["value"] for c, cell in zip(shown["columns"], cells, strict=True)}


def receipts(found, span):
    cells = row(found, span)["cells"]
    labels = [c["label"] for c in found["columns"]]
    return {
        label: cell["value"] if "value" in cell else cell["text"]
        for label, cell in zip(labels, cells, strict=True)
    }


# --- builders -------------------------------------------------------------------------------


def registered(people, world, moment, **kwargs):
    """A specimen whose registration occurred and was recorded at `moment`."""
    with recorded_at(moment):
        return register(people["technician"], world, occurred_at=moment, **kwargs)


def aliquots(people, world, parent, moment, count=2, kind="aliquot"):
    with recorded_at(moment):
        return derive(
            people["technician"],
            parent,
            [child(world, "0.500000") for _ in range(count)],
            consumed=f"{count * 0.5:.6f}",
            kind=kind,
            occurred_at=moment,
        )


def event(people, specimen, kind, occurred, recorded=None):
    """A dispatch, disposal or return custody event, occurred and recorded at the given times."""
    manager = people["manager"]
    values = {
        "dispatch": {"from_custodian": manager, "to_custodian": None, "destination": "EXU"},
        "dispose": {"from_custodian": manager, "to_custodian": manager},
        "return": {"from_custodian": None, "to_custodian": manager, "destination": "EXU"},
    }[kind]
    return CustodyEvent.objects.create(
        specimen=specimen,
        kind=kind,
        actor=manager,
        occurred_at=occurred,
        recorded_at=recorded or occurred,
        reason="Synthetic flow event",
        **values,
    )


def correct(people, custody, moment, **values):
    """A custody correction recorded at `moment` through the service."""
    specimen = fresh(custody.specimen)
    with recorded_at(moment):
        return specimen_services.correct_custody(
            actor=people["manager"],
            event_id=custody.pk,
            expected_revision=specimen.revision,
            values=values,
            reason="Wrong destination transcribed",
        )


def assert_registers_agree(client, user, found, now=NOW):
    """Every linked count is the number of rows the Specimens register lists for its link."""
    client.force_login(user)
    followed = 0
    for shown in found["tables"]:
        for line in shown["rows"] + shown["totals"]:
            for cell in line["cells"]:
                assert cell["kind"] == "link"
                response = client.get(cell["url"])
                assert response.status_code == 200, cell["url"]
                listed = response.context["page_obj"].paginator.count
                assert listed == cell["value"], (shown["key"], line["span"].key, cell["url"])
                followed += 1
    return followed


# --- specimen flow --------------------------------------------------------------------------


@pytest.fixture
def flow_history(people, world):
    """Registrations either side of the local midnights that begin November (clocks back),
    December and March (clocks forward), which fall in the other month in UTC; a family of
    aliquots and a derivative; and dispatches, disposals and returns, one dispatched twice in a
    month and one dispatch corrected in the next month."""
    m = people["manager"]
    first = registered(people, world, local(2026, 10, 31, 23, 30))  # Nov 1 03:30 UTC
    second = registered(people, world, local(2026, 11, 1, 0, 30))  # Nov 1 04:30 UTC
    third = registered(people, world, local(2026, 11, 30, 23, 30))  # Dec 1 04:30 UTC
    fourth = registered(people, world, local(2026, 12, 1, 0, 30))
    fifth = registered(people, world, local(2026, 2, 28, 23, 30))  # Mar 1 04:30 UTC
    sixth = registered(people, world, local(2026, 3, 1, 0, 30))
    old = registered(people, world, local(2025, 6, 10, 9))  # in the 12 months before
    family = aliquots(people, world, second, local(2026, 11, 2, 9), count=2)
    extract = aliquots(people, world, second, local(2026, 11, 3, 9), count=1, kind="derivative")
    # Dispatched in October (local), recorded in November, then corrected in November: the
    # correction changes the destination only and is not an event of its own.
    sent = event(people, first, "dispatch", local(2026, 10, 31, 22), local(2026, 11, 2, 9))
    correct(people, sent, local(2026, 11, 5, 9), destination="EXU, corrected")
    # Dispatched, returned and dispatched again in November: one specimen in each column.
    event(people, second, "dispatch", local(2026, 11, 10, 9))
    event(people, second, "return", local(2026, 11, 20, 9))
    event(people, second, "dispatch", local(2026, 11, 25, 9))
    event(people, family[0], "dispatch", local(2026, 11, 26, 9))
    event(people, family[1], "dispose", local(2026, 11, 30, 23, 45))  # Dec 1 04:45 UTC
    event(people, third, "dispose", local(2026, 12, 1, 0, 15))
    # After the figures: occurred before them but recorded later, and occurred later.
    event(people, fourth, "dispatch", local(2026, 12, 13, 11), local(2026, 12, 13, 13))
    event(people, fifth, "return", local(2026, 12, 13, 12, 30), local(2026, 12, 13, 12, 30))
    return {
        "specimens": (first, second, third, fourth, fifth, sixth, old),
        "family": family,
        "extract": extract,
        "sent": sent,
        "manager": m,
    }


def test_specimen_flow_counts_months_in_the_repository_time_zone(people, flow_history):
    found = section(people["manager"], "specimen-flow")
    assert [c["label"] for c in table(found, "all")["columns"]] == list(FLOW)
    assert flow(found, "2026-10") == {
        "Registered": 1,
        "Dispatched": 1,
        "Disposed": 0,
        "Returned": 0,
    }
    # Second, third, two aliquots and a derivative registered; second and an aliquot
    # dispatched (second twice), second returned, an aliquot disposed at 23:45 local.
    assert flow(found, "2026-11") == {
        "Registered": 5,
        "Dispatched": 2,
        "Disposed": 1,
        "Returned": 1,
    }
    # The current month stops at the calculation moment: the late dispatch and return are out.
    assert flow(found, "2026-12") == {
        "Registered": 1,
        "Dispatched": 0,
        "Disposed": 1,
        "Returned": 0,
    }
    assert flow(found, "2026-02") == {
        "Registered": 1,
        "Dispatched": 0,
        "Disposed": 0,
        "Returned": 0,
    }
    assert flow(found, "2026-03") == {
        "Registered": 1,
        "Dispatched": 0,
        "Disposed": 0,
        "Returned": 0,
    }
    # Totals count each specimen once per column: Dec 2025 to Nov 2026, then the 12 before.
    assert flow(found, "recent") == {"Registered": 8, "Dispatched": 3, "Disposed": 1, "Returned": 1}
    assert flow(found, "prior") == {"Registered": 1, "Dispatched": 0, "Disposed": 0, "Returned": 0}


def test_a_corrected_custody_event_counts_as_its_history_shows_it(people, flow_history):
    """The correction, recorded in November, leaves the October dispatch in October, once; the
    specimen's History lists the dispatch at its own time and the correction as an amendment."""
    sent = flow_history["sent"]
    assert sent.corrected_by.occurred_at.astimezone(ZONE).month == 11
    found = section(people["manager"], "specimen-flow")
    assert flow(found, "2026-10")["Dispatched"] == 1
    assert flow(found, "2026-11")["Dispatched"] == 2  # second and an aliquot, not the correction
    history = specimen_history(actor=people["manager"], specimen_id=sent.specimen_id)
    shown = [
        (item.kind, item.at.astimezone(ZONE).date())
        for item in history
        if item.kind in ("custody_dispatch", "custody_correction")
    ]
    assert shown == [
        ("custody_dispatch", local(2026, 10, 31, 22).date()),
        ("custody_correction", local(2026, 11, 5, 9).date()),
    ]


def test_aliquots_and_derivatives_count_with_primaries_and_on_their_own(people, flow_history):
    found = section(people["manager"], "specimen-flow")
    assert flow(found, "2026-11", "derived") == {
        "Registered": 3,
        "Dispatched": 1,
        "Disposed": 1,
        "Returned": 0,
    }
    assert flow(found, "2026-10", "derived") == dict.fromkeys(FLOW, 0)
    lineages = Specimen.objects.values_list("derivation_kind", flat=True)
    assert sorted(set(lineages)) == ["aliquot", "derivative", "primary"]
    urls = [cell["url"] for cell in row(table(found, "derived"), "2026-11")["cells"]]
    assert all("lineage=derived" in url for url in urls)


def test_flow_totals_match_a_direct_count(people, flow_history):
    """Every month and both totals of both tables against an independent ORM count."""
    found = section(people["manager"], "specimen-flow")
    spans = period(NOW)
    for which, lineages in (("all", None), ("derived", ("aliquot", "derivative"))):
        for span in spans.spans:
            expected = {}
            for heading, kind in KINDS.items():
                events = CustodyEvent.objects.filter(
                    kind=kind,
                    occurred_at__gte=span.start,
                    occurred_at__lt=span.end,
                    recorded_at__lt=spans.end,
                )
                if lineages:
                    events = events.filter(specimen__derivation_kind__in=lineages)
                expected[heading] = events.values("specimen").distinct().count()
            assert flow(found, span.key, which) == expected, (which, span.key)


def test_flow_counts_equal_the_rows_the_specimens_register_shows(client, people, flow_history):
    found = section(people["manager"], "specimen-flow")
    # 13 months and 2 totals of 4 columns in 2 tables.
    assert assert_registers_agree(client, people["manager"], found) == 15 * 4 * 2


def test_the_current_month_link_stops_at_the_calculation_moment(client, people, flow_history):
    now = local(2026, 12, 13, 12, 0)
    found = section(people["manager"], "specimen-flow", now=now)
    dispatched = row(table(found, "all"), "2026-12")["cells"][1]
    assert dispatched["value"] == 0
    assert "event_until=2026-12-13T12%3A00%3A00-05%3A00" in dispatched["url"]
    client.force_login(people["manager"])
    page = client.get(dispatched["url"]).content.decode()
    assert "Events up to" in page and "2026-12-13 12:00:00 EST" in page
    # Without the cutoff the late-recorded dispatch is listed.
    response = client.get(dispatched["url"].split("&event_until")[0])
    assert response.context["page_obj"].paginator.count == 1

    invalid = client.get(
        dispatched["url"].split("&event_until=")[0] + "&event_until=2026-12-13T12:00"
    )
    assert invalid.context["page_obj"].paginator.count == 0
    assert "event_until" in invalid.context["filter_form"].errors
    assert "Remove events up to" in invalid.text


def test_completed_flow_periods_keep_the_calculation_cutoff(client, people, world):
    on_time = registered(people, world, local(2025, 1, 10, 9))
    late = registered(people, world, local(2025, 1, 10, 10))
    for occurred in (local(2025, 6, 10, 9), local(2026, 11, 10, 9)):
        event(people, on_time, "dispatch", occurred, NOW)
        event(people, late, "dispatch", occurred, NOW + timedelta(microseconds=1))

    found = table(section(people["manager"], "specimen-flow"), "all")
    client.force_login(people["manager"])
    for key in ("2026-11", "recent", "prior"):
        dispatched = row(found, key)["cells"][1]
        assert dispatched["value"] == 1
        response = client.get(dispatched["url"])
        assert response.status_code == 200
        listed = response.context["page_obj"]
        assert listed.paginator.count == dispatched["value"], key
        assert [specimen.pk for specimen in listed.object_list] == [on_time.pk]


def test_no_flow_reads_as_empty(client, people):
    client.force_login(people["manager"])
    response = client.get(URL)
    sections = {s["key"]: s for s in response.context["sections"]}
    assert sections["specimen-flow"]["empty"] and sections["receipt-exceptions"]["empty"]
    html = response.content.decode()
    assert "No specimens were registered, dispatched, disposed or returned in these months." in html
    assert "No receipts were recorded for shipments received in these months." in html


def test_only_aliquots_absent_reads_as_one_quiet_line(client, people, world):
    registered(people, world, local(2026, 11, 4, 9))
    client.force_login(people["manager"])
    html = client.get(URL).content.decode()
    assert 'id="specimen-flow-all"' in html and 'id="specimen-flow-derived"' in html
    assert "No aliquots or derivatives were registered, dispatched, disposed or returned" in html
    assert 'aria-labelledby="specimen-flow-all"' in html
    assert 'aria-labelledby="specimen-flow-derived"' not in html


# --- recipient-reported exceptions ------------------------------------------------------------


def shipped(people, dist, world, specimens):
    """A dispatched shipment of `specimens` (stored ones)."""
    request = new_request(people["technician"], dist, world, count=len(specimens))
    request.refresh_from_db()
    distribution_services.submit_request(
        actor=people["technician"], request_id=request.pk, expected_revision=request.revision
    )
    request.refresh_from_db()
    distribution_services.decide_request(
        actor=people["decider_manager"],
        request_id=request.pk,
        expected_revision=request.revision,
        submission_number=request.latest_submission,
        decision="approve",
        conditions="",
        committee_reference="Access committee minute 1 (synthetic)",
        conflicts_note="None declared",
        reason="Within the consented scope",
    )
    request.refresh_from_db()
    distribution_services.link_agreement(
        actor=people["manager"],
        request_id=request.pk,
        expected_revision=request.revision,
        agreement_id=dist.agreement.pk,
        reason="Umbrella MTA",
    )
    allocations = allocate(people, request, specimens)
    pick(people, request, allocations)
    shipment = packed_shipment(people, request, allocations)
    dispatch(people, shipment)
    shipment.refresh_from_db()
    return shipment


def receipt(people, shipment, received, recorded, outcomes=(), corrects=None):
    """A receipt (or a correction of one) with an exception per entry of `outcomes`, on the
    shipment's items in line order."""
    version = ShipmentReceipt.objects.create(
        shipment=shipment,
        received_at=received,
        received_by_name="Example Receiver",
        condition="discrepancy" if outcomes else "as_expected",
        discrepancies="Synthetic exceptions" if outcomes else "",
        refrigerant_on_arrival="adequate",
        received_via="email",
        corrects=corrects,
        actor=people["technician"],
        recorded_at=recorded,
        reason="Recipient's email (synthetic)",
    )
    items = list(shipment.items.order_by("line"))
    ReceiptException.objects.bulk_create(
        ReceiptException(receipt=version, item=item, outcome=outcome)
        for item, outcome in zip(items, outcomes, strict=False)
    )
    return version


@pytest.fixture
def receipt_history(people, dist, world):
    """Three shipments: one received at 23:30 on the last local day of October (November in
    UTC) and corrected to 00:30 on 1 November with two exceptions; one received at 23:30 on
    30 November (December in UTC), corrected after the figures; one received in December."""
    first = shipped(people, dist, world, dist.specimens)  # 3 items
    second = shipped(people, dist, world, stored(people["technician"], world, 2, start=4))
    third = shipped(people, dist, world, stored(people["technician"], world, 1, start=6))
    original = receipt(
        people, first, local(2026, 10, 31, 23, 30), local(2026, 11, 1, 9), ("damaged",)
    )
    receipt(
        people,
        first,
        local(2026, 11, 1, 0, 30),
        local(2026, 11, 2, 9),
        ("damaged", "thawed"),
        corrects=original,
    )
    late = receipt(people, second, local(2026, 11, 30, 23, 30), local(2026, 12, 1, 9))
    receipt(
        people,
        second,
        local(2026, 11, 30, 23, 30),
        local(2026, 12, 13, 13),  # after the figures
        ("missing", "mismatch"),
        corrects=late,
    )
    receipt(people, third, local(2026, 12, 1, 0, 30), local(2026, 12, 1, 9), ("other",))
    return first, second, third


def test_receipt_exceptions_share_follows_the_latest_receipt(people, receipt_history):
    found = section(people["manager"], "receipt-exceptions")
    assert [c["label"] for c in found["columns"]] == [
        "Receipts",
        "Items",
        "With exception",
        "Share",
    ]
    # The first receipt moved from October to November when corrected, with two exceptions.
    assert receipts(found, "2026-10") == {
        "Receipts": 0,
        "Items": 0,
        "With exception": 0,
        "Share": "",
    }
    # The second, received at 23:30 on 30 November local time; its later correction is unseen.
    assert receipts(found, "2026-11") == {
        "Receipts": 2,
        "Items": 5,
        "With exception": 2,
        "Share": "40.0%",
    }
    assert receipts(found, "2026-12") == {
        "Receipts": 1,
        "Items": 1,
        "With exception": 1,
        "Share": "100.0%",
    }
    assert receipts(found, "recent") == receipts(found, "2026-11")
    assert receipts(found, "prior") == {"Receipts": 0, "Items": 0, "With exception": 0, "Share": ""}
    # Once the correction is recorded, the second receipt reads as corrected.
    later = section(people["manager"], "receipt-exceptions", now=local(2026, 12, 13, 14))
    assert receipts(later, "2026-11")["With exception"] == 4
    assert receipts(later, "2026-11")["Share"] == "80.0%"
    # No figure is a link: no register lists receipt items.
    assert all(
        cell["kind"] != "link" for line in found["rows"] + found["totals"] for cell in line["cells"]
    )


def test_receipt_totals_match_a_direct_count(people, receipt_history):
    found = section(people["manager"], "receipt-exceptions")
    spans = period(NOW)
    for span in spans.spans:
        latest = {}
        for version in ShipmentReceipt.objects.filter(recorded_at__lt=spans.end).order_by(
            "recorded_at"
        ):
            latest[version.shipment_id] = version
        counted = [v for v in latest.values() if span.start <= v.received_at < span.end]
        items = sum(v.shipment.items.count() for v in counted)
        excepted = sum(v.exceptions.count() for v in counted)
        shown = receipts(found, span.key)
        assert (shown["Receipts"], shown["Items"], shown["With exception"]) == (
            len(counted),
            items,
            excepted,
        ), span.key


# --- cost -----------------------------------------------------------------------------------


def test_query_count_does_not_grow_with_flow_or_receipts(client, people, dist, world):
    client.force_login(people["manager"])

    def measure():
        with CaptureQueriesContext(connection) as captured:
            response = client.get(URL)
        assert response.status_code == 200
        assert not any(s["error"] for s in response.context["sections"])
        return len(captured)

    measure()  # warm the session
    before = measure()
    shipment = shipped(people, dist, world, dist.specimens)
    receipt(people, shipment, local(2026, 11, 2, 9), local(2026, 11, 2, 10), ("thawed",))
    start = datetime.now(ZONE) - timedelta(days=700)
    for day in range(0, 700, 20):
        moment = start + timedelta(days=day)
        specimen = registered(people, world, moment)
        event(people, specimen, "dispatch", moment + timedelta(hours=1))
        event(people, specimen, "return", moment + timedelta(days=2))
    assert CustodyEvent.objects.count() > 100
    assert measure() == before
