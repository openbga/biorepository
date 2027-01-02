"""Specimen read-side pages: lists, records, documents, downloads and dashboard queues.

Smoke and contract tests for specimens.views; the rules themselves are tested at the service
level. All data is synthetic.
"""

import csv
import io
import re
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, strip_tags

from core.models import AuditEvent
from specimens import importing, services
from specimens.models import (
    CustodyEvent,
    ImportBatch,
    ImportCommit,
    OutputRecord,
    Participant,
    Specimen,
)
from storage import services as storage
from storage.models import Occupancy

from .conftest import catalogue, check_in, check_out, gate_revision, move_box, place, register

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def specimens(people, world):
    """One placed, one checked out, one never stored, and a pending disposal request."""
    tech = people["technician"]
    stored = register(tech, world)
    place(tech, stored, world.position("A1"))
    out = register(tech, world)
    place(tech, out, world.position("A2"))
    check_out(tech, out, tech)
    loose = register(tech, world)
    stored.refresh_from_db()
    request = services.request_disposal(
        actor=tech,
        specimen_id=stored.pk,
        expected_revision=stored.revision,
        method="Autoclave",
        destination="Biohazard waste",
        reason="Sample quality failure",
    )
    return {"stored": stored, "out": out, "loose": loose, "request": request}


@pytest.fixture
def other_storage_unit(people, world):
    return storage.create_unit(
        actor=people["manager"],
        room_id=world.unit.room_id,
        code="VP-02",
        name="Example tank 2",
        storage_class_id=world.unit.storage_class_id,
        technology=world.unit.technology,
        nominal_temperature=world.unit.nominal_temperature,
    )


def login(client, user):
    client.force_login(user)
    return client


def html(response):
    """The page's <main> only: the page-help panel elsewhere names every action by design."""
    page = response.content.decode()
    start = page.find("<main")
    return page[start : page.index("</main>", start)] if start >= 0 else page


def read_pages(world, s):
    return [
        reverse("specimens:specimen-list"),
        reverse("specimens:specimen-list") + "?status=available&sort=-registered_at",
        reverse("specimens:specimen-detail", args=[s["stored"].pk]),
        reverse("specimens:specimen-detail", args=[s["out"].pk]),
        reverse("specimens:specimen-detail", args=[s["loose"].pk]),
        reverse("specimens:disposal-list"),
        reverse("specimens:disposal-detail", args=[s["request"].pk]),
        reverse("specimens:label-preview") + f"?id={s['stored'].pk}&id={s['out'].pk}",
        reverse("specimens:label-preview"),
        reverse("specimens:participant-list"),
        reverse("specimens:collection-list"),
        reverse("specimens:specimen-type-list") + "?sort=-name",
        reverse("specimens:container-type-list"),
        reverse("specimens:unit-list"),
        reverse("specimens:identifier-kind-list"),
        reverse("dashboard"),
    ]


@pytest.mark.parametrize("who", ["viewer", "manager"])
def test_read_pages_render(client, people, world, specimens, who):
    login(client, people[who])
    for url in read_pages(world, specimens):
        response = client.get(url)
        assert response.status_code == 200, url


def test_manager_pages_render(client, people, world, specimens):
    login(client, people["manager"])
    for url in (
        reverse("specimens:import-list"),
        reverse("specimens:import-upload"),
        reverse("specimens:participant-create"),
        reverse("specimens:unit-create"),
        reverse("specimens:identifier-kind-create"),
        reverse("specimens:container-type-edit", args=[world.cryovial.pk]),
        reverse("specimens:unit-edit", args=[world.ml.pk]),
    ):
        assert client.get(url).status_code == 200, url


def test_access_is_refused_without_the_role(client, people, world, specimens):
    login(client, people["nobody"])
    for url in read_pages(world, specimens)[:-1]:
        assert client.get(url).status_code == 403, url
    login(client, people["viewer"])
    for url in (
        reverse("specimens:import-list"),
        reverse("specimens:import-upload"),
        reverse("specimens:import-template"),
        reverse("specimens:participant-create"),
        reverse("specimens:unit-edit", args=[world.ml.pk]),
    ):
        assert client.get(url).status_code == 403, url


def test_viewer_sees_no_action_controls(client, people, specimens):
    login(client, people["viewer"])
    page = html(client.get(reverse("specimens:specimen-detail", args=[specimens["stored"].pk])))
    assert "Print label" in page
    assert "Record check-out" not in page and "Request disposal" not in page
    assert "Register specimen" not in html(client.get(reverse("specimens:specimen-list")))


@pytest.mark.parametrize(
    ("started", "completed", "processing_text"),
    [
        (
            "2025-11-02T05:30:05.012345Z",
            "2025-11-02T06:30:05.012345Z",
            "2025-11-02 01:30:05.012345-04:00 to 2025-11-02 01:30:05.012345-05:00",
        ),
        ("2025-11-02T05:30:05Z", None, "2025-11-02 01:30:05-04:00 to not recorded"),
        (None, None, "Not recorded"),
    ],
)
def test_record_shows_exact_collection_and_processing_times(
    client, people, world, settings, started, completed, processing_text
):
    settings.TIME_ZONE = "America/New_York"
    collected = datetime.fromisoformat("2025-11-02T05:15:07.000009Z")
    started = datetime.fromisoformat(started) if started else None
    completed = datetime.fromisoformat(completed) if completed else None
    specimen = register(
        people["technician"],
        world,
        collected_at=collected,
        processing_started_at=started,
        processing_completed_at=completed,
    )
    login(client, people["viewer"])
    with timezone.override("UTC"):
        response = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
    assert response.status_code == 200
    facts = dict(re.findall(r"<dt>([^<]+)</dt>\s*<dd\b[^>]*>(.*?)</dd>", html(response), re.S))
    assert strip_tags(facts["Collected"]).strip() == "2025-11-02 01:15:07.000009-04:00"
    assert " ".join(strip_tags(facts["Processing"]).split()) == processing_text
    machine_times = re.findall(
        r'<data\b[^>]*\bvalue="([^"]+)"', facts["Collected"] + facts["Processing"]
    )
    assert [datetime.fromisoformat(value) for value in machine_times] == [
        value for value in (collected, started, completed) if value is not None
    ]


