"""Repository indicators 1 and 2 (distribution.indicators; docs/product.md, 6.4).

Records are written directly with explicit times so each case sits exactly where the test needs
it; the history tables accept inserts. The repository time zone is America/New_York, whose clocks
change on 2026-03-08 and 2026-11-01. All data is synthetic.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.indicators import indicators_context, period
from distribution.models import (
    Institution,
    Investigator,
    RequestDecision,
    RequestSubmission,
    Shipment,
    SpecimenRequest,
)
from specimens.tests.conftest import make_user

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=ZoneInfo("America/New_York"))
MICROSECOND = timedelta(microseconds=1)


@pytest.fixture(autouse=True)
def repository_time_zone(settings):
    settings.TIME_ZONE = "America/New_York"


def local(*args):
    return datetime(*args, tzinfo=ZoneInfo("America/New_York"))


class World:
    def __init__(self):
        self.manager = make_user("ind-manager", "manager")
        self.packer = make_user("ind-technician", "technician")
        self.institution = Institution.objects.create(
            code="EXU", name="Example University", created_by=self.manager
        )
        self.investigator = Investigator.objects.create(
            code="INV-001",
            name="Example Investigator",
            institution=self.institution,
            email="investigator@example.invalid",
            created_by=self.manager,
        )

    def request(self, status="approved"):
        return SpecimenRequest.objects.create(
            title="Synthetic request",
            investigator=self.investigator,
            institution=self.institution,
            purpose="Synthetic indicator test",
            received_via="email",
            status=status,
            created_by=self.packer,
        )

    def submit(self, request, at):
        request.latest_submission += 1
        request.save(update_fields=["latest_submission"])
        return RequestSubmission.objects.create(
            request=request,
            number=request.latest_submission,
            data={},
            submitted_by=self.packer,
            submitted_at=at,
        )

    def decide(self, submission, decision, at):
        return RequestDecision.objects.create(
            submission=submission,
            decision=decision,
            actor=self.manager,
            recorded_at=at,
            reason="Synthetic decision",
        )

    def decided(self, submitted_at, decided_at, decision="approve", request=None):
        request = request or self.request()
        self.decide(self.submit(request, submitted_at), decision, decided_at)
        return request

    def ship(self, request, dispatched_at, state="dispatched"):
        return Shipment.objects.create(
            request=request,
            state=state,
            ship_to_name="Example Receiving Desk",
            ship_to_institution="Example University",
            ship_to_address="1 Example Way, Example City",
            temperature_class="ambient",
            refrigerant="none",
            classification="exempt_specimen",
            package_count=1,
            emergency_contact="Repository duty phone +1 555 0199",
            training_confirmed=True,
            packed_by=self.packer,
            packed_at=dispatched_at - timedelta(hours=1),
            checked_by=self.manager,
            dispatched_by=self.packer,
            dispatched_at=dispatched_at,
            created_by=self.packer,
        )


@pytest.fixture
def world(db):
    return World()


def section(user, key, now=NOW):
    context = indicators_context(user, now=now)
    found = {s["key"]: s for s in context["sections"]}[key]
    assert not found["error"]
    return found


def plain(text):
    """A displayed duration with its no-break spaces as ordinary spaces."""
    return text.replace("\N{NO-BREAK SPACE}", " ")


def month(found, key):
    return next(row for row in found["rows"] if row["span"].key == key)


def test_request_decided_returned_and_decided_again(world):
    # Returned after 24 h, resubmitted and approved 6 h later: two cases, one request.
    twice = world.request()
    world.decide(world.submit(twice, local(2026, 11, 2, 9)), "return", local(2026, 11, 3, 9))
    world.decide(world.submit(twice, local(2026, 11, 10, 9)), "approve", local(2026, 11, 10, 15))
    # Submitted before the clocks went back on 2026-11-01: 49 hours of calendar time.
    world.decided(local(2026, 10, 30, 9), local(2026, 11, 1, 9), "reject")
    # Cancelled before a decision: no case and not in the register count.
    cancelled = world.request(status="cancelled")
    world.submit(cancelled, local(2026, 11, 5, 9))

    november = month(section(world.manager, "decision-time"), "2026-11")
    assert november["cases"] == 3
    assert november["records"] == 2
    assert plain(november["median"]) == "1 d 0 h" and november["median_iso"] == "P1DT0H0M"
    # 90th percentile of 6 h, 24 h, 49 h: 24 h + 0.8 × 25 h = 44 h.
    assert plain(november["p90"]) == "1 d 20 h"
    assert november["url"] == (
        "/distribution/requests/?decided_from=2026-11-01&decided_to=2026-11-30"
    )


def test_months_follow_the_repository_time_zone_across_clock_changes(world):
    # One minute either side of local midnight, in both months with a clock change.
    for decided in (
        local(2026, 2, 28, 23, 59),
        local(2026, 3, 1, 0, 0),
        local(2026, 3, 31, 23, 59),
        local(2026, 10, 31, 23, 59),
        local(2026, 11, 1, 0, 0),
        local(2026, 11, 30, 23, 59),
        local(2026, 12, 1, 0, 0),
    ):
        world.decided(decided - timedelta(minutes=30), decided)

    found = section(world.manager, "decision-time")
    counts = {row["span"].key: row["cases"] for row in found["rows"]}
    assert counts["2026-02"] == 1
    assert counts["2026-03"] == 2
    assert counts["2026-10"] == 1
    assert counts["2026-11"] == 2
    assert counts["2026-12"] == 1  # the current month to date
    assert month(found, "2026-12")["span"].current

    # Midnight on the first in local time, whichever UTC offset applies that day.
    data_period = period(NOW)

    def hours(span):  # elapsed, not wall-clock, time
        return (span.end.astimezone(UTC) - span.start.astimezone(UTC)) / timedelta(hours=1)

    march = next(m for m in data_period.months if m.key == "2026-03")
    assert hours(march) == 31 * 24 - 1
    november = next(m for m in data_period.months if m.key == "2026-11")
    assert hours(november) == 30 * 24 + 1
    assert (november.first_day.isoformat(), november.last_day.isoformat()) == (
        "2026-11-01",
        "2026-11-30",
    )


def test_dispatch_is_timed_from_the_latest_approval_recorded_before_it(world):
    request = world.request()
    world.decided(local(2026, 10, 1, 9), local(2026, 10, 1, 12), request=request)
    # Reopened and approved again on 2026-10-20.
    world.decided(local(2026, 10, 19, 9), local(2026, 10, 20, 12), request=request)
    world.ship(request, local(2026, 10, 15, 12))  # between the approvals: 14 days
    world.ship(request, local(2026, 10, 25, 12))  # after the second approval: 5 days
    # Cancelled shipments are excluded, whatever their recorded times.
    world.ship(request, local(2026, 10, 26, 12), state="cancelled")
    # Recorded as dispatched before any approval was recorded: listed but not timed.
    late = world.request()
    world.decided(local(2026, 10, 27, 9), local(2026, 10, 28, 9), request=late)
    world.ship(late, local(2026, 10, 27, 12))
    # Received shipments still count in the month they were dispatched. Calendar time
    # includes the hour the clocks went back on 2026-11-01.
    world.ship(request, local(2026, 11, 2, 12), state="received")

    found = section(world.manager, "dispatch-time")
    october = month(found, "2026-10")
    assert (october["records"], october["cases"]) == (3, 2)
    assert plain(october["median"]) == "9 d 12 h"  # halfway between 5 d and 14 d
    assert plain(october["p90"]) == "13 d 2 h"  # 5 d + 0.9 × 9 d = 13.1 d
    assert october["url"] == (
        "/distribution/shipments/?dispatched_from=2026-10-01&dispatched_to=2026-10-31"
    )
    november = month(found, "2026-11")
    assert (november["records"], november["cases"]) == (1, 1)
    assert plain(november["median"]) == plain(november["p90"]) == "13 d 1 h"


def test_totals_compare_the_last_12_complete_months_with_the_12_before(world):
    # Inside the 12 complete months, the 12 before them, the current month and outside the page.
    durations = {
        "recent": [(local(2026, 1, 15, 9), 2), (local(2026, 6, 3, 9), 7), (local(2026, 11, 2), 3)],
        "prior": [(local(2025, 1, 10, 9), 10), (local(2025, 11, 30, 23), 1)],
        "current": [(local(2026, 12, 2, 9), 100)],
        "outside": [(local(2024, 11, 30, 23), 50)],
    }
    for cases in durations.values():
        for decided, hours in cases:
            world.decided(decided - timedelta(hours=hours), decided)

    found = section(world.manager, "decision-time")
    recent, prior = found["totals"]
    assert (recent["span"].first_day.isoformat(), recent["span"].last_day.isoformat()) == (
        "2025-12-01",
        "2026-11-30",
    )
    assert (prior["span"].first_day.isoformat(), prior["span"].last_day.isoformat()) == (
        "2024-12-01",
        "2025-11-30",
    )
    assert (recent["cases"], recent["records"]) == (3, 3)
    assert (prior["cases"], prior["records"]) == (2, 2)
    assert recent["url"].endswith("decided_from=2025-12-01&decided_to=2026-11-30")
    # The same figures straight from PostgreSQL's percentile_cont over the raw records.
    for total in (recent, prior):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*),
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY d.recorded_at - s.submitted_at),
                       percentile_cont(0.9) WITHIN GROUP (ORDER BY d.recorded_at - s.submitted_at)
                FROM distribution_requestdecision d
                JOIN distribution_requestsubmission s ON s.id = d.submission_id
                WHERE d.recorded_at >= %s AND d.recorded_at < %s
                """,
                [total["span"].start, total["span"].end],
            )
            count, median, p90 = cursor.fetchone()
        assert total["cases"] == count
        assert total["median_iso"] == iso(median) and total["p90_iso"] == iso(p90)
    # Months add up to the 12-month total; the current month is not part of it.
    assert sum(r["cases"] for r in found["rows"] if not r["span"].current) == recent["cases"]


