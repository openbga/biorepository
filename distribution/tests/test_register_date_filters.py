"""Date drill-downs use repository calendar days on the registers and their CSV exports."""

import csv
import io
import re
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from distribution.models import RequestDecision, RequestSubmission, Shipment, SpecimenRequest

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
    def create(*decisions, status=SpecimenRequest.Status.APPROVED, title="Synthetic date test"):
        request = SpecimenRequest.objects.create(
            title=title,
            investigator=dist.investigator,
            institution=dist.institution,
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