@pytest.mark.parametrize(
    "occurrence",
    [
        pytest.param("2025-11-02 01:30:05.012344-05:00", id="one-microsecond-apart"),
        pytest.param("2025-11-02 01:30:05.012345-04:00", id="repeated-hour"),
        pytest.param("2025-11-02 01:30:05.012345-05:00", id="same-instant"),
        pytest.param(None, id="without-registration-event"),
    ],
)
def test_registered_fact_distinguishes_occurrence_from_recording(
    client, people, world, settings, occurrence
):
    settings.TIME_ZONE = "America/New_York"
    recording = "2025-11-02 01:30:05.012345-05:00"
    recorded_at = datetime.fromisoformat(recording)
    occurred_at = datetime.fromisoformat(occurrence) if occurrence else None
    technician = people["technician"]
    when = occurred_at or recorded_at
    specimen = Specimen.objects.create(
        accession="VP-000123",
        occupancy=Occupancy.objects.create(created_by=technician, last_occurred_at=when),
        specimen_type=world.plasma,
        container_type=world.cryovial,
        unit=world.ml,
        quantity_on_hand=Decimal("1"),
        collected_at=when - timedelta(days=1),
        registered_at=recorded_at,
        registered_by=technician,
        custodian=technician,
    )
    if occurred_at:
        specimen.custody.create(
            kind=CustodyEvent.Kind.REGISTER,
            occurred_at=occurred_at,
            recorded_at=recorded_at + timedelta(microseconds=10),
            actor=technician,
            to_custodian=technician,
            reason="Synthetic registration",
        )

    login(client, people["viewer"])
    with timezone.override("UTC"):
        response = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
    assert response.status_code == 200
    facts = dict(re.findall(r"<dt>([^<]+)</dt>\s*<dd\b[^>]*>(.*?)</dd>", html(response), re.S))
    registered = facts["Registered"]
    visible = " ".join(strip_tags(registered.replace("<", " <")).split())
    expected = f"{occurrence or recording} by {technician.username}"
    instants = [when]
    if when != recorded_at:
        expected += f" Recorded {recording}"
        instants.append(recorded_at)
    assert visible == expected
    machine_values = re.findall(r'<(?:data|time)\b[^>]*\b(?:value|datetime)="([^"]+)"', registered)
    assert [datetime.fromisoformat(value) for value in machine_values] == instants


@pytest.mark.parametrize(
    "placement",
    [
        pytest.param("2025-11-02 01:30:05.012345-05:00", id="repeated-hour"),
        pytest.param("2025-11-02 01:30:06-04:00", id="same-minute-whole-second"),
    ],
)
def test_custody_occurrences_identify_the_event_to_correct(
    client, people, world, settings, placement
):
    settings.TIME_ZONE = "America/New_York"
    registration = "2025-11-02 01:30:05.012345-04:00"
    started = datetime.fromisoformat(registration)
    tech, manager = people["technician"], people["manager"]
    specimen = register(
        tech,
        world,
        collected_at=started - timedelta(days=1),
        processing_started_at=None,
        processing_completed_at=None,
        occurred_at=started,
    )
    specimen = place(
        tech, specimen, world.position("A1"), occurred_at=datetime.fromisoformat(placement)
    )
    registered = specimen.custody.get(kind=CustodyEvent.Kind.REGISTER)
    placed = specimen.custody.get(kind=CustodyEvent.Kind.PLACE)
    services.correct_custody(
        actor=manager,
        event_id=registered.pk,
        expected_revision=specimen.revision,
        values={"destination": "Example intake bench"},
        reason="Corrected the recorded destination",
    )

    login(client, manager)
    correct_url = reverse("specimens:custody-correct", args=[placed.pk])
    with timezone.override("UTC"):
        record = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
        form = client.get(correct_url)
    assert record.status_code == form.status_code == 200

    table = html(record).split('id="custody-heading"', 1)[1].split("</table>", 1)[0]
    body = table.split("<tbody>", 1)[1]
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.S)
    registered_row, placed_row, correction_row = rows
    for row, expected in ((registered_row, registration), (placed_row, placement)):
        when_cell = re.search(r"<td\b[^>]*>(.*?)</td>", row, re.S).group(1)
        assert strip_tags(when_cell).strip() == expected
        value = re.search(r'\b(?:value|datetime)="([^"]+)"', when_cell).group(1)
        assert datetime.fromisoformat(value) == datetime.fromisoformat(expected)

    timeline = html(record).split('<ol class="vr-timeline">', 1)[1].split("</ol>", 1)[0]
    items = re.findall(r'<li class="vr-history-item">(.*?)</li>', timeline, re.S)
    for event, expected in ((registered, registration), (placed, placement)):
        item = next(item for item in items if f">{event.get_kind_display()}</span>" in item)
        timestamp = re.search(
            r'<(?:data|time)\b[^>]*(?:value|datetime)="([^"]+)"[^>]*>([^<]+)', item
        )
        assert timestamp.group(2) == expected
        assert datetime.fromisoformat(timestamp.group(1)) == datetime.fromisoformat(expected)
    correction = next(item for item in items if "Custody correction of" in item)
    assert f"Custody correction of “{registered.get_kind_display()}” ({registration})" in correction

    reference = correction_row.split("</th>", 1)[0]
    assert registration in strip_tags(reference)
    link = re.search(rf'<a\b[^>]*href="{re.escape(correct_url)}"[^>]*>(.*?)</a>', placed_row, re.S)
    assert placement in strip_tags(link.group(1))

    facts = dict(re.findall(r"<dt>([^<]+)</dt>\s*<dd\b[^>]*>(.*?)</dd>", html(form), re.S))
    assert strip_tags(facts["Occurred"]).strip() == placement
    assert "occurred_at" not in form.context["form"].fields


def test_record_primary_follows_the_state(client, people, specimens):
    login(client, people["technician"])
    detail = lambda s: html(client.get(reverse("specimens:specimen-detail", args=[s.pk])))  # noqa: E731
    stored = detail(specimens["stored"])
    assert "Record check-out" in stored
    assert "A disposal request is already open." in stored  # blocked with the reason
    out = detail(specimens["out"])
    assert "Record check-in" in out
    # The header's warm cell: the time out of storage clock, running.
    assert 'class="is-warm"><span class="vr-meta-label">Out of storage</span>' in out
    assert '<span class="vr-clock" data-state="running">' in out
    assert '<span class="vr-clock"' not in stored
    assert "Place in storage" in detail(specimens["loose"])
    assert "Unknown before registration" not in stored  # baseline 0 is known


def test_disposal_detail_wording_by_role(client, people, specimens):
    url = reverse("specimens:disposal-detail", args=[specimens["request"].pk])
    login(client, people["technician"])
    page = html(client.get(url))
    assert "You requested this. Another person with disposal approval must approve it." in page
    assert "Approve disposal" not in page and "Cancel disposal request" in page
    login(client, people["approver"])
    page = html(client.get(url))
    assert "Approve disposal" in page and "Reject" in page
    assert "You requested this" not in page


