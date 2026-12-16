"""Date drill-downs use repository calendar days on the registers and their CSV exports."""

import csv
import io
import re
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core import changelog
from distribution import request_lists, services
from distribution.models import (
    Institution,
    Investigator,
    RequestDecision,
    RequestSubmission,
    Shipment,
    SpecimenRequest,
)
from distribution.tests.conftest import allocate, approved_request, new_request

pytestmark = pytest.mark.django_db
ZONE = ZoneInfo("America/New_York")
FIRST = datetime(2026, 10, 31, tzinfo=ZONE)
LAST = datetime(2026, 11, 1, tzinfo=ZONE)  # The clocks go back on the last day.
AFTER = datetime(2026, 11, 2, tzinfo=ZONE)
BEFORE = FIRST - timedelta(microseconds=1)
END_OF_LAST = AFTER - timedelta(microseconds=1)


@pytest.fixture(autouse=True)
def repository_timezone(settings):
    settings.TIME_ZONE = ZONE.key


@pytest.fixture
def make_request(people, dist):
    def create(
        *decisions,
        status=SpecimenRequest.Status.APPROVED,
        title="Synthetic date test",
        investigator=None,
    ):
        investigator = investigator or dist.investigator
        request = SpecimenRequest.objects.create(
            title=title,
            investigator=investigator,
            institution=investigator.institution,
            received_via=SpecimenRequest.ReceivedVia.EMAIL,
            created_by=people["technician"],
            status=status,
            latest_submission=len(decisions),
        )
        for number, (outcome, moment) in enumerate(decisions, start=1):
            submission = RequestSubmission.objects.create(
                request=request,
                number=number,
                data={},
                submitted_by=people["technician"],
                submitted_at=moment - timedelta(days=1),
            )
            RequestDecision.objects.create(
                submission=submission,
                decision=outcome,
                actor=people["decider_manager"],
                reason="Synthetic decision",
                recorded_at=moment,
            )
        return request

    return create


@pytest.fixture
def make_shipment(people, make_request):
    request = make_request(("approve", BEFORE))

    def create(moment=None, *, state=Shipment.State.DISPATCHED, tracking="DEMO-TRACK"):
        shipment = Shipment(
            request=request,
            state=state,
            ship_to_name="Demo recipient",
            ship_to_institution="Demo institution",
            created_by=people["technician"],
            tracking=tracking,
        )
        if moment is not None:
            shipment.packed_by = people["technician"]
            shipment.packed_at = moment - timedelta(hours=1)
            shipment.dispatched_by = people["manager"]
            shipment.dispatched_at = moment
            shipment.emergency_contact = "shipping@example.invalid"
            shipment.package_count = 1
            shipment.training_confirmed = True
            shipment.temperature_class = Shipment.Temperature.AMBIENT
            shipment.refrigerant = Shipment.Refrigerant.NONE
            shipment.classification = Shipment.Classification.NOT_RESTRICTED
        shipment.save()
        return shipment

    return create


def row_numbers(response):
    assert response.status_code == 200
    return [record.number for record in response.context["page_obj"]]


def date_range(event):
    return {f"{event}_from": FIRST.date().isoformat(), f"{event}_to": LAST.date().isoformat()}


def test_decision_dates_include_any_matching_decision_once(client, people, make_request):
    earlier = make_request(("approve", BEFORE))
    first = make_request(("approve", FIRST))
    multiple = make_request(("return", FIRST), ("return", LAST), ("approve", AFTER))
    returned = make_request(("return", END_OF_LAST), status=SpecimenRequest.Status.RETURNED)
    straddles = make_request(("return", BEFORE), ("approve", AFTER))
    make_request(status=SpecimenRequest.Status.DRAFT)
    client.force_login(people["viewer"])
    url = reverse("distribution:request-list")
    params = date_range("decided")

    assert row_numbers(client.get(url, params)) == [returned.number, multiple.number, first.number]
    assert row_numbers(client.get(url, {**params, "status": "returned"})) == [returned.number]
    assert row_numbers(client.get(url, {"decided_to": params["decided_to"]})) == [
        straddles.number,
        returned.number,
        multiple.number,
        first.number,
        earlier.number,
    ]
    assert row_numbers(client.get(url, {"decided_from": params["decided_from"]})) == [
        straddles.number,
        returned.number,
        multiple.number,
        first.number,
    ]