def iso(value):
    minutes = round(value / timedelta(minutes=1))
    return f"P{minutes // 1440}DT{minutes % 1440 // 60}H{minutes % 60}M"


def test_no_records_reads_as_empty(world):
    found = section(world.manager, "decision-time")
    assert found["empty"] and all(row["records"] == 0 for row in found["rows"])
    world.decided(local(2025, 2, 1, 9), local(2025, 2, 1, 10))  # only before the 12 months
    found = section(world.manager, "decision-time")
    assert not found["empty"] and found["totals"][1]["cases"] == 1


def test_query_count_does_not_grow_with_records_or_months(world, client):
    client.force_login(world.manager)

    def measure():
        with CaptureQueriesContext(connection) as captured:
            response = client.get("/dashboards/indicators/")
        assert response.status_code == 200
        return len(captured)

    request = world.decided(local(2026, 11, 2, 9), local(2026, 11, 3, 9))
    world.ship(request, local(2026, 11, 4, 9))
    measure()  # warm the session
    before = measure()
    start = datetime.now(ZoneInfo("America/New_York")) - timedelta(days=700)
    for day in range(0, 700, 9):
        moment = start + timedelta(days=day)
        request = world.decided(moment, moment + timedelta(hours=day % 50 + 1))
        world.ship(request, moment + timedelta(days=2))
    assert measure() == before