def test_an_approved_request_offers_no_cancel(client, people, specimens):
    """The page agrees with the service: a decided request takes no second decision."""
    request = specimens["request"]
    stored = Specimen.objects.get(pk=specimens["stored"].pk)
    services.decide_disposal(
        actor=people["approver"],
        request_id=request.pk,
        expected_revision=stored.revision,
        decision="approve",
        reason="Checked against the closure notice",
    )
    url = reverse("specimens:disposal-detail", args=[request.pk])
    for role in ("technician", "manager"):
        page = html(login(client, people[role]).get(url))
        assert "Record disposal" in page and "Cancel disposal request" not in page
    response = client.get(
        reverse("specimens:disposal-decide", args=[request.pk]), {"decision": "cancel"}
    )
    assert "This request was already approved. Record the disposal instead." in html(response)


def test_the_record_links_to_its_temperature_excursions(client, people, specimens, settings):
    stored = specimens["stored"]
    url = reverse("specimens:specimen-detail", args=[stored.pk])
    target = reverse("equipment:excursion-list") + f"?specimen={stored.accession}"
    assert f'href="{target}"' in html(login(client, people["viewer"]).get(url))
    settings.INSTALLED_APPS = [app for app in settings.INSTALLED_APPS if app != "equipment"]
    assert "Temperature excursions" not in html(client.get(url))


def test_lookup_opens_the_record_or_returns_to_the_list(client, people, specimens):
    login(client, people["viewer"])
    accession = specimens["stored"].accession
    response = client.get(reverse("specimens:lookup"), {"q": f"  {accession.lower()} "})
    assert response.url == reverse("specimens:specimen-detail", args=[specimens["stored"].pk])
    response = client.get(reverse("specimens:lookup"), {"q": "VP-999999"}, follow=True)
    assert response.redirect_chain[-1][0].startswith(reverse("specimens:specimen-list") + "?q=")
    assert "No specimen has the ID or identifier VP-999999." in html(response)


def test_current_location_links_follow_the_specimen_between_boxes(client, people, world):
    tech = people["technician"]
    first = world.position("A1")
    second = world.position("A1", world.box2)
    specimen = register(tech, world)
    login(client, people["viewer"])
    pages = (
        reverse("specimens:specimen-list", query={"q": specimen.accession}),
        reverse("specimens:specimen-detail", args=[specimen.pk]),
    )
    map_url = reverse("storage:map", query={"item": specimen.occupancy_id})

    def assert_location(position=None):
        expected = []
        if position is not None:
            box_url = reverse("storage:box-detail", args=[position.box_id])
            expected = [f"{box_url}#position-{position.pk}"]
        for url in pages:
            page = html(client.get(url))
            links = re.findall(r'href="([^"]+#position-[^"]+)"', page)
            assert links == expected, url
            if url == pages[1]:
                assert (f'href="{map_url}#map-box"' in page) == bool(position)
        mapped = client.get(map_url)
        if position:
            assert mapped.context["mapped_position"] == position
            assert mapped.context["box"].pk == position.box_id
            assert 'aria-current="location"' in mapped.text
            assert f'data-specimen="{specimen.accession}"' in mapped.text
        else:
            assert "No current position" in mapped.text
            assert "vr-boxmap-cell" not in mapped.text

    assert_location()
    place(tech, specimen, first)
    assert_location(first)
    check_out(tech, specimen, tech)
    assert_location()
    check_in(tech, specimen, second)
    assert_location(second)


def test_unavailable_study_visit_never_widens_the_selection(client, people, specimens, monkeypatch):
    from core.lookups import LOOKUPS

    monkeypatch.delitem(LOOKUPS, "study-visits")
    client.force_login(people["viewer"])
    for query in (
        {"visit": "stale"},
        {"visit": ["stale", "other"]},
        {"visit_link": "none"},
        {"visit_study": "stale"},
    ):
        page = client.get(reverse("specimens:specimen-list"), query)
        assert not page.context["page_obj"]
        assert "Study visits are unavailable" in page.text
        assert client.get(reverse("specimens:export"), query).status_code == 302