def test_dispatch_dates_include_both_local_days_and_combine_with_state(
    client, people, make_shipment
):
    earlier = make_shipment(BEFORE)
    first = make_shipment(FIRST)
    last = make_shipment(LAST)
    received = make_shipment(END_OF_LAST, state=Shipment.State.RECEIVED)
    later = make_shipment(AFTER)
    cancelled = make_shipment(state=Shipment.State.CANCELLED)
    client.force_login(people["viewer"])
    url = reverse("distribution:shipment-list")
    params = date_range("dispatched")

    assert row_numbers(client.get(url, params)) == [received.number, last.number, first.number]
    assert row_numbers(client.get(url, {**params, "state": "received"})) == [received.number]
    assert row_numbers(client.get(url, {**params, "state": "cancelled"})) == []
    assert row_numbers(client.get(url, {"state": "cancelled"})) == [cancelled.number]
    assert row_numbers(client.get(url, {"dispatched_to": params["dispatched_to"]})) == [
        received.number,
        last.number,
        first.number,
        earlier.number,
    ]
    assert row_numbers(client.get(url, {"dispatched_from": params["dispatched_from"]})) == [
        later.number,
        received.number,
        last.number,
        first.number,
    ]


@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
def test_date_filters_survive_sort_pagination_and_csv(
    client, people, register, event, make_request, make_shipment
):
    if register == "request":
        expected = [make_request(("approve", FIRST)).number for _ in range(26)]
        make_request(("approve", AFTER))
        make_request(("approve", FIRST), title="Other synthetic request")
        search = "Synthetic date test"
    else:
        expected = [make_shipment(FIRST).number for _ in range(26)]
        make_shipment(AFTER)
        make_shipment(FIRST, tracking="DEMO-OTHER")
        search = "DEMO-TRACK"

    client.force_login(people["manager"])
    url = reverse(f"distribution:{register}-list")
    params = {**date_range(event), "q": search}
    response = client.get(url, params)
    assert row_numbers(response) == expected[::-1][:25]
    assert response.context["more_open"]

    # Follow rendered links to verify they carry both date parameters and the search.
    sort_link = re.search(r'class="vr-sort" draggable="false" href="([^"]+)"', response.text)
    sorted_response = client.get(urljoin(url, unescape(sort_link[1])))
    assert row_numbers(sorted_response) == expected[:25]
    next_link = re.search(r'href="([^"]+)" rel="next"', sorted_response.text)
    second_page = client.get(urljoin(url, unescape(next_link[1])))
    assert row_numbers(second_page) == expected[25:]
    assert second_page.context["page_obj"].paginator.count == len(expected)

    export = client.get(second_page.context["export_url"])
    assert export.status_code == 200
    rows = csv.DictReader(io.StringIO(export.text))
    assert [row[register] for row in rows] == expected


@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
@pytest.mark.parametrize(
    ("start", "end", "field", "error"),
    [
        ("2026-02-30", "2026-11-01", "from", "Enter a valid date."),
        ("2026-11-02", "2026-11-01", "to", "The end date is before the start date."),
    ],
)
def test_invalid_date_filters_show_inline_errors(
    client, people, register, event, start, end, field, error
):
    client.force_login(people["manager"])
    url = reverse(f"distribution:{register}-list")
    params = {f"{event}_from": start, f"{event}_to": end}
    response = client.get(url, params)

    assert row_numbers(response) == []
    assert response.context["filter_form"].errors[f"{event}_{field}"] == [error]
    assert f'id="id_{event}_{field}_error"' in response.text
    assert f"<li>{error}</li>" in response.text
    assert 'class="vr-grid-more collapse show"' in response.text
    assert response.context["export_url"] is None
    export = client.get(reverse("distribution:export", args=[f"{register}s"]), params)
    assert export.status_code == 302
    assert export.url == reverse(f"distribution:{register}-list", query=params)


@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
def test_date_filters_keep_register_and_export_staff_only(client, people, register, event):
    client.force_login(people["nobody"])
    params = date_range(event)
    assert client.get(reverse(f"distribution:{register}-list"), params).status_code == 403
    assert (
        client.get(reverse("distribution:export", args=[f"{register}s"]), params).status_code == 403
    )


