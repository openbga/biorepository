"""Quality indicator drill-downs share calendar dates with the register and CSV selection."""

import csv
import io
import re
from datetime import datetime, timedelta
from html import unescape
from unittest.mock import patch
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.models import AuditEvent
from equipment import services as equipment_services
from equipment.tests import conftest as equipment_fixtures
from equipment.tests.test_services import close, in_review, reopen
from quality import deviation_services
from quality.models import AuditFinalization, InventoryAudit
from quality.tests.test_deviations import create, review, submit

people = equipment_fixtures.people
tank = equipment_fixtures.tank
world = equipment_fixtures.world

pytestmark = pytest.mark.django_db
ZONE = ZoneInfo("America/New_York")
FIRST = datetime(2026, 10, 31, tzinfo=ZONE)
LAST = datetime(2026, 11, 1, tzinfo=ZONE)  # The clocks go back on the last day.
AFTER = datetime(2026, 11, 2, tzinfo=ZONE)
BEFORE = FIRST - timedelta(microseconds=1)
END_OF_LAST = AFTER - timedelta(microseconds=1)

RANGES = [
    ("excursion", "opened"),
    ("excursion", "closed"),
    ("deviation", "created"),
    ("deviation", "closed"),
    ("audit", "completed"),
]


@pytest.fixture(autouse=True)
def repository_timezone(settings):
    settings.TIME_ZONE = ZONE.key


def range_params(event, start=FIRST, end=LAST):
    return {f"{event}_from": start.date().isoformat(), f"{event}_to": end.date().isoformat()}


def list_url(register, query=None):
    app = "equipment" if register == "excursion" else "quality"
    return reverse(f"{app}:{register}-list", query=query)


def export_url(register):
    if register == "excursion":
        return reverse("equipment:export", args=[register])
    return reverse(f"quality:{register}-export")


def row_numbers(response):
    assert response.status_code == 200
    return [row.number for row in response.context["page_obj"]]


@pytest.fixture
def make_audit(people, world):
    def make(at=None, *, outcome="completed", reason="Synthetic stock check"):
        audit = InventoryAudit.objects.create(
            box=world.box,
            box_code=world.box.code,
            box_revision=world.box.revision,
            location={},
            positions=[],
            created_at=BEFORE - timedelta(days=1),
            created_by=people["technician"],
            reason=reason,
        )
        if at is not None:
            AuditFinalization.objects.create(
                audit=audit,
                outcome=outcome,
                recorded_at=at,
                actor=people["technician"],
                reason="Synthetic finalization",
            )
        return audit

    return make


def test_excursion_range_uses_latest_close_and_combines_with_started_dates(client, people, tank):
    url = list_url("excursion")
    client.force_login(people["manager"])
    manager, technician = people["manager"], people["technician"]
    with patch("django.utils.timezone.now", return_value=BEFORE):
        earlier = close(manager, in_review(people, tank))
    with patch("django.utils.timezone.now", return_value=FIRST):
        first = close(manager, in_review(people, tank))
        twice = close(manager, in_review(people, tank))
        reopened = close(manager, in_review(people, tank))
    with patch("django.utils.timezone.now", return_value=FIRST + timedelta(hours=1)):
        twice = reopen(manager, twice)
        reopened = reopen(manager, reopened)
    assert row_numbers(client.get(url, range_params("closed", FIRST, FIRST))) == [first.number]
    with patch("django.utils.timezone.now", return_value=LAST):
        twice = close(
            manager,
            equipment_services.submit_excursion(
                actor=technician, excursion_id=twice.pk, expected_revision=twice.revision
            ),
        )
        last = close(manager, in_review(people, tank))
    with patch("django.utils.timezone.now", return_value=END_OF_LAST):
        late = close(manager, in_review(people, tank))
    with patch("django.utils.timezone.now", return_value=AFTER):
        later = close(manager, in_review(people, tank))

    params = {**range_params("closed"), "sort": "number"}
    assert row_numbers(client.get(url, params)) == [
        first.number,
        twice.number,
        last.number,
        late.number,
    ]
    assert row_numbers(client.get(url, range_params("closed", FIRST, FIRST))) == [first.number]
    assert row_numbers(client.get(url, {"closed_to": params["closed_to"], "sort": "number"})) == [
        earlier.number,
        first.number,
        twice.number,
        last.number,
        late.number,
    ]
    assert row_numbers(
        client.get(url, {"closed_from": params["closed_from"], "sort": "number"})
    ) == [
        first.number,
        twice.number,
        last.number,
        late.number,
        later.number,
    ]
    # The end-of-day close is the only match that also started on the last day.
    assert row_numbers(client.get(url, {**params, "date_from": LAST.date().isoformat()})) == [
        late.number,
    ]
    assert row_numbers(client.get(url, {**params, "status": "open"})) == []
    assert row_numbers(client.get(url, {"status": "open"})) == [reopened.number]


