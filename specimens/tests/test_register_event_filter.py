"""The Specimens register's custody event and lineage filters (the specimen flow indicator's
drill-down, specimens.indicators): specimens with an event of a kind on local dates, at most up to
a carried cutoff, listed once each; corrections are not events. All data is synthetic."""

import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from core.demo_clock import recorded_at
from specimens import services
from specimens.models import CustodyEvent

from .conftest import child, derive, fresh, register

pytestmark = pytest.mark.django_db

ZONE = ZoneInfo("America/New_York")
URL = reverse("specimens:specimen-list")


@pytest.fixture(autouse=True)
def repository_time_zone(settings):
    settings.TIME_ZONE = ZONE.key
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def local(*args):
    return datetime(*args, tzinfo=ZONE)


def registered(people, world, moment):
    with recorded_at(moment):
        return register(people["technician"], world, occurred_at=moment)


def dispatched(people, specimen, occurred, recorded=None):
    manager = people["manager"]
    return CustodyEvent.objects.create(
        specimen=specimen,
        kind="dispatch",
        actor=manager,
        occurred_at=occurred,
        recorded_at=recorded or occurred,
        reason="Synthetic dispatch",
        from_custodian=manager,
        destination="Example laboratory",
    )


@pytest.fixture
def history(people, world):
    """Registrations at 23:30 on 31 October and 00:30 on 1 November local time (both 1 November
    in UTC); the second dispatched twice in November, once recorded late; the first's
    registration corrected in November; two aliquots of the second."""
    first = registered(people, world, local(2026, 10, 31, 23, 30))
    second = registered(people, world, local(2026, 11, 1, 0, 30))
    dispatched(people, second, local(2026, 11, 10, 9))
    late = dispatched(people, second, local(2026, 11, 20, 9), local(2026, 11, 27, 9))
    registration = first.custody.get(kind="register")
    with recorded_at(local(2026, 11, 5, 9)):
        services.correct_custody(
            actor=people["manager"],
            event_id=registration.pk,
            expected_revision=fresh(first).revision,
            values={"to_custodian_id": people["manager"].pk},
            reason="Custodian transcribed wrongly",
        )
    with recorded_at(local(2026, 11, 2, 9)):
        family = derive(
            people["technician"],
            second,
            [child(world, "0.500000"), child(world, "0.500000")],
            consumed="1.000000",
            occurred_at=local(2026, 11, 2, 9),
        )
    return {"first": first, "second": second, "late": late, "family": family}


def listed(client, **query):
    response = client.get(URL, query)
    assert response.status_code == 200
    return sorted(row.accession for row in response.context["page_obj"].object_list)


def test_event_dates_are_local_days_and_each_specimen_is_one_row(client, people, history):
    client.force_login(people["viewer"])
    first, second = history["first"].accession, history["second"].accession
    family = sorted(s.accession for s in history["family"])
    assert listed(client, event="register", event_from="2026-10-31", event_to="2026-10-31") == [
        first
    ]
    november = listed(client, event="register", event_from="2026-11-01", event_to="2026-11-30")
    assert november == sorted([second, *family])
    # Dispatched twice in November: one row.
    assert listed(client, event="dispatch", event_from="2026-11-01", event_to="2026-11-30") == [
        second
    ]
    # Ever dispatched: the event without dates.
    assert listed(client, event="dispatch") == [second]


def test_a_correction_is_not_an_event(client, people, history):
    """The first specimen's only custody record on 5 November is the correction of its
    registration: it is not listed for that day, even with any event."""
    client.force_login(people["viewer"])
    assert listed(client, event_from="2026-11-05", event_to="2026-11-05") == []
    assert history["first"].accession in listed(
        client, event="register", event_from="2026-10-01", event_to="2026-10-31"
    )


def test_lineage_selects_primaries_or_aliquots_and_derivatives(client, people, history):
    client.force_login(people["viewer"])
    family = sorted(s.accession for s in history["family"])
    assert listed(client, lineage="derived") == family
    assert listed(client, lineage="aliquot") == family
    assert listed(client, lineage="derivative") == []
    primaries = listed(client, lineage="primary")
    assert history["first"].accession in primaries and not set(family) & set(primaries)
    response = client.get(URL, {"lineage": "cousin"})
    assert response.context["page_obj"].paginator.count == 0
    assert "lineage" in response.context["filter_form"].errors


def test_a_carried_cutoff_stops_at_the_moment_and_travels_with_the_list(client, people, history):
    client.force_login(people["manager"])
    query = {
        "event": "dispatch",
        "event_from": "2026-11-01",
        "event_to": "2026-11-30",
        "event_until": "2026-11-15T12:00:00-05:00",
    }
    # Only the dispatch recorded by the cutoff: the specimen is still listed once.
    response = client.get(URL, query)
    assert response.context["page_obj"].paginator.count == 1
    page = response.content.decode()
    assert "Events up to" in page and "2026-11-15 12:00:00 EST" in page
    toolbar = page[page.index('<form class="vr-grid-toolbar"') :]
    toolbar = toolbar[: toolbar.index("</form>")]
    assert 'name="event_until"' in toolbar  # Apply keeps it
    # Before both dispatches were recorded: nothing.
    early = {**query, "event_until": "2026-11-09T12:00:00-05:00"}
    assert client.get(URL, early).context["page_obj"].paginator.count == 0
    # The CSV download carries the cutoff.
    export = response.context["export_url"]
    assert "event_until=" in export
    rows = list(csv.reader(io.StringIO(client.get(export).content.decode())))
    assert [row[0] for row in rows[1:]] == [history["second"].accession]
    rows = list(
        csv.reader(io.StringIO(client.get(reverse("specimens:export"), early).content.decode()))
    )
    assert rows[1:] == []


def test_an_invalid_cutoff_names_itself_and_can_be_removed_alone(client, people, history):
    client.force_login(people["manager"])
    query = {"event": "dispatch", "event_from": "2026-11-01", "event_until": "yesterday"}
    response = client.get(URL, query)
    assert response.context["page_obj"].paginator.count == 0
    page = response.content.decode()
    assert "Events up to:" in page and "Remove events up to" in page
    assert "Remove the invalid limit above, or clear the filters." in page
    remove = response.context["invalid_cutoffs"][0]["remove_url"]
    assert "event_until" not in remove and "event=dispatch" in remove


def test_reversed_event_dates_and_unknown_events_are_refused(client, people, history):
    client.force_login(people["viewer"])
    response = client.get(URL, {"event_from": "2026-11-30", "event_to": "2026-11-01"})
    assert response.context["page_obj"].paginator.count == 0
    assert "The end date is before the start date." in response.content.decode()
    for kind in ("correction", "teleport"):
        response = client.get(URL, {"event": kind})
        assert response.context["page_obj"].paginator.count == 0
        assert "event" in response.context["filter_form"].errors


def test_the_event_filters_sit_under_more_filters(client, people, history):
    client.force_login(people["viewer"])
    response = client.get(URL, {"event": "register", "event_from": "2026-11-01"})
    more = [field.name for field in response.context["more"]]
    assert more[-4:] == ["lineage", "event", "event_from", "event_to"]
    assert response.context["more_open"]
    chips = {chip["label"]: chip["value"] for chip in response.context["active_filters"]}
    assert chips == {"Custody event": "Registered", "Event from": "2026-11-01"}