def test_linked_counts_equal_the_rows_the_registers_show(world, client):
    """Each linked number is the number of rows its register shows for that link."""
    # Returned and approved again in November: one request row, two cases. The approval at
    # 20:00 local on 2026-11-30 is already 2026-12-01 in UTC.
    twice = world.request()
    world.decide(world.submit(twice, local(2026, 11, 2, 9)), "return", local(2026, 11, 3, 9))
    world.decide(world.submit(twice, local(2026, 11, 10, 9)), "approve", local(2026, 11, 30, 20))
    world.ship(twice, local(2026, 11, 30, 21))  # 2026-12-01 02:00 UTC: November locally
    # 22:00 local on 2026-10-31 is 2026-11-01 in UTC: October locally.
    october = world.decided(local(2026, 10, 31, 20), local(2026, 10, 31, 22))
    world.ship(october, local(2026, 12, 1, 0, 30))
    world.decided(local(2026, 12, 1, 9), local(2026, 12, 2, 9))  # the current month to date
    # Dispatched with no approval recorded before it: a register row, not a timed case.
    world.ship(world.decided(local(2026, 11, 16, 9), local(2026, 11, 16, 12)), local(2026, 11, 15))
    # Cancelled before a decision: neither a case nor a register row.
    world.submit(world.request(status="cancelled"), local(2026, 11, 5, 9))
    # A cancelled shipment that carries a dispatch time (the database accepts it; the cancel
    # service refuses it): neither a dispatch nor a row of the dispatch-date register.
    world.ship(twice, local(2026, 11, 20, 12), state="cancelled")

    client.force_login(world.manager)
    seen = {}
    for key in ("decision-time", "dispatch-time"):
        found = section(world.manager, key)
        for row in found["rows"] + found["totals"]:
            response = client.get(row["url"])
            assert response.status_code == 200
            page_obj = response.context["page_obj"]
            assert page_obj.paginator.count == row["records"], (key, row["span"].key)
            assert len(page_obj.object_list) == row["records"], (key, row["span"].key)
            seen[key, row["span"].key] = (row["records"], row["cases"])
    assert seen["decision-time", "2026-11"] == (2, 3)
    assert seen["decision-time", "2026-10"] == (1, 1)
    assert seen["decision-time", "2026-12"] == (1, 1)
    assert seen["decision-time", "recent"] == (3, 4)
    assert seen["dispatch-time", "2026-11"] == (2, 1)
    assert seen["dispatch-time", "2026-12"] == (1, 1)
    assert seen["dispatch-time", "recent"] == (2, 1)