def test_decided_column_shows_the_latest_decision_that_meets_the_filters(
    client, people, make_request
):
    multiple = make_request(("return", FIRST), ("return", LAST), ("approve", AFTER))
    single = make_request(("approve", FIRST))
    draft = make_request(status=SpecimenRequest.Status.DRAFT)
    client.force_login(people["viewer"])
    url = reverse("distribution:request-list")

    def decided(params):
        response = client.get(url, params)
        assert '<th scope="col"' in response.text and 'data-vr-col="decided"' in response.text
        return {row.number: row.decided_at for row in response.context["page_obj"]}, response

    rows, response = decided({})
    assert rows == {draft.number: None, single.number: FIRST, multiple.number: AFTER}
    assert f'datetime="{AFTER.isoformat()}"' in response.text
    assert f'datetime="{AFTER.isoformat()}">2026-11-02 00:00</time>' in response.text

    # Filtered by the two local days, every row shows a decision inside them.
    rows, response = decided(date_range("decided"))
    assert rows == {single.number: FIRST, multiple.number: LAST}
    assert f'datetime="{LAST.isoformat()}"' in response.text
    assert f'datetime="{AFTER.isoformat()}"' not in response.text
    rows, _ = decided({"decided_to": FIRST.date().isoformat()})
    assert rows == {single.number: FIRST, multiple.number: FIRST}

    # Sortable, and in the CSV with the list's value.
    sorted_rows = client.get(url, {"sort": "decided"}).context["page_obj"]
    assert [row.number for row in sorted_rows] == [single.number, multiple.number, draft.number]
    # Newest first too, with the undecided request still last.
    sorted_rows = client.get(url, {"sort": "-decided"}).context["page_obj"]
    assert [row.number for row in sorted_rows] == [multiple.number, single.number, draft.number]
    export = client.get(reverse("distribution:export", args=["requests"]), date_range("decided"))
    assert {
        row["request"]: row["decided_at"] for row in csv.DictReader(io.StringIO(export.text))
    } == {
        multiple.number: LAST.strftime("%Y-%m-%d %H:%M:%S"),
        single.number: FIRST.strftime("%Y-%m-%d %H:%M:%S"),
    }


@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
@pytest.mark.parametrize("value", ["01/02/2026", "02/01/2026", "2026-2-1", "Feb 1 2026"])
def test_date_filters_accept_only_iso_dates(
    client, people, register, event, value, make_request, make_shipment
):
    moment = datetime(2026, 2, 1, 12, tzinfo=ZONE)
    record = make_request(("approve", moment)) if register == "request" else make_shipment(moment)
    client.force_login(people["manager"])
    url = reverse(f"distribution:{register}-list")

    response = client.get(url, {f"{event}_from": value})
    assert row_numbers(response) == []
    assert response.context["filter_form"].errors[f"{event}_from"] == ["Enter a valid date."]
    assert f'id="id_{event}_from_error"' in response.text
    assert response.context["export_url"] is None

    iso = {f"{event}_from": "2026-02-01", f"{event}_to": "2026-02-01"}
    assert row_numbers(client.get(url, iso)) == [record.number]


def test_request_help_says_requests_without_a_decision_never_match(client, people, make_request):
    make_request(status=SpecimenRequest.Status.DRAFT)
    make_request(status=SpecimenRequest.Status.SUBMITTED)
    make_request(status=SpecimenRequest.Status.CANCELLED)
    client.force_login(people["viewer"])
    url = reverse("distribution:request-list")
    assert row_numbers(client.get(url, {"decided_to": "2099-12-31"})) == []

    response = client.get(url)
    sentence = (
        "A request with no recorded decision (a draft, one awaiting its first decision or one "
        "cancelled before a decision) never matches either date."
    )
    assert sentence in unescape(response.text)


def test_date_filter_changelog_entry_links_to_the_requests_register():
    entry = next(
        e for e in changelog.entries() if e.title.startswith("Filter Requests by decision")
    )
    assert (entry.area, entry.link) == ("Requests", "distribution:request-list")
    assert reverse(entry.link) == reverse("distribution:request-list")