def test_export_csv_matches_the_filters(client, people, specimens):
    login(client, people["viewer"])
    response = client.get(reverse("specimens:export"), {"checked_out": "yes"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert re.match(
        r'attachment; filename="specimens-\d{8}-\d{4}\.csv"', response["Content-Disposition"]
    )
    lines = response.content.decode().splitlines()
    assert lines[0].startswith("accession,status,")
    assert len(lines) == 2 and lines[1].startswith(specimens["out"].accession)


def csv_from_list_action(client, response, export_path):
    url = response.context["export_url"]
    assert urlsplit(url).path == export_path
    link = re.search(rf'<a\b[^>]*href="{re.escape(str(escape(url)))}"[^>]*>', html(response))
    assert link and " download" not in link[0]  # A stale selection may redirect to HTML.
    download = client.get(url)
    assert download.status_code == 200 and download["Content-Type"].startswith("text/csv")
    return list(csv.reader(io.StringIO(download.content.decode(), newline="")))


def test_location_register_and_download_follow_current_contents(client, people, world, specimens):
    tech = people["technician"]
    second = register(tech, world, position=world.position("A1", world.box2))
    tower = world.shelf1.parent
    other_rack = storage.create_node(
        actor=people["manager"],
        unit_id=world.unit.pk,
        parent_id=None,
        code=tower.code + "0",
        name="Adjacent example rack",
        kind="rack",
        slot=2,
        child_slots=0,
        box_slots=1,
    )
    login(client, people["viewer"])
    list_url = reverse("specimens:specimen-list")
    export_url = reverse("specimens:export")
    for location in (tower, world.shelf1):
        detail = client.get(reverse("storage:node-detail", args=[location.pk]))
        scoped_url = reverse("specimens:specimen-list", query={"node": location.pk})
        assert f'href="{scoped_url}">Specimens in this location</a>' in html(detail)
        page = client.get(list_url, {"node": location.pk, "sort": "-accession"})
        expected = [second.accession, specimens["stored"].accession]
        assert [s.accession for s in page.context["page_obj"]] == expected
        exported = csv_from_list_action(client, page, export_url)
        assert [row[0] for row in exported[1:]] == expected
        download = OutputRecord.objects.latest("recorded_at")
        assert download.actor == people["viewer"] and download.count == 2
        assert download.details == {"filters": {"node": str(location.pk)}, "sort": "-accession"}

    # Move the box and its occupant to a rack whose code shares the tower's prefix.
    move_box(tech, world.box2, other_rack)
    updated = client.get(list_url, {"node": tower.pk})
    assert list(updated.context["page_obj"]) == [specimens["stored"]]
    combined = client.get(list_url, {"node": tower.pk, "box": world.box2.code})
    assert not list(combined.context["page_obj"])
    assert len(csv_from_list_action(client, combined, export_url)) == 1
    assert OutputRecord.objects.latest("recorded_at").count == 0
    reached = client.get(list_url, {"node": other_rack.pk})
    assert list(reached.context["page_obj"]) == [second]


def test_location_filter_distinguishes_retired_and_invalid_locations(client, people, world):
    storage.retire_storage(
        actor=people["manager"],
        kind="node",
        object_id=world.shelf2.pk,
        expected_revision=world.shelf2.revision,
        reason="Synthetic shelf removed",
    )
    login(client, people["viewer"])
    list_url = reverse("specimens:specimen-list")
    export_url = reverse("specimens:export")
    retired = client.get(list_url, {"node": world.shelf2.pk})
    assert not retired.context["filter_form"].errors
    assert f"{world.shelf2.code} (retired)" in html(retired)
    assert len(csv_from_list_action(client, retired, export_url)) == 1
    for invalid in ("missing-rack", str(UUID(int=0))):
        page = client.get(list_url, {"node": invalid})
        assert "node" in page.context["filter_form"].errors
        assert page.context["export_url"] is None and not list(page.context["page_obj"])
        refused = client.get(export_url, {"node": invalid})
        assert refused.status_code == 302 and refused.url == f"{list_url}?node={invalid}"
    login(client, people["nobody"])
    assert client.get(export_url, {"node": world.shelf1.pk}).status_code == 403
    assert OutputRecord.objects.count() == 1


def test_storage_unit_register_and_csv_follow_current_positions(
    client, people, world, specimens, other_storage_unit
):
    tech = people["technician"]
    rack = storage.create_node(
        actor=people["manager"],
        unit_id=world.unit.pk,
        parent_id=None,
        code="R-02",
        name="Example rack 2",
        kind="rack",
        slot=2,
        child_slots=0,
        box_slots=1,
    )
    nested = register(tech, world, position=world.position("A2"), unit_id=world.ul.pk)
    second = register(tech, world, position=world.position("A1", world.box2), unit_id=world.ul.pk)
    third = register(tech, world, position=world.position("A2", world.box2))
    move_box(tech, world.box2, rack)

    login(client, people["viewer"])
    list_url = reverse("specimens:specimen-list")
    export_url = reverse("specimens:export")
    scope = {"storage_unit": world.unit.pk}
    scoped_url = reverse("specimens:specimen-list", query=scope)
    detail = client.get(reverse("storage:unit-detail", args=[world.unit.pk]))
    assert f'href="{scoped_url}">Specimens in this unit</a>' in html(detail)

    page = client.get(scoped_url)
    assert {"storage_unit", "unit"} <= {field.name for field in page.context["more"]}
    assert 'name="storage_unit"' in html(page)
    paths = {
        specimens["stored"].accession: "VP-01 / T-01 / T-01-S1 / BOX-001 / A1",
        nested.accession: "VP-01 / T-01 / T-01-S1 / BOX-001 / A2",
        second.accession: "VP-01 / R-02 / BOX-002 / A1",
        third.accession: "VP-01 / R-02 / BOX-002 / A2",
    }
    assert [specimen.accession for specimen in page.context["page_obj"]] == list(paths)
    displayed = re.findall(r"<tr>(.*?)</tr>", html(page), re.DOTALL)
    for accession, path in paths.items():
        row = next(row for row in displayed if f">{accession}</a>" in row)
        assert path in strip_tags(row)
    header, *rows = csv_from_list_action(client, page, export_url)
    assert {row[0]: row[header.index("location")] for row in rows} == paths

    combined = client.get(list_url, {**scope, "node": rack.pk, "unit": world.ul.pk})
    assert list(combined.context["page_obj"]) == [second]
    header, *rows = csv_from_list_action(client, combined, export_url)
    assert [(row[0], row[header.index("unit")]) for row in rows] == [
        (second.accession, world.ul.code)
    ]
    download = OutputRecord.objects.latest("recorded_at")
    assert download.actor == people["viewer"] and download.count == 1
    assert download.details == {
        "filters": {
            "storage_unit": str(world.unit.pk),
            "node": str(rack.pk),
            "unit": str(world.ul.pk),
        },
        "sort": "accession",
    }

    # Move the rack with its specimens to a different unit before reusing the export link.
    storage.move_container(
        actor=tech,
        kind="node",
        object_id=rack.pk,
        expected_revision=rack.revision,
        expected_gate_revision=gate_revision(),
        target_kind="unit",
        target_id=other_storage_unit.pk,
        target_slot=1,
        occurred_at=timezone.now(),
        reason="Synthetic unit transfer",
    )
    updated = client.get(scoped_url)
    assert list(updated.context["page_obj"]) == [specimens["stored"], nested]
    _, *rows = csv_from_list_action(client, page, export_url)
    assert [row[0] for row in rows] == [specimens["stored"].accession, nested.accession]


def test_storage_unit_filter_accepts_retired_units_and_refuses_invalid_ids(
    client, people, world, other_storage_unit
):
    register(people["technician"], world, position=world.position("A1"))
    storage.retire_storage(
        actor=people["manager"],
        kind="unit",
        object_id=other_storage_unit.pk,
        expected_revision=other_storage_unit.revision,
        reason="Synthetic unit removed",
    )
    login(client, people["viewer"])
    list_url = reverse("specimens:specimen-list")
    export_url = reverse("specimens:export")
    retired = client.get(list_url, {"storage_unit": other_storage_unit.pk})
    assert not retired.context["filter_form"].errors
    assert not list(retired.context["page_obj"])
    assert len(csv_from_list_action(client, retired, export_url)) == 1
    for invalid in ("missing-unit", str(UUID(int=0))):
        page = client.get(list_url, {"storage_unit": invalid})
        assert "storage_unit" in page.context["filter_form"].errors
        assert page.context["export_url"] is None and not list(page.context["page_obj"])
        refused = client.get(export_url, {"storage_unit": invalid})
        assert refused.status_code == 302 and refused.url == f"{list_url}?storage_unit={invalid}"
    assert OutputRecord.objects.count() == 1


@pytest.mark.parametrize(
    "kind", ["specimen", "participant", "collection", "specimen_type", "container_type", "unit"]
)
def test_csv_action_distinguishes_empty_and_invalid_selections(client, people, kind):
    login(client, people["viewer"])
    url = reverse(f"specimens:{kind.replace('_', '-')}-list")
    if kind == "specimen":
        export_path = reverse("specimens:export")
        invalid = {"status": "unknown"}
        heading = "accession"
    else:
        export_path = reverse("specimens:catalogue-export", args=[kind])
        invalid = {"active": "unknown"}
        heading = "code"

    error_page = client.get(url, invalid)
    assert "These filters cannot be applied" in html(error_page)
    assert "Export CSV" not in html(error_page) and "row limit" not in html(error_page)
    direct = client.get(export_path, invalid)
    assert direct.status_code == 302
    target = urlsplit(direct.url)
    assert target.path == url and parse_qs(target.query) == {k: [v] for k, v in invalid.items()}
    empty_page = client.get(url, {"q": "NO-SYNTHETIC-MATCH"})
    header, *rows = csv_from_list_action(client, empty_page, export_path)
    assert header[0] == heading and rows == []


def test_refused_catalogue_export_returns_to_a_usable_page(client, people):
    login(client, people["viewer"])
    response = client.get(
        reverse("specimens:catalogue-export", args=["collection"]),
        {"q": "EXAMPLE", "sort": "-code", "per_page": 7, "page": 2},
        follow=True,
    )
    register = reverse("specimens:collection-list", query={"q": "EXAMPLE", "sort": "-code"})
    assert response.redirect_chain == [(register, 302)] and response.status_code == 200
    assert any("Correct them, then export" in str(m) for m in get_messages(response.wsgi_request))


@pytest.mark.parametrize("kind", ["specimen", "participant"])
def test_csv_action_uses_all_matching_pages_at_the_limit(client, people, world, monkeypatch, kind):
    monkeypatch.setattr("specimens.exports.MAX_ROWS", 26)
    login(client, people["viewer"])
    url = reverse(f"specimens:{kind}-list")
    if kind == "specimen":
        technician = people["technician"]
        matches = [register(technician, world).accession for _ in range(26)]
        register(technician, world, specimen_type_id=world.serum.pk)
        params = {
            "type": str(world.plasma.pk),
            "participant": world.participant.code,
            "sort": "-accession",
        }
        export_path = reverse("specimens:export")
    else:
        # The world fixture also contains an unrelated participant.
        matches = [f"P-EXAMPLE-{i:03d}" for i in range(26)]
        for code in matches:
            catalogue(people["manager"], "participant", code=code)
        params = {"q": "P-EXAMPLE", "sort": "-code"}
        export_path = reverse("specimens:catalogue-export", args=[kind])

    oversized = client.get(url, {"page": 2, "per_page": 25})
    assert oversized.context["page_obj"].paginator.count == 27
    assert "The row limit is 26." in html(oversized)
    assert "Export CSV" not in html(oversized)

    narrowed = client.get(url, {**params, "page": 2, "per_page": 25, "unrelated": "unused"})
    assert narrowed.context["page_obj"].number == 2 and len(narrowed.context["page_obj"]) == 1
    _, *rows = csv_from_list_action(client, narrowed, export_path)
    assert [row[0] for row in rows] == sorted(matches, reverse=True)
    download_url = narrowed.context["export_url"]
    selection = {k: [v] for k, v in params.items()}
    assert parse_qs(urlsplit(download_url).query) == selection

    if kind == "specimen":
        register(people["technician"], world)
    else:
        catalogue(people["manager"], "participant", code="P-EXAMPLE-026")
    refused = client.get(download_url)
    assert refused.status_code == 302
    target = urlsplit(refused.url)
    assert target.path == url and parse_qs(target.query) == selection
    returned = client.get(refused.url)
    assert "The row limit is 26." in html(returned) and "Export CSV" not in html(returned)
    assert list(OutputRecord.objects.values_list("count", flat=True)) == [26]


def test_list_filters_sort_and_invalid_filter(client, people, specimens):
    login(client, people["viewer"])
    url = reverse("specimens:specimen-list")
    response = client.get(url, {"placed": "yes", "sort": "-accession"})
    rows = list(response.context["page_obj"])
    assert [r.accession for r in rows] == [specimens["stored"].accession]
    response = client.get(url, {"sort": "-accession"})
    accessions = [r.accession for r in response.context["page_obj"]]
    assert accessions == sorted(accessions, reverse=True) and len(accessions) == 3
    response = client.get(url, {"participant": "P-404404"})
    assert response.context["page_obj"].paginator.count == 0
    assert "These filters cannot be applied" in html(response)
    assert client.get(url, {"per_page": "7"}).status_code == 400


def test_disposal_list_filters(client, people, specimens):
    url = reverse("specimens:disposal-list")
    login(client, people["approver"])
    response = client.get(url, {"awaiting_me": "on"})
    assert response.context["page_obj"].paginator.count == 1
    login(client, people["technician"])
    response = client.get(url, {"mine": "on", "state": "pending"})
    assert response.context["page_obj"].paginator.count == 1
    assert client.get(url, {"state": "nonsense"}).context["page_obj"].paginator.count == 0


def test_import_upload_validate_and_commit(client, people, world):
    login(client, people["technician"])
    template = client.get(reverse("specimens:import-template"))
    assert template["Content-Type"].startswith("text/csv")
    content = (
        ",".join(importing.COLUMNS)
        + "\nR1,PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,BOX-001,C3,\n"
    ).encode()
    response = client.post(
        reverse("specimens:import-upload"),
        {"file": SimpleUploadedFile("shipment.csv", content, content_type="text/csv")},
    )
    batch = ImportBatch.objects.get()
    assert response.url == reverse("specimens:import-detail", args=[batch.pk])
    page = html(client.get(response.url))
    assert "Register 1 specimen" in page and "BOX-001 C3" in page
    assert ">File line</th>" in page
    # Catalogue entries show their names, with the code after.
    assert '<span class="vr-muted vr-id">PLASMA</span>' in page
    assert '<span class="vr-muted vr-id">CRYOVIAL-2ML</span>' in page
    assert '<span class="vr-muted vr-id">DEMO</span>' in page
    preview_url = reverse("specimens:import-label-preview", args=[batch.pk, 1])
    assert f'href="{preview_url}"' not in page
    assert client.get(preview_url).status_code == 404
    assert client.get(reverse("specimens:import-label-pdf", args=[batch.pk, 1])).status_code == 404

    response = client.post(
        reverse("specimens:import-commit", args=[batch.pk]),
        {"reason": "Shipment 7", "expected_sha256": batch.sha256},
        follow=True,
    )
    assert "Registered 1 specimen." in html(response)
    assert ">File line</th>" in html(response)
    assert Specimen.objects.count() == 1
    assert "Print labels" in html(response)
    assert f'href="{preview_url}"' in html(response)
    assert f"Barcode for {Specimen.objects.get().accession}" in html(client.get(preview_url))
    assert client.get(reverse("specimens:import-list")).context["page_obj"].paginator.count == 1


def test_import_preview_shows_exact_collection_and_processing_times(client, people, world):
    login(client, people["technician"])
    content = (
        ",".join(importing.COLUMNS) + "\nFULL,PLASMA,CRYOVIAL-2ML,1,mL,2025-11-02T05:15:07Z,"
        "2025-11-02T05:30:05.012345Z,2025-11-02T06:30:05.012345Z,,,,,\n"
        "START,PLASMA,CRYOVIAL-2ML,1,mL,2025-11-02T09:00:00Z,2025-11-02T09:15:00Z,,,,,,\n"
        "NONE,PLASMA,CRYOVIAL-2ML,1,mL,2025-11-02T13:00:00Z,,,,,,,\n"
    ).encode()
    uploaded = client.post(
        reverse("specimens:import-upload"),
        {"file": SimpleUploadedFile("times.csv", content, content_type="text/csv")},
    )
    with timezone.override("America/New_York"):
        page = html(client.get(uploaded.url))
    assert "Register 3 specimens" in page
    preview = " ".join(strip_tags(page.replace("><", "> <")).split())
    # The two processing times on the first row share a wall time across the autumn clock change.
    for expected in (
        (
            "2025-11-02 01:15:07-04:00",
            "2025-11-02 01:30:05.012345-04:00",
            "2025-11-02 01:30:05.012345-05:00",
        ),
        ("2025-11-02 04:00:00-05:00", "2025-11-02 04:15:00-05:00", None),
        ("2025-11-02 08:00:00-05:00", None, None),
    ):
        assert " ".join(value or "—" for value in expected) in preview


def test_import_preview_keeps_errors_visible_at_the_calendar_boundary(client, people, world):
    login(client, people["technician"])
    content = (
        ",".join(importing.COLUMNS)
        + "\nEARLY,PLASMA,CRYOVIAL-2ML,1,mL,2025-01-01T09:00:00Z,0001-01-01T00:00:00Z,,,,,,\n"
    ).encode()
    uploaded = client.post(
        reverse("specimens:import-upload"),
        {"file": SimpleUploadedFile("invalid-time.csv", content, content_type="text/csv")},
    )
    with timezone.override("America/New_York"):
        page = html(client.get(uploaded.url))
    assert "Processing cannot start before collection." in page
    assert "0001-01-01 00:00:00+00:00" in page


def test_width_errors_identify_the_source_when_there_are_no_preview_rows(client, people):
    tech = people["technician"]
    login(client, tech)
    body = (",".join(importing.COLUMNS) + '\n"First\nrow",x\nNext,y').encode()
    batch = importing.validate_import(actor=tech, csv_bytes=body)
    assert batch.row_count == 0
    page = html(client.get(reverse("specimens:import-detail", args=[batch.pk])))
    assert "File line 4 has 2 cells" in page

    # Version 1 kept the messages it produced, even for files with no normalized rows.
    legacy = ImportBatch.objects.create(
        actor=tech,
        sha256=batch.sha256,
        expires_at=batch.expires_at,
        errors=[
            {
                "line": None,
                "row_key": "",
                "column": "",
                "message": f"Line {n} has 2 cells; the header has 13.",
            }
            for n in (2, 3)
        ],
    )
    page = html(client.get(reverse("specimens:import-detail", args=[legacy.pk])))
    assert "Line 3 has 2 cells" in page
    assert "Line numbers in these messages count CSV records" in page


def test_import_upload_rejects_a_bad_file(client, people, world):
    login(client, people["technician"])
    response = client.post(
        reverse("specimens:import-upload"),
        {"file": SimpleUploadedFile("notes.txt", b"hello", content_type="text/plain")},
    )
    assert response.status_code == 422 and not ImportBatch.objects.exists()


def test_label_preview_shows_barcodes(client, people, specimens):
    login(client, people["viewer"])
    stored = specimens["stored"]
    page = html(client.get(reverse("specimens:label-preview"), {"id": [stored.pk, stored.pk]}))
    assert page.count("<svg") >= 2 and "Download PDF" in page
    page = html(client.get(reverse("specimens:label-preview"), {"id": "not-a-uuid"}))
    assert "No labels to preview" in page and "Download PDF" not in page


def legacy_committed_import(actor, world, count):
    """Build the persisted shape of a legacy import with a recorded order unlike accession order."""
    recorded_at = timezone.now() - timedelta(days=3)
    occupancies = Occupancy.objects.bulk_create(
        Occupancy(created_by=actor, last_occurred_at=recorded_at) for _ in range(count)
    )
    specimens = Specimen.objects.bulk_create(
        Specimen(
            occupancy=occupancy,
            accession=f"VP-{number:06d}",
            specimen_type=world.plasma,
            container_type=world.cryovial,
            unit=world.ml,
            collected_at=recorded_at,
            registered_by=actor,
            registered_at=recorded_at,
            custodian=actor,
            quantity_on_hand=Decimal("1"),
        )
        for number, occupancy in enumerate(occupancies, start=1)
    )[::-1]
    batch = ImportBatch.objects.create(
        actor=actor,
        recorded_at=recorded_at,
        expires_at=recorded_at + timedelta(days=1),
        filename="legacy-import.csv",
        sha256="0" * 64,
        row_count=count,
        # Blank CSV records can leave gaps in the saved line numbers.
        normalized_rows=[{"line": n * 2, "row_key": f"Source-{n}"} for n in range(1, count + 1)],
    )
    ImportCommit.objects.create(
        batch=batch,
        actor=actor,
        recorded_at=recorded_at,
        reason="Registered synthetic import",
        specimen_ids=[str(s.pk) for s in specimens],
    )
    return batch, specimens


def test_committed_import_matches_source_rows_to_linked_specimens(client, people, world):
    batch, specimens = legacy_committed_import(people["technician"], world, 2)
    login(client, people["technician2"])
    page = html(client.get(reverse("specimens:import-detail", args=[batch.pk])))
    table = page.split('id="created-heading"', 1)[1].split("</table>", 1)[0]
    assert ">CSV record</th>" in table
    rows = re.findall(r"<tr>(.*?)</tr>", table.split("<tbody>", 1)[1], re.S)
    for row, specimen, source in zip(rows, specimens, batch.normalized_rows, strict=True):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
        assert [strip_tags(cell).strip() for cell in cells[:2]] == [
            source["row_key"],
            str(source["line"]),
        ]
        url = reverse("specimens:specimen-detail", args=[specimen.pk])
        assert f'href="{url}">{specimen.accession}</a>' in row


def test_import_label_groups_cover_the_committed_rows_in_order(client, people, world):
    batch, specimens = legacy_committed_import(people["technician"], world, 202)
    login(client, people["technician2"])
    detail_url = reverse("specimens:import-detail", args=[batch.pk])
    detail = html(client.get(detail_url))

    for group, expected, row_range in (
        (1, specimens[:200], "1–200"),
        (2, specimens[200:], "201–202"),
    ):
        args = [batch.pk, group]
        preview_url = reverse("specimens:import-label-preview", args=args)
        pdf_url = reverse("specimens:import-label-pdf", args=args)
        assert f'href="{preview_url}"' in detail
        assert row_range in detail

        preview = client.get(preview_url, {"id": specimens[100].pk})
        assert preview.status_code == 200
        page = html(preview)
        assert re.findall(r'aria-label="Barcode for (VP-\d+)"', page) == [
            s.accession for s in expected
        ]
        assert f'href="{pdf_url}?symbology=code128"' in page
        assert f'href="{detail_url}"' in page

    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.LABELS).exists()


def test_import_label_routes_require_import_access_and_an_existing_group(client, people, world):
    batch, _ = legacy_committed_import(people["technician"], world, 2)
    routes = ("specimens:import-label-preview", "specimens:import-label-pdf")
    for route in routes:
        assert client.get(reverse(route, args=[batch.pk, 1])).status_code == 302

    login(client, people["viewer"])
    for route in routes:
        assert client.get(reverse(route, args=[batch.pk, 1])).status_code == 403

    login(client, people["manager"])
    for route in routes:
        for group in (0, 2):
            assert client.get(reverse(route, args=[batch.pk, group])).status_code == 404
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.LABELS).exists()