def test_excursion_opened_range_uses_the_record_opening_instead_of_the_start(client, people, tank):
    """Opened is when the record was opened; Started is when the temperature left its limits.
    Each excursion here started five hours before it was recorded."""
    url = list_url("excursion")
    client.force_login(people["viewer"])
    rows = {}
    for name, moment in (
        ("earlier", BEFORE),
        ("first", FIRST),
        ("last", LAST),
        ("late", END_OF_LAST),
        ("later", AFTER),
    ):
        with patch("django.utils.timezone.now", return_value=moment):
            rows[name] = in_review(people, tank).number
    # Reopening does not move the opening: still listed on the day it was opened.
    with patch("django.utils.timezone.now", return_value=AFTER):
        reopen(people["manager"], close(people["manager"], in_review(people, tank)))

    params = {**range_params("opened"), "sort": "number"}
    assert row_numbers(client.get(url, params)) == [rows["first"], rows["last"], rows["late"]]
    assert row_numbers(client.get(url, {"opened_to": params["opened_to"], "sort": "number"})) == [
        rows["earlier"],
        rows["first"],
        rows["last"],
        rows["late"],
    ]
    assert rows["later"] in row_numbers(
        client.get(url, {"opened_from": AFTER.date().isoformat(), "sort": "number"})
    )
    # The record opened at the first midnight started the evening before, so the Started range
    # of that day lists the one opened the next midnight instead; the two ranges combine.
    first_day = FIRST.date().isoformat()
    started = {"date_from": first_day, "date_to": first_day}
    assert row_numbers(client.get(url, started)) == [rows["last"]]
    assert row_numbers(client.get(url, range_params("opened", FIRST, FIRST))) == [rows["first"]]
    assert row_numbers(client.get(url, {**params, "date_from": LAST.date().isoformat()})) == [
        rows["late"]
    ]


def test_excursion_register_and_csv_show_opened_and_closed_in_local_time(client, people, tank):
    """The Opened and Closed filters select by these times, so the grid and the CSV show them:
    a count followed from Repository indicators can be checked row by row."""
    opened_at = datetime(2026, 11, 1, 13, 30, tzinfo=ZONE)
    closed_at = datetime(2026, 11, 1, 22, 15, tzinfo=ZONE)  # 2026-11-02 in UTC.
    with patch("django.utils.timezone.now", return_value=opened_at):
        reopened = close(people["manager"], in_review(people, tank))
    with patch("django.utils.timezone.now", return_value=opened_at + timedelta(minutes=10)):
        closed = in_review(people, tank)
    with patch("django.utils.timezone.now", return_value=closed_at):
        closed = close(people["manager"], closed)
        reopened = reopen(people["manager"], reopened)
    client.force_login(people["viewer"])
    params = {**range_params("opened", LAST, LAST), "sort": "opened"}

    response = client.get(list_url("excursion"), params)
    assert row_numbers(response) == [reopened.number, closed.number]
    html = response.text
    for col, label in (("opened", "Opened"), ("closed", "Closed")):
        assert f'data-vr-col="{col}" data-vr-col-priority="low" data-vr-col-label="{label}"' in html
    rows = re.findall(r"<tr>\s*<th scope=\"row\">.*?</tr>", html, re.S)
    # Started and Ended come first.
    assert [re.findall(r"<time [^>]*>([^<]+)</time>", row)[2:] for row in rows] == [
        ["2026-11-01 13:30"],
        ["2026-11-01 13:40", "2026-11-01 22:15"],
    ]
    assert '<span class="vr-muted">—</span></td>' in rows[0]
    assert row_numbers(client.get(list_url("excursion"), {**params, "sort": "-closed"})) == [
        reopened.number,  # No close sorts first, newest first, as Ended does.
        closed.number,
    ]

    download = client.get(response.context["export_url"])
    content = b"".join(download.streaming_content).decode() if download.streaming else download.text
    header, *lines = list(csv.reader(io.StringIO(content)))
    opened_column, closed_column = header.index("Opened"), header.index("Closed")
    assert header[opened_column - 1] == "Ended" and closed_column == opened_column + 1
    assert [(line[0], line[opened_column], line[closed_column]) for line in lines] == [
        (reopened.number, "2026-11-01 13:30:00", ""),
        (closed.number, "2026-11-01 13:40:00", "2026-11-01 22:15:00"),
    ]