def test_an_approval_recorded_with_the_dispatch_does_not_replace_an_earlier_one(world):
    """ "Recorded before the dispatch" is strict: an approval at the dispatch's own moment is not
    before it, so the earlier approval starts the interval."""
    request = world.request()
    world.decided(local(2026, 11, 2, 9), local(2026, 11, 6, 12), request=request)
    world.decided(local(2026, 11, 9, 9), local(2026, 11, 10, 12), request=request)
    world.ship(request, local(2026, 11, 10, 12))  # same instant as the second approval

    november = month(section(world.manager, "dispatch-time"), "2026-11")
    assert (november["records"], november["cases"]) == (1, 1)
    assert plain(november["median"]) == "4 d 0 h" and november["median_iso"] == "P4DT0H0M"


def test_the_current_month_stops_when_the_figures_are_calculated(world, client, monkeypatch):
    """Nothing recorded after the time shown as Figures calculated counts, later today or later
    in the month, and the current month's links (list and CSV) stop at the same moment: the
    register lists exactly the records the row counts."""
    # At the calculation moment itself, later the same day, and a week later.
    for decided in (NOW, NOW + timedelta(hours=3), local(2026, 12, 20, 9)):
        request = world.decided(local(2026, 12, 1, 9), decided)
        world.ship(request, decided)  # approved at the same moment: listed, not timed
    early = world.decided(local(2026, 12, 1, 9), local(2026, 12, 2, 9))
    world.ship(early, local(2026, 12, 13, 11))
    # One microsecond after the calculation moment: after it, so neither counted nor listed.
    world.ship(world.decided(local(2026, 12, 1, 9), local(2026, 12, 1, 10)), NOW + MICROSECOND)

    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW.astimezone(UTC))
    client.force_login(world.manager)
    response = client.get("/dashboards/indicators/")
    assert response.status_code == 200
    html = response.content.decode()
    assert 'datetime="2026-12-13T12:00:00-05:00"' in html
    sections = {s["key"]: s for s in response.context["sections"]}
    decisions = sections["decision-time"]["rows"][0]
    dispatches = sections["dispatch-time"]["rows"][0]
    assert decisions["span"].current and decisions["span"].last_day.isoformat() == "2026-12-13"
    # Decisions at 10:00 on 2026-12-01, on 2026-12-02 and at 12:00 on 2026-12-13; not 15:00
    # that day nor 2026-12-20.
    assert (decisions["records"], decisions["cases"]) == (3, 3)
    # Dispatches at 11:00 and at 12:00 (no approval before it: not timed) on 2026-12-13.
    assert (dispatches["records"], dispatches["cases"]) == (2, 1)
    until = "2026-12-13T12%3A00%3A00-05%3A00"
    assert decisions["url"].endswith(
        f"decided_from=2026-12-01&decided_to=2026-12-13&decided_until={until}"
    )
    assert dispatches["url"].endswith(
        f"dispatched_from=2026-12-01&dispatched_to=2026-12-13&dispatched_until={until}"
    )
    assert decisions["url"].replace("&", "&amp;") in html
    for row, field in ((decisions, "decided_until"), (dispatches, "dispatched_until")):
        listed = client.get(row["url"])
        assert listed.context["page_obj"].paginator.count == row["records"], field
        page = listed.content.decode()
        # The cutoff shows as a removable filter, the toolbar keeps it and the CSV applies it.
        assert "up to:</span> 2026-12-13 12:00:00 EST" in page, field
        assert f'<input type="hidden" name="{field}"' in page, field
        assert f"{field}={until}" in listed.context["export_url"], field
        csv = client.get(listed.context["export_url"])
        assert csv.status_code == 200, field
        assert len(csv.content.decode().strip().splitlines()) == 1 + row["records"], field
    # Complete months and totals link by date alone, as before.
    assert "_until=" not in sections["decision-time"]["rows"][1]["url"]
    assert all("_until=" not in r["url"] for r in sections["dispatch-time"]["totals"])