def test_import_group_pdf_records_the_exact_labels_and_actor(client, people, world):
    from .test_outputs import weasyprint_or_skip

    weasyprint_or_skip()
    batch, specimens = legacy_committed_import(people["technician"], world, 202)
    manager = people["manager"]
    login(client, manager)
    pdf_url = reverse("specimens:import-label-pdf", args=[batch.pk, 2])
    preview_url = reverse("specimens:import-label-preview", args=[batch.pk, 2])
    preview = client.get(preview_url, {"symbology": "datamatrix"})
    assert preview.context["pdf_url"] == f"{pdf_url}?symbology=datamatrix"
    response = client.get(f"{preview.context['pdf_url']}&id={specimens[0].pk}")

    assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].startswith('inline; filename="labels-')
    assert response["Cache-Control"] == "no-store"
    accessions = [s.accession for s in specimens[200:]]
    output = OutputRecord.objects.get(kind=OutputRecord.Kind.LABELS)
    assert output.actor == manager and output.count == 2
    assert output.details["accessions"] == accessions
    audit = AuditEvent.objects.get(action="specimens.labels_printed")
    assert audit.actor == manager and audit.object_id == str(output.pk)
    assert audit.after["count"] == 2 and audit.after["accessions"] == accessions
    assert output.details["symbology"] == audit.after["symbology"] == "datamatrix"