def test_deviation_range_uses_latest_close_and_creation_instead_of_occurrence(client, people):
    url = list_url("deviation")
    client.force_login(people["manager"])
    with patch("django.utils.timezone.now", return_value=FIRST):
        twice = review(people, submit(people, create(people, complete=True)))
        first = create(people)
        reopened = review(people, submit(people, create(people, complete=True)))
    with patch("django.utils.timezone.now", return_value=FIRST + timedelta(hours=1)):
        for row in (twice, reopened):
            deviation_services.reopen_deviation(
                actor=people["manager"],
                deviation_id=row.pk,
                expected_revision=row.revision,
                reason="Synthetic evidence added",
            )
        twice.refresh_from_db()
    with patch("django.utils.timezone.now", return_value=LAST):
        twice = review(people, submit(people, twice))
        last = create(people)
    with patch("django.utils.timezone.now", return_value=END_OF_LAST):
        late = review(people, submit(people, create(people, complete=True)))
    with patch("django.utils.timezone.now", return_value=AFTER):
        review(people, submit(people, create(people, complete=True)))
    with patch("django.utils.timezone.now", return_value=BEFORE):
        review(people, submit(people, create(people, complete=True)))

    params = {"sort": "number", **range_params("created")}
    assert row_numbers(client.get(url, params)) == [
        twice.number,
        first.number,
        reopened.number,
        last.number,
        late.number,
    ]
    assert row_numbers(client.get(url, {**params, "status": "open"})) == [
        first.number,
        reopened.number,
        last.number,
    ]
    closes = range_params("closed")
    assert row_numbers(client.get(url, {**closes, "sort": "number"})) == [twice.number, late.number]
    assert row_numbers(client.get(url, range_params("closed", FIRST, FIRST))) == []
    assert row_numbers(
        client.get(url, {**params, **closes, "created_from": LAST.date().isoformat()})
    ) == [
        late.number,
    ]


def test_audit_range_uses_completion_and_excludes_cancelled_and_open(client, people, make_audit):
    earlier = make_audit(BEFORE)
    first = make_audit(FIRST)
    last = make_audit(LAST)
    late = make_audit(END_OF_LAST)
    later = make_audit(AFTER)
    cancelled = make_audit(FIRST, outcome="cancelled")
    make_audit()
    client.force_login(people["viewer"])
    url = list_url("audit")
    params = {**range_params("completed"), "sort": "number"}
    assert row_numbers(client.get(url, params)) == [first.number, last.number, late.number]
    assert row_numbers(client.get(url, {**params, "status": "cancelled"})) == []
    assert row_numbers(client.get(url, {"status": "cancelled"})) == [cancelled.number]
    assert row_numbers(
        client.get(url, {"completed_to": params["completed_to"], "sort": "number"})
    ) == [
        earlier.number,
        first.number,
        last.number,
        late.number,
    ]
    assert row_numbers(
        client.get(url, {"completed_from": params["completed_from"], "sort": "number"})
    ) == [
        first.number,
        last.number,
        late.number,
        later.number,
    ]