@pytest.mark.parametrize(
    ("path", "prefix", "label"),
    [
        ("/distribution/requests/", "decided", "Decision up to"),
        ("/distribution/shipments/", "dispatched", "Dispatch up to"),
    ],
)
@pytest.mark.parametrize("cutoff", ["not-a-time", "2026-12-13T12:00:00"])
def test_an_invalid_carried_cutoff_shows_its_error_and_can_be_removed_alone(
    world, client, path, prefix, label, cutoff
):
    """The cutoff has no control, so its error is shown in words with a link that drops only
    it; the list stays empty until then."""
    request = world.decided(local(2026, 12, 1, 9), local(2026, 12, 2, 9))
    world.ship(request, local(2026, 12, 3, 9))
    client.force_login(world.manager)
    query = f"{prefix}_from=2026-12-01&{prefix}_to=2026-12-13&{prefix}_until={cutoff}"
    response = client.get(f"{path}?{query}")
    assert response.status_code == 200
    assert response.context["page_obj"].paginator.count == 0
    page = response.content.decode()
    assert f"{label}: Use a date and time with a UTC offset" in page
    assert "Remove the invalid limit above, or clear the filters." in page
    remove = f"?{prefix}_from=2026-12-01&amp;{prefix}_to=2026-12-13"
    assert f'<a href="{remove}">Remove {label.lower()}</a>' in page
    # Following it keeps the dates and lists the record.
    kept = client.get(f"{path}{remove.replace('&amp;', '&')}")
    assert kept.context["page_obj"].paginator.count == 1
    assert f"{label}:" not in kept.content.decode()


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
def test_the_current_month_cutoff_holds_through_the_repeated_hour(world, client, moment, counted):
    """On 2026-11-01 New York repeats 01:00-02:00. The cutoff is the calculation instant plus one
    microsecond on the UTC timeline, so each pass through the hour counts what has occurred, and
    the link stops at the same instant, written in local time with its offset."""
    for minutes in (0, 30, 75, 105):  # 05:00, 05:30, 06:15 and 06:45 UTC
        decided = datetime(2026, 11, 1, 5, tzinfo=UTC) + timedelta(minutes=minutes)
        world.ship(world.decided(decided - timedelta(hours=2), decided), decided)
    current = period(moment).months[0]
    assert current.end == moment.astimezone(UTC) + MICROSECOND
    assert (current.first_day.isoformat(), current.last_day.isoformat()) == (
        "2026-11-01",
        "2026-11-01",
    )
    client.force_login(world.manager)
    for key, field in (("decision-time", "decided_until"), ("dispatch-time", "dispatched_until")):
        row = section(world.manager, key, now=moment)["rows"][0]
        assert row["records"] == counted, key
        assert row["url"].endswith(f"{field}={quote(moment.isoformat())}"), row["url"]
        assert client.get(row["url"]).context["page_obj"].paginator.count == counted, key