def test_import_group_pdf_error_returns_to_its_preview(client, people, world, settings):
    batch, _ = legacy_committed_import(people["technician"], world, 202)
    settings.SPECIMEN_LABEL_STOCK = {"width_mm": "20"}
    login(client, people["technician"])
    preview_url = reverse("specimens:import-label-preview", args=[batch.pk, 2])
    pdf_url = reverse("specimens:import-label-pdf", args=[batch.pk, 2])
    response = client.get(pdf_url, follow=True)

    assert response.redirect_chain == [(preview_url, 302)]
    assert response.status_code == 200
    assert any("does not fit" in str(message) for message in get_messages(response.wsgi_request))
    assert f'href="{pdf_url}"' not in html(response)
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.LABELS).exists()


def test_catalogue_create_and_edit(client, people, world):
    login(client, people["manager"])
    response = client.post(reverse("specimens:participant-create"), {"code": "p-000777"})
    assert response.url == reverse("specimens:participant-list")
    participant = Participant.objects.get(code="P-000777")
    url = reverse("specimens:participant-edit", args=[participant.pk])
    response = client.post(url, {"code": "P-000778", "expected_revision": 1, "is_active": "on"})
    assert response.status_code == 422  # a reason is required when editing
    response = client.post(
        url,
        {"code": "P-000778", "expected_revision": 1, "is_active": "on", "reason": "Typo"},
    )
    assert response.status_code == 302
    participant.refresh_from_db()
    assert participant.code == "P-000778"
    page = html(client.get(reverse("specimens:unit-edit", args=[world.ml.pk])))
    assert "In use: its code, dimension and fractional can no longer change." in page
    export = client.get(reverse("specimens:catalogue-export", args=["participant"]))
    assert export["Content-Type"].startswith("text/csv")