@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
def test_query_count_does_not_grow_with_rows_or_decisions(
    client, people, register, event, make_request, make_shipment
):
    client.force_login(people["manager"])
    url = reverse(f"distribution:{register}-list")
    decisions = (("return", FIRST), ("return", LAST), ("approve", END_OF_LAST))

    def add(count):
        for _ in range(count):
            make_request(*decisions) if register == "request" else make_shipment(LAST)

    def measure(params):
        with CaptureQueriesContext(connection) as captured:
            response = client.get(url, params)
        assert response.status_code == 200
        return len(captured), len(response.context["page_obj"])

    add(2)
    filters = ({}, date_range(event), {**date_range(event), "sort": event})
    for params in filters:
        client.get(url, params)  # warm the session and the saved sort preference
    before = [measure(params) for params in filters]
    add(20)
    after = [measure(params) for params in filters]
    assert [queries for queries, _ in after] == [queries for queries, _ in before]
    assert [rows for _, rows in after] != [rows for _, rows in before]


# America/Santiago changes its clocks at midnight. On Saturday 2026-04-04 at 24:00 (-03) the
# clocks go back to 23:00 (-04), so the day lasts 25 hours and its last hour is repeated; on
# 2026-09-06 midnight (-04) becomes 01:00 (-03), so the day starts at 01:00.
SANTIAGO = ZoneInfo("America/Santiago")
UTC = ZoneInfo("UTC")


@pytest.mark.parametrize(
    ("day", "starts", "ends"),
    [
        ("2026-04-04", datetime(2026, 4, 4, 3, tzinfo=UTC), datetime(2026, 4, 5, 4, tzinfo=UTC)),
        ("2026-04-05", datetime(2026, 4, 5, 4, tzinfo=UTC), datetime(2026, 4, 6, 4, tzinfo=UTC)),
        ("2026-09-06", datetime(2026, 9, 6, 4, tzinfo=UTC), datetime(2026, 9, 7, 3, tzinfo=UTC)),
    ],
)
@pytest.mark.parametrize(
    ("register", "event"), [("request", "decided"), ("shipment", "dispatched")]
)
def test_a_clock_change_at_midnight_keeps_whole_local_days(
    client, people, settings, register, event, day, starts, ends, make_request, make_shipment
):
    settings.TIME_ZONE = SANTIAGO.key
    microsecond = timedelta(microseconds=1)

    def local_day(moment):
        return moment.astimezone(SANTIAGO).date().isoformat()

    assert (
        local_day(starts - microsecond) < day == local_day(starts) == local_day(ends - microsecond)
    )
    assert local_day(ends) > day

    def make(moment):
        if register == "request":
            return make_request(("approve", moment))
        return make_shipment(moment)

    make(starts - microsecond)
    first = make(starts)
    # 23:30 twice on 2026-04-04: once at -03, then again at -04 after the clocks go back.
    late = make(ends - timedelta(minutes=90))
    later = make(ends - timedelta(minutes=30))
    last = make(ends - microsecond)
    make(ends)
    client.force_login(people["viewer"])
    url = reverse(f"distribution:{register}-list")
    params = {f"{event}_from": day, f"{event}_to": day}
    expected = [last.number, later.number, late.number, first.number]
    assert row_numbers(client.get(url, params)) == expected