@pytest.mark.parametrize(("register", "event"), RANGES)
def test_date_filters_survive_sort_pagination_and_csv(
    client, people, register, event, make_audit, tank
):
    if register == "excursion":
        with patch("django.utils.timezone.now", return_value=FIRST):
            rows = [close(people["manager"], in_review(people, tank)) for _ in range(26)]
        with patch("django.utils.timezone.now", return_value=AFTER):
            close(people["manager"], in_review(people, tank))
        search = tank.code
    elif register == "deviation":
        with patch("django.utils.timezone.now", return_value=FIRST):
            rows = [
                review(people, submit(people, create(people, complete=True))) for _ in range(26)
            ]
            create(people, title="Other synthetic report")
        with patch("django.utils.timezone.now", return_value=AFTER):
            review(people, submit(people, create(people, complete=True)))
        search = "Synthetic container"
    else:
        rows = [make_audit(FIRST) for _ in range(26)]
        make_audit(AFTER)
        make_audit(FIRST, reason="Other synthetic review")
        search = "Synthetic stock check"

    expected = [row.number for row in rows]
    client.force_login(people["manager"])
    url = list_url(register)
    params = {**range_params(event), "q": search, "sort": "-number"}
    response = client.get(url, params)
    assert row_numbers(response) == expected[::-1][:25]
    assert 'class="vr-grid-more collapse show"' in response.text

    sort_link = re.search(r'class="vr-sort" draggable="false" href="([^"]+)"', response.text)
    sorted_response = client.get(urljoin(url, unescape(sort_link[1])))
    assert row_numbers(sorted_response) == expected[:25]
    next_link = re.search(r'href="([^"]+)" rel="next"', sorted_response.text)
    second_page = client.get(urljoin(url, unescape(next_link[1])))
    assert row_numbers(second_page) == expected[25:]
    assert second_page.context["page_obj"].paginator.count == len(expected)

    download = client.get(second_page.context["export_url"])
    assert download.status_code == 200
    content = b"".join(download.streaming_content).decode() if download.streaming else download.text
    _, *csv_rows = list(csv.reader(io.StringIO(content)))
    assert [row[0] for row in csv_rows] == expected
    action = {
        "excursion": "equipment.exported",
        "deviation": "quality.deviations_exported",
        "audit": "quality.inventory_audits_exported",
    }[register]
    audit = AuditEvent.objects.get(action=action)
    assert audit.after["rows"] == len(expected)
    assert all(audit.after["filters"][key] == value for key, value in range_params(event).items())


@pytest.mark.parametrize(("register", "event"), RANGES)
@pytest.mark.parametrize(
    ("start", "end", "field", "error"),
    [
        ("2026-02-30", "2026-11-01", "from", "Enter a valid date."),
        ("10/31/2026", "2026-11-01", "from", "Enter a valid date."),
        ("2026-10-3", "2026-11-01", "from", "Enter a valid date."),
        ("2026-11-02", "2026-11-01", "to", "The end date is before the start date."),
    ],
)
def test_invalid_date_filters_show_inline_errors(
    client, people, register, event, start, end, field, error
):
    client.force_login(people["manager"])
    url = list_url(register)
    params = {f"{event}_from": start, f"{event}_to": end}
    response = client.get(url, params)

    assert row_numbers(response) == []
    assert response.context["filter_form"].errors[f"{event}_{field}"] == [error]
    assert f'id="id_{event}_{field}_error"' in response.text
    assert f"<li>{error}</li>" in response.text
    assert 'class="vr-grid-more collapse show"' in response.text
    assert not response.context["export_url"]
    download = client.get(export_url(register), params)
    assert download.status_code == 302
    assert download.url == list_url(register, query=params)
    assert not AuditEvent.objects.exists()