@pytest.mark.parametrize(
    ("route", "kind", "world_attr"),
    [
        ("participant", "participant", "participant"),
        ("collection", "collection", "collection"),
        ("specimen-type", "specimen_type", "plasma"),
        ("container-type", "container_type", "cryovial"),
        ("unit", "unit", "ml"),
    ],
)
def test_catalogue_edit_links_to_its_history(client, people, world, route, kind, world_attr):
    record = getattr(world, world_attr)
    edit = reverse(f"specimens:{route}-edit", args=[record.pk])
    history = reverse("specimens:catalogue-history", kwargs={"kind": kind, "pk": record.pk})
    login(client, people["manager"])

    for headers in ({}, {"X-VR-Form": "1"}):
        response = client.get(edit, headers=headers)
        assert response.status_code == 200
        assert f'href="{history}"' in html(response)

    response = client.get(history)
    assert response.status_code == 200
    page = html(response)
    assert f'href="{edit}"' in page
    assert "Initial definition" in page
    assert "?history_page=" not in page


def test_catalogue_history_shows_all_changes_in_stable_order(client, people, world, monkeypatch):
    record = world.participant
    history = reverse(
        "specimens:catalogue-history", kwargs={"kind": "participant", "pk": record.pk}
    )
    login(client, people["manager"])

    def change(number, **overrides):
        values = {
            "id": UUID(int=number),
            "actor": people["manager"],
            "action": "specimens.participant_updated",
            "object_type": record._meta.label_lower,
            "object_id": str(record.pk),
            "reason": f"Synthetic participant change {number:02d}",
        }
        return AuditEvent(**(values | overrides))

    timestamp = timezone.now()
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        AuditEvent.objects.bulk_create(
            [
                *(change(n) for n in [*range(2, 51, 2), *range(49, 0, -2)]),
                change(52, object_id=str(UUID(int=0))),
                change(53, object_type="specimens.collection"),
            ]
        )
        clock.setattr(timezone, "now", lambda: timestamp + timedelta(seconds=1))
        change(51, id=UUID(int=0)).save()

    reasons = re.compile(r"Synthetic participant change (\d{2})")
    first = html(client.get(history))
    assert reasons.findall(first) == [f"{n:02d}" for n in range(2, 52)]
    assert 'aria-labelledby="history-heading" open>' in first
    assert "Initial definition" not in first
    older_link = "?history_page=2#history-heading"
    assert f'href="{older_link}"' in first
    older = html(client.get(history + older_link))
    assert 'id="history-heading"' in older
    assert reasons.findall(older) == ["01"]
    assert "Initial definition" in older
    assert 'href="?history_page=1#history-heading"' in older
    assert 'name="per_page"' not in older