def test_decision_dates_combine_with_every_request_filter(
    client, people, dist, world, make_request
):
    """Each other filter narrows the decision-date rows, and the dates narrow its rows."""
    manager = people["manager"]
    other_institution = Institution.objects.create(
        code="EXO", name="Other Example Institute", created_by=manager
    )
    other_investigator = Investigator.objects.create(
        code="INV-002",
        name="Other Example Investigator",
        institution=other_institution,
        email="other-investigator@example.invalid",
        created_by=manager,
    )
    specimen = dist.specimens[0]

    # Decided today, through the services.
    allocated = approved_request(people, dist, world)
    allocate(people, allocated, [specimen])
    plain = approved_request(people, dist, world)
    resubmitted = new_request(people["technician"], dist, world)
    resubmitted.refresh_from_db()
    services.submit_request(
        actor=people["technician"],
        request_id=resubmitted.pk,
        expected_revision=resubmitted.revision,
    )
    resubmitted.refresh_from_db()
    services.decide_request(
        actor=people["decider"],
        request_id=resubmitted.pk,
        expected_revision=resubmitted.revision,
        submission_number=resubmitted.latest_submission,
        decision="return",
        conditions="",
        committee_reference="",
        conflicts_note="",
        reason="Clarify the volumes",
    )
    resubmitted.refresh_from_db()
    services.submit_request(
        actor=people["technician"],
        request_id=resubmitted.pk,
        expected_revision=resubmitted.revision,
    )
    never_decided = new_request(people["technician"], dist, world)
    never_decided.refresh_from_db()
    services.submit_request(
        actor=people["technician"],
        request_id=never_decided.pk,
        expected_revision=never_decided.revision,
    )

    # Decided on the past days.
    past = make_request(("approve", FIRST))
    past_awaiting = make_request(("return", LAST), status=SpecimenRequest.Status.SUBMITTED)
    other = make_request(("approve", FIRST), investigator=other_investigator)

    today = timezone.localdate()
    recent = {
        "decided_from": (today - timedelta(days=1)).isoformat(),
        "decided_to": today.isoformat(),
    }
    earlier = date_range("decided")
    client.force_login(people["decider_manager"])
    url = reverse("distribution:request-list")

    def rows(dates, **params):
        return set(row_numbers(client.get(url, {**dates, **params, "per_page": 100})))

    def numbers(*requests):
        return {request.number for request in requests}

    assert rows(recent) == numbers(allocated, plain, resubmitted)
    assert rows(earlier) == numbers(past, past_awaiting, other)
    cases = [
        (
            {"investigator": dist.investigator.pk},
            (allocated, plain, resubmitted),
            (past, past_awaiting),
        ),
        ({"investigator": other_investigator.pk}, (), (other,)),
        (
            {"institution": dist.institution.pk},
            (allocated, plain, resubmitted),
            (past, past_awaiting),
        ),
        ({"institution": other_institution.pk}, (), (other,)),
        ({"specimen": specimen.accession.lower()}, (allocated,), ()),
        ({"to_pick": "on"}, (allocated,), ()),
        ({"unallocated": "on"}, (plain,), (past, other)),
        ({"awaiting_me": "on"}, (resubmitted,), (past_awaiting,)),
    ]
    for params, in_recent, in_earlier in cases:
        assert rows(recent, **params) == numbers(*in_recent), params
        assert rows(earlier, **params) == numbers(*in_earlier), params
    assert rows({}, awaiting_me="on") == numbers(resubmitted, never_decided, past_awaiting)


# --- review of #145 ---------------------------------------------------------------------------

INVALID = {
    "request": {"decided_from": "01/02/2026"},
    "shipment": {"dispatched_from": "01/02/2026"},
    "return": {"review": "bogus"},
}


@pytest.mark.parametrize(
    ("register", "sort"),
    [
        (key, prefix + column)
        for key, spec in request_lists.SPECS.items()
        for column in spec.columns
        for prefix in ("", "-")
    ],
)
def test_every_sort_works_with_an_invalid_filter(client, people, register, sort):
    client.force_login(people["manager"])
    response = client.get(
        reverse(f"distribution:{register}-list"), {**INVALID[register], "sort": sort}
    )
    assert row_numbers(response) == []
    assert response.context["filter_form"].errors
    assert "These filters cannot be applied" in response.text


@pytest.mark.parametrize(
    "params",
    [
        {"decided_from": "01/02/2026"},
        {"decided_until": "garbage"},
        {"decided_from": "2026-11-02", "decided_to": "2026-11-01"},
        {"status": "bogus"},
        {"investigator": "999999"},
        {"awaiting_me": "on"},
    ],
)
def test_a_saved_decided_sort_survives_an_invalid_filter(client, people, make_request, params):
    make_request(("approve", FIRST))
    client.force_login(people["viewer"])  # cannot decide, so awaiting_me is invalid
    url = reverse("distribution:request-list")
    for sort in ("decided", "-decided"):
        assert client.get(url, {"sort": sort}).status_code == 200  # saved per user
        response = client.get(url, params)
        assert response.context["sort"] == sort
        assert row_numbers(response) == []
        assert response.context["filter_form"].errors


def test_decided_column_honours_the_decision_cutoff(client, people, make_request):
    cutoff = FIRST + timedelta(hours=3)
    request = make_request(("return", FIRST), ("approve", FIRST + timedelta(hours=6)))
    client.force_login(people["manager"])
    day = {"decided_from": FIRST.date().isoformat(), "decided_to": FIRST.date().isoformat()}
    url = reverse("distribution:request-list")

    response = client.get(url, day)
    assert [row.decided_at for row in response.context["page_obj"]] == [FIRST + timedelta(hours=6)]
    params = {**day, "decided_until": cutoff.isoformat()}
    response = client.get(url, params)
    assert [row.decided_at for row in response.context["page_obj"]] == [FIRST]
    export = client.get(reverse("distribution:export", args=["requests"]), params)
    assert [row["decided_at"] for row in csv.DictReader(io.StringIO(export.text))] == [
        FIRST.strftime("%Y-%m-%d %H:%M:%S")
    ]
    assert request.number in export.text


@pytest.mark.parametrize("register", ["request", "shipment"])
@pytest.mark.parametrize("params", [{}, {"sort": ""}])
def test_csv_without_a_sort_uses_register_default(client, people, register, params, request):
    if register == "request":
        make_request = request.getfixturevalue("make_request")
        older = make_request(("approve", FIRST))
        newer = make_request(("approve", LAST))
    else:
        make_shipment = request.getfixturevalue("make_shipment")
        older = make_shipment(FIRST)
        newer = make_shipment(LAST)
    client.force_login(people["viewer"])
    listing = client.get(reverse(f"distribution:{register}-list"))
    export = client.get(reverse("distribution:export", args=[f"{register}s"]), params)
    assert row_numbers(listing) == [newer.number, older.number]
    assert [row[register] for row in csv.DictReader(io.StringIO(export.text))] == row_numbers(
        listing
    )


def test_request_csv_appends_decided_at_after_the_existing_columns(client, people, make_request):
    make_request(("approve", FIRST))
    client.force_login(people["manager"])
    export = client.get(reverse("distribution:export", args=["requests"]))
    header = next(csv.reader(io.StringIO(export.text)))
    assert header == [
        "request",
        "status",
        "title",
        "investigator",
        "institution",
        "received_via",
        "lines",
        "allocated_or_picked",
        "shipped",
        "needed_by",
        "agreement",
        "created_at",
        "decided_at",
    ]


def test_empty_dates_sort_last_in_both_directions(client, people, make_request, make_shipment):
    early = make_request(("approve", FIRST))
    late = make_request(("approve", AFTER))
    early.needed_by, late.needed_by = FIRST.date(), AFTER.date()
    SpecimenRequest.objects.bulk_update([early, late], ["needed_by"])
    undated = make_request(status=SpecimenRequest.Status.DRAFT)
    sent_early, sent_late = make_shipment(FIRST), make_shipment(AFTER)
    draft = make_shipment(None, state=Shipment.State.DRAFT)
    # The shipments' request is decided; give it a date too, so one request has neither.
    SpecimenRequest.objects.filter(shipments__isnull=False).update(needed_by=BEFORE.date())
    client.force_login(people["manager"])

    requests = reverse("distribution:request-list")
    shipments = reverse("distribution:shipment-list")
    for url, column, first, second, blank in (
        (requests, "needed", early, late, undated),
        (requests, "decided", early, late, undated),
        (shipments, "packed", sent_early, sent_late, draft),
        (shipments, "dispatched", sent_early, sent_late, draft),
    ):
        ascending = row_numbers(client.get(url, {"sort": column}))
        descending = row_numbers(client.get(url, {"sort": f"-{column}"}))
        assert ascending[-1] == descending[-1] == blank.number, column
        assert ascending.index(first.number) < ascending.index(second.number), column
        assert descending.index(second.number) < descending.index(first.number), column

    export = client.get(reverse("distribution:export", args=["requests"]), {"sort": "-decided"})
    assert [row["request"] for row in csv.DictReader(io.StringIO(export.text))][-1] == (
        undated.number
    )


@pytest.mark.parametrize(
    ("register", "column_names"),
    [("request", "Needed by or Decided"), ("shipment", "Packed or Dispatched")],
)
def test_help_says_which_date_forms_are_refused(client, people, register, column_names):
    client.force_login(people["viewer"])
    text = unescape(client.get(reverse(f"distribution:{register}-list")).text)
    assert "as the date picker does; any other form shows an error" not in text
    assert "A date in a link or address must be YYYY-MM-DD; any other form shows an error." in text
    assert "rewrites it as YYYY-MM-DD" in text
    assert f"When you sort by {column_names}," in text
    assert "without that date come last in both directions." in text


def test_decided_column_changelog_entry_says_what_the_date_fields_refuse():
    entry = next(e for e in changelog.entries() if e.title.startswith("See when each request"))
    assert "in a link or address" in entry.summary
    assert "still rewrite what you type" in entry.summary
    assert "`decided_at`" in entry.notes and "last column" in entry.notes