def test_catalogue_history_is_read_only_and_manager_only(client, people):
    participant = Participant.objects.create(code="P-EXAMPLE-HISTORY", created_by=people["manager"])
    history = reverse(
        "specimens:catalogue-history", kwargs={"kind": "participant", "pk": participant.pk}
    )
    login(client, people["manager"])
    response = client.get(history)
    assert response.status_code == 200
    assert "No recorded changes yet" in html(response)
    assert client.post(history).status_code == 405
    for kind, pk in (("unknown", participant.pk), ("participant", UUID(int=0))):
        missing = reverse("specimens:catalogue-history", kwargs={"kind": kind, "pk": pk})
        assert client.get(missing).status_code == 404
    create = client.get(reverse("specimens:participant-create"))
    assert "Change history" not in html(create)

    for role in ("viewer", "technician"):
        login(client, people[role])
        assert client.get(history, {"history_page": 2}).status_code == 403


def test_dashboard_queue_counts_equal_list_counts(client, people, specimens):
    for who in ("approver", "technician", "viewer"):
        login(client, people[who])
        page = client.get(reverse("dashboard"))
        queues = {q["key"]: q for q in page.context["queues"] if q["url"].startswith("/specimens/")}
        for queue in queues.values():
            response = client.get(queue["url"])
            assert response.context["page_obj"].paginator.count == queue["count"], queue["label"]
        assert queues["checked_out"]["count"] == 1
        assert ("disposal_awaiting" in queues) == (who == "approver")
        if who == "approver":
            assert queues["disposal_awaiting"]["count"] == 1
        if who == "viewer":
            assert queues["disposal_pending"]["count"] == 1
        else:
            assert queues["unstored"]["count"] == 1
            assert specimens["stored"].accession in html(page)  # recently stored at the bench


def test_label_pdf_download(client, people, specimens):
    from .test_outputs import weasyprint_or_skip

    weasyprint_or_skip()
    login(client, people["viewer"])
    response = client.get(reverse("specimens:label-pdf"), {"id": specimens["stored"].pk})
    assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert response["Content-Disposition"].startswith('inline; filename="labels-')
    response = client.get(reverse("specimens:label-pdf"))
    assert response.url == reverse("specimens:label-preview")


def test_specimen_label_symbol_defaults_to_setting_and_can_be_overridden(
    client, people, specimens, settings
):
    login(client, people["viewer"])
    url = reverse("specimens:label-preview")
    selection = {"id": [specimens["out"].pk, specimens["stored"].pk]}
    default = client.get(url, selection)
    assert 'aria-current="page">Code 128</a>' in default.text
    assert default.context["pdf_url"].endswith("&symbology=code128")
    settings.LABEL_SYMBOLOGY = "datamatrix"
    alternate = client.get(url, selection)
    assert 'aria-current="page">Data Matrix</a>' in alternate.text
    assert alternate.context["pdf_url"].endswith("&symbology=datamatrix")
    assert [str(item["specimen"].pk) for item in alternate.context["items"]] == [
        str(pk) for pk in selection["id"]
    ]
    override = client.get(alternate.context["symbol_options"][0]["url"])
    assert override.context["pdf_url"] == default.context["pdf_url"]


@pytest.mark.parametrize("symbology", ["unknown", ["code128", "datamatrix"]])
def test_invalid_label_symbol_does_not_print(client, people, specimens, symbology):
    login(client, people["viewer"])
    url = reverse("specimens:label-pdf")
    result = client.get(url, {"id": specimens["stored"].pk, "symbology": symbology}, follow=True)
    assert "Choose one label symbol" in html(result)
    assert not result.context["printable"]
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.LABELS).exists()


def test_data_matrix_label_requests_keep_the_batch_limit(client, people, specimens):
    login(client, people["viewer"])
    url = reverse("specimens:label-preview")
    data = {"id": [specimens["stored"].pk] * 200, "symbology": "datamatrix"}
    assert client.get(url, data).context["printable"]
    data["id"].append(specimens["stored"].pk)
    refused = client.get(reverse("specimens:label-pdf"), data, follow=True)
    assert "Print at most 200 labels" in html(refused)
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.LABELS).exists()


def test_record_path_bar_names_the_position_or_the_one_it_left(client, people, specimens):
    login(client, people["viewer"])
    url = lambda s: reverse("specimens:specimen-detail", args=[s.pk])  # noqa: E731
    stored = client.get(url(specimens["stored"])).context
    levels = stored["storage_path"]
    assert [level["kind"] for level in levels][:2] == ["Site", "Room"]
    assert levels[-1]["kind"] == "Position" and levels[-1]["code"] == "A1"
    assert levels[-1]["here"] and not levels[-1]["url"]
    assert any(level.get("cold") and level["temp"].endswith("°C") for level in levels)
    assert stored["out_of_storage"] is None
    out = client.get(url(specimens["out"])).context
    assert out["storage_path"][-1]["code"] == "A2" and out["storage_path"][-1]["freed"]
    assert not out["storage_path"][-1]["here"]
    assert out["out_of_storage"]["duration"]
    assert client.get(url(specimens["loose"])).context["storage_path"] == []
    page = client.get(url(specimens["out"])).content.decode()
    assert 'class="vr-pathbar"' in page and "free while out" in page
