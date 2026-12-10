"""Equipment pages: each page renders for the roles it is meant for and refuses the others, the
forms post through the services, attachments download safely, and the readings CSV is exact."""

import csv
import io
import re
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from core.models import AuditEvent
from equipment import exports, services
from equipment.models import (
    Equipment,
    Excursion,
    LN2Entry,
    ReadingImport,
    ServiceEvent,
    TemperatureReading,
)
from storage import services as storage

from .conftest import ago, csv_file, place, register, register_equipment

pytestmark = pytest.mark.django_db
PDF = b"%PDF-1.4\n% synthetic test certificate\n%%EOF\n"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M:%S")


def login(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def records(people, tank, monitor, dewar):
    """One of each record, recorded by the technician."""
    tech = people["technician"]
    service = services.record_service_event(
        actor=tech,
        equipment_id=tank.pk,
        kind="calibration",
        performed_on=timezone.localdate(),
        performed_by=tech,
        outcome="acceptable",
        next_due_on=timezone.localdate(),
        attachment=SimpleUploadedFile("cert.pdf", PDF, "application/pdf"),
    )
    ln2 = services.record_ln2(
        actor=tech, equipment_id=tank.pk, kind="level", occurred_at=ago(60), level=Decimal("30")
    )
    reading = services.record_reading(
        actor=tech, equipment_id=tank.pk, measured_at=ago(50), value=Decimal("-140.25")
    )
    batch = services.validate_reading_import(
        actor=tech,
        file=csv_file(f"measured_at,temperature_c\n{when(ago(40))},-190.00\n"),
        equipment_id=tank.pk,
    )
    excursion = services.open_excursion(
        actor=tech, equipment_id=tank.pk, started_at=ago(55), detection="reading"
    )
    return {
        "service": service,
        "ln2": ln2,
        "reading": reading,
        "batch": batch,
        "excursion": excursion,
    }


def read_pages(tank, records):
    return [
        reverse("equipment:equipment-list"),
        reverse("equipment:equipment-detail", args=[tank.pk]),
        reverse("equipment:due-list"),
        reverse("equipment:ln2-list"),
        reverse("equipment:reading-list"),
        reverse("equipment:import-list"),
        reverse("equipment:import-detail", args=[records["batch"].pk]),
        reverse("equipment:excursion-list"),
        reverse("equipment:excursion-detail", args=[records["excursion"].pk]),
    ]


def test_read_pages_render_for_a_viewer_and_refuse_someone_without_a_role(
    client, people, tank, records
):
    login(client, people["viewer"])
    for url in read_pages(tank, records):
        response = client.get(url)
        assert response.status_code == 200, url
        service = reverse("equipment:service-create", args=[tank.pk]).encode()
        assert b'href="' + service not in response.content, url
    login(client, people["nobody"])
    for url in read_pages(tank, records):
        assert client.get(url).status_code == 403, url


def test_operator_forms_render_for_a_technician_and_refuse_a_viewer(client, people, tank, records):
    excursion = records["excursion"]
    urls = [
        reverse("equipment:service-create", args=[tank.pk]) + "?kind=maintenance",
        reverse("equipment:service-correct", args=[records["service"].pk]),
        reverse("equipment:ln2-create") + f"?equipment={tank.pk}&kind=fill",
        reverse("equipment:ln2-correct", args=[records["ln2"].pk]),
        reverse("equipment:reading-create") + f"?equipment={tank.pk}",
        reverse("equipment:reading-correct", args=[records["reading"].pk]),
        reverse("equipment:import-upload"),
        reverse("equipment:excursion-create") + f"?equipment={tank.pk}",
        reverse("equipment:excursion-edit", args=[excursion.pk]),
        reverse("equipment:excursion-submit", args=[excursion.pk]),
        reverse("equipment:excursion-note", args=[excursion.pk]),
    ]
    login(client, people["technician"])
    for url in urls:
        assert client.get(url).status_code == 200, url
    login(client, people["viewer"])
    for url in urls:
        assert client.get(url).status_code == 403, url


def test_manager_forms_refuse_a_technician(client, people, tank, records):
    excursion = records["excursion"]
    urls = [
        reverse("equipment:equipment-create"),
        reverse("equipment:equipment-edit", args=[tank.pk]),
        reverse("equipment:status-change", args=[tank.pk]),
        reverse("equipment:excursion-review", args=[excursion.pk]),
        reverse("equipment:excursion-reopen", args=[excursion.pk]),
    ]
    login(client, people["manager"])
    for url in urls:
        assert client.get(url).status_code == 200, url
    login(client, people["technician"])
    for url in urls:
        assert client.get(url).status_code == 403, url
    page = client.get(reverse("equipment:equipment-detail", args=[tank.pk])).content.decode()
    service = reverse("equipment:service-create", args=[tank.pk])
    status = reverse("equipment:status-change", args=[tank.pk])
    assert f'href="{service}' in page and f'href="{status}' not in page


def test_manager_registers_and_edits_equipment_with_a_reason(client, people, world):
    login(client, people["manager"])
    response = client.post(
        reverse("equipment:equipment-create"),
        {"code": "frz-02", "name": "Freezer 2", "kind": "freezer", "upper_limit": "-70.00"},
    )
    equipment = Equipment.objects.get(code="FRZ-02")
    assert response.status_code == 302
    assert response["Location"] == reverse("equipment:equipment-detail", args=[equipment.pk])
    assert equipment.upper_limit == Decimal("-70.00") and equipment.lower_limit is None

    edit = reverse("equipment:equipment-edit", args=[equipment.pk])
    values = {"code": "FRZ-02", "name": "Freezer 2", "kind": "freezer", "upper_limit": "-75.50"}
    missing = client.post(edit, {**values, "expected_revision": 1})
    assert missing.status_code == 422 and "reason" in missing.context["form"].errors
    saved = client.post(edit, {**values, "expected_revision": 1, "reason": "Limit revised"})
    assert saved.status_code == 302
    equipment.refresh_from_db()
    assert equipment.upper_limit == Decimal("-75.50") and equipment.revision == 2
    stale = client.post(
        edit, {**values, "name": "Freezer B", "expected_revision": 1, "reason": "x"}
    )
    assert stale.status_code == 422
    assert "changed since you opened it" in stale.content.decode()
    assert 'name="expected_revision" value="2"' in stale.content.decode()


def test_status_change_records_the_effective_time_and_reason(client, people, tank):
    login(client, people["manager"])
    response = client.post(
        reverse("equipment:status-change", args=[tank.pk]),
        {
            "status": "out_of_service",
            "occurred_at": when(ago(5)),
            "reason": "Lid seal replaced",
            "expected_revision": tank.revision,
        },
    )
    assert response.status_code == 302
    tank.refresh_from_db()
    assert tank.status == "out_of_service"
    page = client.get(reverse("equipment:equipment-detail", args=[tank.pk])).content.decode()
    assert "Lid seal replaced" in page


def test_technician_records_ln2_entries_and_the_log_shows_the_change(client, people, tank, dewar):
    login(client, people["technician"])
    create = reverse("equipment:ln2-create")
    level = client.post(
        create + "?kind=level",
        {"equipment": tank.pk, "kind": "level", "occurred_at": when(ago(30)), "level": "31.50"},
    )
    assert level.status_code == 302
    assert level["Location"] == reverse("equipment:ln2-list") + f"?equipment={tank.pk}"
    fill = client.post(
        create,
        {
            "equipment": tank.pk,
            "kind": "fill",
            "occurred_at": when(ago(20)),
            "level_before": "18.00",
            "level": "42.00",
            "amount_added": "120",
            "amount_unit": "L",
            "supply": dewar.pk,
        },
    )
    assert fill.status_code == 302
    assert LN2Entry.objects.get(kind="fill").level_unit == "cm"  # the vessel's unit
    page = client.get(reverse("equipment:ln2-list") + "?kind=fill").content.decode()
    assert "-13.50 cm" in page and "DEWAR-01" in page
    # A filter on the kind of entry does not change the change since the previous entry.
    level_form = client.get(create + f"?equipment={tank.pk}").content.decode()
    assert 'name="amount_added"' not in level_form and 'name="level"' in level_form


def test_readings_are_recorded_and_corrected_by_their_recorder_or_a_manager(client, people, tank):
    login(client, people["technician"])
    response = client.post(
        reverse("equipment:reading-create"),
        {"equipment": tank.pk, "measured_at": when(ago(10)), "value": "-140.25"},
    )
    assert response.status_code == 302
    reading = TemperatureReading.objects.get()
    assert reading.upper_limit == Decimal("-150.00")
    uncovered = client.get(reverse("equipment:reading-list") + "?outside=uncovered")
    assert uncovered.context["page_obj"].paginator.count == 1

    correct = reverse("equipment:reading-correct", args=[reading.pk])
    login(client, people["technician2"])
    assert client.get(correct).status_code == 403
    login(client, people["technician"])
    done = client.post(
        correct,
        {"measured_at": when(reading.measured_at), "value": "-185.25", "reason": "Misread"},
    )
    assert done.status_code == 302
    assert TemperatureReading.objects.get(corrects=reading).value == Decimal("-185.25")
    again = client.get(correct)
    assert "already corrected" in again.content.decode()


def test_note_only_correction_preserves_the_exact_imported_measurement(
    client, people, tank, settings
):
    settings.TIME_ZONE = "America/New_York"
    measured_at = "2024-02-12T12:15:28.123456+00:00"
    technician = people["technician"]
    batch = services.validate_reading_import(
        actor=technician,
        file=csv_file(f"measured_at,temperature_c,note\n{measured_at},-181.25,Logger A\n"),
        equipment_id=tank.pk,
    )
    services.commit_reading_import(actor=technician, batch_id=batch.pk, reason="Logger download")
    original = batch.readings.get()
    moment = datetime.fromisoformat(measured_at)
    assert original.measured_at == moment

    login(client, technician)
    url = reverse("equipment:reading-correct", args=[original.pk])
    with timezone.override("UTC"):
        page = client.get(url)
    assert page.status_code == 200
    html = page.content.decode()
    rendered = re.search(r'name="measured_at" value="([^"]+)"', html)
    assert rendered
    data = {
        "measured_at": rendered[1],
        "value": "-181.25",
        "note": "Logger B",
        "reason": "Corrected the logger name",
        "time_format": "iso8601",
    }

    login(client, people["technician2"])
    assert client.post(url, data).status_code == 403
    login(client, technician)
    with timezone.override("UTC"):
        result = client.post(url, data)
    assert result.status_code == 302
    corrected = TemperatureReading.objects.get(corrects=original)
    assert corrected.measured_at == moment
    assert rendered[1] == "2024-02-12T07:15:28.123456-05:00"
    assert 'name="time_format" value="iso8601"' in html
    assert "2024-02-12 07:15:28.123456-05:00" in strip_tags(html)

    original.refresh_from_db()
    assert (original.measured_at, original.note) == (moment, "Logger A")
    assert corrected.note == data["note"] and corrected.correction_reason == data["reason"]
    assert (corrected.batch_id, corrected.source) == (batch.pk, original.source)
    assert (corrected.value, corrected.lower_limit, corrected.upper_limit) == (
        original.value,
        original.lower_limit,
        original.upper_limit,
    )
    unchanged_url = reverse("equipment:reading-correct", args=[corrected.pk])
    no_change = client.post(unchanged_url, data)
    assert no_change.status_code == 422
    assert "Nothing to correct" in no_change.context["form"].non_field_errors()[0]
    assert client.post(url, data).status_code == 409
    assert set(batch.readings.all()) == {original, corrected}
    audit = AuditEvent.objects.get(action="equipment.reading_corrected")
    assert (audit.actor, audit.reason) == (technician, data["reason"])
    assert (audit.before["reading"], audit.after["reading"]) == (
        str(original.pk),
        str(corrected.pk),
    )
    assert datetime.fromisoformat(audit.before["measured_at"]) == moment
    assert datetime.fromisoformat(audit.after["measured_at"]) == moment


def test_reading_forms_store_exact_local_times_and_both_repeated_hour_offsets(
    client, people, tank, settings
):
    settings.TIME_ZONE = "America/New_York"
    login(client, people["technician"])
    url = reverse("equipment:reading-create")
    for timestamp in (
        "2024-02-12T07:15:28.123456",
        "2024-11-03T01:15:28.123456-04:00",
        "2024-11-03T01:15:28.123456-05:00",
    ):
        with timezone.override("UTC"):
            response = client.post(
                url, {"equipment": tank.pk, "measured_at": timestamp, "value": "-181.25"}
            )
        assert response.status_code == 302, timestamp
    expected = [
        datetime.fromisoformat(timestamp)
        for timestamp in (
            "2024-02-12T12:15:28.123456+00:00",
            "2024-11-03T05:15:28.123456+00:00",
            "2024-11-03T06:15:28.123456+00:00",
        )
    ]
    assert list(TemperatureReading.objects.values_list("measured_at", flat=True)) == expected
    audited_times = AuditEvent.objects.filter(action="equipment.reading_recorded").values_list(
        "after__measured_at", flat=True
    )
    assert [datetime.fromisoformat(timestamp) for timestamp in audited_times] == expected

    original = TemperatureReading.objects.get(measured_at=expected[1])
    corrected_at = original.measured_at + timedelta(microseconds=1)
    response = client.post(
        reverse("equipment:reading-correct", args=[original.pk]),
        {
            "measured_at": "2024-11-03T01:15:28.123457-04:00",
            "value": "-181.25",
            "reason": "Checked the logger timestamp",
            "time_format": "iso8601",
        },
    )
    assert response.status_code == 302
    assert TemperatureReading.objects.get(corrects=original).measured_at == corrected_at
    audit = AuditEvent.objects.get(action="equipment.reading_corrected")
    assert datetime.fromisoformat(audit.before["measured_at"]) == expected[1]
    assert datetime.fromisoformat(audit.after["measured_at"]) == corrected_at


def test_old_reading_correction_forms_keep_the_instant_when_the_displayed_time_is_unchanged(
    client, people, tank, settings
):
    settings.TIME_ZONE = "America/New_York"
    technician = people["technician"]
    moment = datetime.fromisoformat("2024-11-03T06:15:28.123456+00:00")
    original = services.record_reading(
        actor=technician, equipment_id=tank.pk, measured_at=moment, value=Decimal("-181.25")
    )
    login(client, technician)
    old_form = {
        "measured_at": "2024-11-03T01:15:28",
        "value": "-181.25",
        "note": "Checked the logger",
        "reason": "Added a note",
    }
    response = client.post(reverse("equipment:reading-correct", args=[original.pk]), old_form)
    assert response.status_code == 302
    note_edit = TemperatureReading.objects.get(corrects=original)
    assert note_edit.measured_at == moment and note_edit.note == old_form["note"]

    current_form = {
        **old_form,
        "measured_at": "2024-11-03T01:15:28-05:00",
        "reason": "Corrected to a whole second",
        "time_format": "iso8601",
    }
    response = client.post(reverse("equipment:reading-correct", args=[note_edit.pk]), current_form)
    assert response.status_code == 302
    assert TemperatureReading.objects.get(corrects=note_edit).measured_at == moment.replace(
        microsecond=0
    )


@pytest.mark.parametrize(
    ("timestamp", "message"),
    [
        ("2024-11-03T01:15:28", "occurs twice"),
        ("2024-03-10T02:15:28", "was skipped"),
        ("2024-11-03T01:15:28.1234567-05:00", "six fractional digits"),
    ],
)
def test_reading_forms_reject_inexact_times_without_recording_them(
    client, people, tank, settings, timestamp, message
):
    settings.TIME_ZONE = "America/New_York"
    technician = people["technician"]
    original = services.record_reading(
        actor=technician, equipment_id=tank.pk, measured_at=ago(30), value=Decimal("-181.25")
    )
    login(client, technician)
    data = {"measured_at": timestamp, "value": "-180.25"}
    for url, payload in (
        (reverse("equipment:reading-create"), {**data, "equipment": tank.pk}),
        (
            reverse("equipment:reading-correct", args=[original.pk]),
            {**data, "reason": "Checked the logger", "time_format": "iso8601"},
        ),
    ):
        response = client.post(url, payload)
        assert response.status_code == 422
        field = response.context["form"]["measured_at"]
        assert field.value() == timestamp
        assert message in field.errors[0]
    assert TemperatureReading.objects.get() == original
    assert AuditEvent.objects.filter(action="equipment.reading_recorded").count() == 1
    assert not AuditEvent.objects.filter(action="equipment.reading_corrected").exists()


def service_target(event):
    return f"?service_page=event-{event.pk}#service-{event.pk}"


def service_row_ids(response):
    assert response.status_code == 200
    return re.findall(r'<tr id="service-([0-9a-f-]+)"', response.content.decode())


@pytest.fixture
def long_service_history(people, tank, monitor):
    today = timezone.localdate()
    recorded_at = ago(60)
    technician = people["technician"]
    fields = {
        "equipment": tank,
        "kind": "repair",
        "outcome": "completed",
        "performed_by": technician,
        "recorded_by": technician,
    }

    def entry(number, days_ago=0, *, seconds_later=0, **overrides):
        return ServiceEvent(
            id=UUID(int=number),
            performed_on=today - timedelta(days=days_ago),
            recorded_at=recorded_at + timedelta(seconds=seconds_later),
            **(fields | overrides),
        )

    calibration = {"kind": "calibration", "outcome": "acceptable"}
    original = entry(49, 1, seconds_later=1, **calibration)
    corrected = entry(
        53,
        3,
        seconds_later=2,
        next_due_on=today,
        corrects=original,
        correction_reason="Corrected the performed date",
        **calibration,
    )
    mistaken = entry(52, 4)
    withdrawal = entry(
        54,
        4,
        seconds_later=1,
        corrects=mistaken,
        voided=True,
        correction_reason="Recorded against the wrong asset",
    )
    # UUIDs break an exact tie across pages 1 and 2. The corrected and withdrawn entries
    # are older than the 200-row cutoff of the original detail page.
    entry(204, equipment=monitor).save()
    return [
        *[entry(number) for number in range(48, 0, -1)],
        original,
        entry(51, 1),
        entry(50, 1),
        *[entry(number, 2) for number in range(203, 54, -1)],
        corrected,
        withdrawal,
        mistaken,
    ]


def test_service_history_pages_include_every_record_in_stable_order(
    client, people, tank, long_service_history
):
    login(client, people["viewer"])
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    expected_ids = [str(row.pk) for row in long_service_history]
    empty = client.get(detail)
    assert service_row_ids(empty) == []
    assert "No service events recorded" in empty.content.decode()

    ServiceEvent.objects.bulk_create(reversed(long_service_history[:50]))
    boundary = client.get(detail)
    assert service_row_ids(boundary) == expected_ids[:50]
    assert 'aria-label="Service events pages"' not in boundary.content.decode()

    long_service_history[50].save()
    assert service_row_ids(client.get(detail, {"service_page": 2})) == expected_ids[50:51]

    ServiceEvent.objects.bulk_create(reversed(long_service_history[51:]))
    first = client.get(detail)
    assert service_row_ids(first) == expected_ids[:50]
    assert 'href="?service_page=2#service-heading"' in first.content.decode()
    assert "Service events (203)" in first.content.decode()

    for page in range(2, 6):
        start = (page - 1) * 50
        response = client.get(detail, {"service_page": page, "per_page": 10})
        assert service_row_ids(response) == expected_ids[start : start + 50]

    last = client.get(detail, {"service_page": 5})
    assert 'href="?service_page=4#service-heading"' in last.content.decode()
    assert 'name="per_page"' not in last.content.decode()
    for page, expected in (("invalid", expected_ids[:50]), ("999", expected_ids[200:])):
        assert service_row_ids(client.get(detail, {"service_page": page})) == expected


def test_service_history_links_reach_rows_across_page_boundaries(
    client, people, tank, long_service_history
):
    ServiceEvent.objects.bulk_create(reversed(long_service_history))
    original = long_service_history[48]
    first_boundary, second_boundary = long_service_history[49:51]
    corrected, withdrawal, mistaken = long_service_history[-3:]
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    login(client, people["viewer"])

    first = client.get(detail).content.decode()
    assert f'{service_target(corrected)}"><time' in first
    assert f'{service_target(corrected)}">See the correction</a>' in first
    due = client.get(reverse("equipment:due-list")).content.decode()
    assert f'href="{detail}{service_target(corrected)}"' in due

    bookmark = detail + service_target(first_boundary)
    assert service_row_ids(client.get(bookmark))[-1] == str(first_boundary.pk)
    assert service_row_ids(client.get(detail + service_target(second_boundary)))[0] == str(
        second_boundary.pk
    )
    older_page = client.get(detail + service_target(corrected))
    assert service_row_ids(older_page) == [str(row.pk) for row in long_service_history[-3:]]
    assert str(withdrawal.pk) in service_row_ids(client.get(detail + service_target(withdrawal)))
    older = older_page.content.decode()
    assert 'href="?service_page=4#service-heading"' in older
    assert f'{service_target(original)}">the entry of' in older
    assert f'{service_target(mistaken)}">the entry of' in older

    technician = people["technician"]
    services.record_service_event(
        actor=technician,
        equipment_id=tank.pk,
        kind="repair",
        performed_on=long_service_history[0].performed_on,
        performed_by=technician,
        outcome="completed",
    )
    assert service_row_ids(client.get(bookmark))[0] == str(first_boundary.pk)


def test_service_history_target_checks_roles_and_equipment(
    client, people, tank, monitor, long_service_history
):
    event = long_service_history[0]
    event.save()
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    other_detail = reverse("equipment:equipment-detail", args=[monitor.pk])

    login(client, people["viewer"])
    for invalid in ("event-", "event-invalid", f"event-{UUID(int=0)}"):
        assert client.get(detail, {"service_page": invalid}).status_code == 404
    assert client.get(other_detail + service_target(event)).status_code == 404

    login(client, people["nobody"])
    assert client.get(detail + service_target(event)).status_code == 403
    assert client.get(detail, {"service_page": "event-invalid"}).status_code == 403


def test_service_correction_returns_to_the_appended_row(client, people, tank, long_service_history):
    ServiceEvent.objects.bulk_create(reversed(long_service_history))
    prior_correction = long_service_history[-3]
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    login(client, people["technician"])

    response = client.post(
        reverse("equipment:service-correct", args=[prior_correction.pk]),
        {
            "performed_on": prior_correction.performed_on.isoformat(),
            "performed_by": people["technician"].pk,
            "outcome": prior_correction.outcome,
            "reason": "Add the certificate reference",
            "reference": "EXAMPLE-CERT-01",
        },
        follow=True,
    )
    correction = ServiceEvent.objects.get(corrects=prior_correction)
    assert response.redirect_chain == [(detail + service_target(correction), 302)]
    assert str(correction.pk) in service_row_ids(response)


def audit_change(record, actor, number, **overrides):
    fields = {
        "id": UUID(int=number),
        "actor": actor,
        "action": f"{record._meta.model_name}.updated",
        "object_type": record._meta.label_lower,
        "object_id": str(record.pk),
        "reason": f"Synthetic audit change {number:02d}",
    }
    return AuditEvent(**(fields | overrides))


def follow_pager(client, detail, response, link):
    assert response.status_code == 200
    assert f'href="{escape(link)}"' in response.content.decode()
    return client.get(detail + link)


@pytest.mark.parametrize("kind", ["equipment", "excursion"])
def test_record_history_pages_show_all_audit_changes_in_stable_order(
    client, people, tank, monitor, monkeypatch, kind
):
    actor = people["manager"]
    if kind == "equipment":
        record, other = tank, monitor
    else:
        record, other = [
            services.open_excursion(
                actor=actor, equipment_id=tank.pk, started_at=ago(minutes), detection="alarm"
            )
            for minutes in (50, 100)
        ]
    original = AuditEvent.objects.get(
        object_type=record._meta.label_lower, object_id=str(record.pk)
    )
    detail = reverse(f"equipment:{kind}-detail", args=[record.pk])
    login(client, people["viewer"])
    reasons = re.compile(r"Synthetic audit change (\d{2})")

    # Equal timestamps cross the page boundary. An event for another record, or another
    # record type with the same ID, must not consume any of the 50 rows.
    timestamp = timezone.now()
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        AuditEvent.objects.bulk_create(
            [
                *(audit_change(record, actor, n) for n in range(49, 0, -1)),
                audit_change(other, actor, 52),
                audit_change(record, actor, 53, object_type="equipment.unrelated"),
            ]
        )
    boundary = client.get(detail)
    assert len(boundary.context["history"]) == 50
    assert 'aria-label="Changes pages"' not in boundary.content.decode()

    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        audit_change(record, actor, 50).save()
        clock.setattr(timezone, "now", lambda: timestamp + timedelta(seconds=1))
        audit_change(record, actor, 51, id=UUID(int=0)).save()

    first = client.get(detail)
    html = first.content.decode()
    assert reasons.findall(html) == [f"{n:02d}" for n in range(2, 52)]
    assert 'aria-labelledby="history-heading">' in html
    older = follow_pager(client, detail, first, "?history_page=2#history-heading")
    assert [entry.pk for entry in older.context["history"]] == [UUID(int=1), original.pk]
    assert reasons.findall(older.content.decode()) == ["01"]
    assert 'aria-labelledby="history-heading" open>' in older.content.decode()
    latest = follow_pager(client, detail, older, "?history_page=1#history-heading")
    assert reasons.findall(latest.content.decode()) == reasons.findall(html)
    assert 'aria-labelledby="history-heading" open>' in latest.content.decode()
    assert 'name="per_page"' not in latest.content.decode()
    assert len(client.get(detail, {"per_page": 100}).context["history"]) == 50

    for selection, expected in (("invalid", 1), ("999", 2)):
        assert client.get(detail, {"history_page": selection}).context["history"].number == expected

    login(client, people["nobody"])
    assert client.get(detail, {"history_page": 2}).status_code == 403


def test_equipment_history_keeps_its_place_when_paging_service_events(
    client, people, tank, long_service_history
):
    service_events = long_service_history[:51]
    ServiceEvent.objects.bulk_create(reversed(service_events))
    AuditEvent.objects.bulk_create([audit_change(tank, people["manager"], n) for n in range(1, 51)])
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    login(client, people["viewer"])

    service_page = client.get(detail, {"service_page": 2})
    both_older = follow_pager(
        client, detail, service_page, "?service_page=2&history_page=2#history-heading"
    )
    assert service_row_ids(both_older) == [str(service_events[-1].pk)]
    assert both_older.context["history"].number == 2

    newer_service = follow_pager(
        client, detail, both_older, "?service_page=1&history_page=2#service-heading"
    )
    assert service_row_ids(newer_service) == [str(event.pk) for event in service_events[:50]]
    assert newer_service.context["history"].number == 2
    latest_history = follow_pager(
        client, detail, newer_service, "?service_page=1&history_page=1#history-heading"
    )
    assert latest_history.context["history"].number == latest_history.context["events"].number == 1


def test_excursion_pagers_keep_their_places(client, people, world, tank):
    technician = people["technician"]
    extra_box = storage.create_box(
        actor=people["manager"],
        node_id=world.shelf2.pk,
        code="BOX-003",
        name="Box 3",
        slot=1,
        container_type_id=world.box.container_type_id,
    )
    positions = [
        position for box in (world.box, world.box2, extra_box) for position in box.positions.all()
    ]
    specimens = [register(technician, world, position=position) for position in positions[:26]]
    excursion = services.open_excursion(
        actor=technician, equipment_id=tank.pk, started_at=ago(50), detection="alarm"
    )
    TemperatureReading.objects.bulk_create(
        [
            TemperatureReading(
                equipment=tank,
                measured_at=excursion.started_at + timedelta(seconds=second),
                recorded_by=technician,
                value=Decimal("-180.00"),
            )
            for second in range(51)
        ]
    )
    AuditEvent.objects.bulk_create([audit_change(excursion, technician, n) for n in range(1, 51)])
    detail = reverse("equipment:excursion-detail", args=[excursion.pk])
    login(client, people["viewer"])

    specimen_page = client.get(detail, {"page": 2, "per_page": 25})
    both_older = follow_pager(
        client, detail, specimen_page, "?page=2&per_page=25&history_page=2#history-heading"
    )
    all_later = follow_pager(
        client,
        detail,
        both_older,
        "?page=2&per_page=25&history_page=2&reading_page=2#readings-heading",
    )
    rows = all_later.context["specimens"]
    assert rows.number == 2 and len(rows) == 1
    assert all_later.context["history"].number == all_later.context["readings"].number == 2
    html = all_later.content.decode()
    assert 'type="hidden" name="history_page" value="2"' in html
    assert 'type="hidden" name="reading_page" value="2"' in html
    resized = client.get(detail, {"history_page": 2, "reading_page": 2, "per_page": 50})
    assert resized.context["history"].number == 2
    assert resized.context["readings"].number == 2
    assert len(resized.context["specimens"]) == len(specimens)

    newer_specimens = follow_pager(
        client, detail, all_later, "?page=1&per_page=25&history_page=2&reading_page=2"
    )
    first_rows = newer_specimens.context["specimens"]
    assert len(first_rows) == 25
    assert {row.specimen_id for row in [*first_rows, *rows]} == {s.pk for s in specimens}
    assert newer_specimens.context["history"].number == 2
    assert newer_specimens.context["readings"].number == 2
    latest_history = follow_pager(
        client,
        detail,
        newer_specimens,
        "?page=1&per_page=25&history_page=1&reading_page=2#history-heading",
    )
    assert (
        latest_history.context["history"].number == latest_history.context["specimens"].number == 1
    )
    assert latest_history.context["readings"].number == 2


def test_excursion_reading_pages_show_every_effective_reading_in_the_exact_period(
    client, people, tank
):
    technician = people["technician"]
    freezer = register_equipment(people["manager"], code="FZ-OTHER", kind="freezer")
    start = ago(120)
    end = start + timedelta(minutes=10)
    recorded_at = end + timedelta(minutes=1)
    excursion = services.open_excursion(
        actor=technician,
        equipment_id=tank.pk,
        started_at=start,
        ended_at=end,
        detection="alarm",
    )
    detail = reverse("equipment:excursion-detail", args=[excursion.pk])
    login(client, people["viewer"])
    assert "No readings in this period" in client.get(detail).content.decode()

    def reading(number, measured_at, **overrides):
        fields = {
            "id": UUID(int=number),
            "equipment": tank,
            "recorded_at": recorded_at,
            "probe_position": f"Probe {number}",
        }
        return TemperatureReading(
            measured_at=measured_at,
            recorded_by=technician,
            value=Decimal("-180.00"),
            **(fields | overrides),
        )

    original = reading(204, start)
    original.save()
    tied_time = start + timedelta(seconds=48)
    # These three share a measurement time. The last two also share a recording time
    # across the page boundary, so their IDs determine their order.
    expected = [
        *(reading(number, start + timedelta(seconds=number - 1)) for number in range(1, 49)),
        reading(
            49,
            tied_time,
            id=UUID(int=1000),
            recorded_at=recorded_at - timedelta(seconds=1),
            corrects=original,
            correction_reason="Corrected the time and probe",
        ),
        reading(50, tied_time),
        reading(51, tied_time),
        *(reading(number, start + timedelta(seconds=number - 1)) for number in range(52, 203)),
        reading(203, end),
    ]
    TemperatureReading.objects.bulk_create(reversed(expected[:50]))
    boundary = client.get(detail)
    assert list(boundary.context["readings"]) == expected[:50]
    assert 'href="?reading_page=' not in boundary.content.decode()

    epsilon = timedelta(microseconds=1)
    withdrawn = reading(205, start)
    TemperatureReading.objects.bulk_create(
        [
            *reversed(expected[50:]),
            withdrawn,
            reading(206, start - epsilon),
            reading(207, end + epsilon),
            reading(208, start, equipment=freezer),
            reading(
                209,
                start,
                corrects=withdrawn,
                voided=True,
                correction_reason="Withdrawn test entry",
                probe_position=withdrawn.probe_position,
            ),
        ]
    )
    response = client.get(detail)
    assert response.context["readings"].paginator.count == 203
    assert "Probe 203" not in response.content.decode()
    assert 'id="per-page-readings"' not in response.content.decode()
    for page in range(1, 6):
        if page > 1:
            response = follow_pager(
                client, detail, response, f"?reading_page={page}#readings-heading"
            )
        offset = (page - 1) * 50
        assert list(response.context["readings"]) == expected[offset : offset + 50]
    assert "Probe 203" in response.content.decode()
    assert 'href="?reading_page=4#readings-heading"' in response.content.decode()
    for selection, rows in (("invalid", expected[:50]), ("999", expected[200:])):
        response = client.get(detail, {"reading_page": selection, "per_page": 100})
        assert list(response.context["readings"]) == rows

    login(client, people["nobody"])
    assert client.get(detail, {"reading_page": 5}).status_code == 403


def test_service_event_attachment_downloads_as_an_attachment(client, people, tank):
    login(client, people["technician"])
    response = client.post(
        reverse("equipment:service-create", args=[tank.pk]),
        {
            "kind": "maintenance",
            "performed_on": timezone.localdate().isoformat(),
            "outcome": "completed",
            "performed_by_external": "Example Cryo Service",
            "attachment": SimpleUploadedFile("report.pdf", PDF, "application/pdf"),
        },
    )
    assert response.status_code == 302
    event = ServiceEvent.objects.get()
    assert event.attachment.name == "report.pdf"
    detail = reverse("equipment:equipment-detail", args=[tank.pk])
    assert response.url == detail + service_target(event)
    page = client.get(response.url)
    assert service_row_ids(page) == [str(event.pk)]
    url = reverse("equipment:attachment", args=["service", event.pk])
    assert url in page.content.decode()
    login(client, people["viewer"])
    download = client.get(url)
    assert download.status_code == 200 and download.content == PDF
    assert download["Content-Disposition"].startswith("attachment;")
    assert download["X-Content-Type-Options"] == "nosniff"
    assert client.get(reverse("equipment:attachment", args=["other", event.pk])).status_code == 404


def test_a_bad_attachment_is_refused_under_its_field(client, people, tank):
    login(client, people["technician"])
    response = client.post(
        reverse("equipment:service-create", args=[tank.pk]),
        {
            "kind": "maintenance",
            "performed_on": timezone.localdate().isoformat(),
            "outcome": "completed",
            "performed_by_external": "Example Cryo Service",
            "attachment": SimpleUploadedFile("report.pdf", b"not a pdf", "application/pdf"),
        },
    )
    assert response.status_code == 422
    assert "attachment" in response.context["form"].errors
    assert not ServiceEvent.objects.exists()


@pytest.mark.parametrize(
    "text",
    [
        'measured_at,temperature_c,"note\n2025-01-04T12:00Z,-181.25,sample\n',
        'measured_at,temperature_c,note\n2025-01-04T12:00Z,-181.25,"unfinished\n',
        "measured_at,temperature_c,note\n2025-01-04T12:00Z,-181.25,"
        + "x" * (csv.field_size_limit() + 1),
    ],
    ids=["incomplete-header", "incomplete-data-record", "field-over-parser-limit"],
)
def test_unreadable_csv_returns_a_file_error_on_upload(client, people, tank, text):
    login(client, people["technician"])
    response = client.post(
        reverse("equipment:import-upload"),
        {
            "equipment": str(tank.pk),
            "file": SimpleUploadedFile("logger.csv", text.encode(), "text/csv"),
        },
    )
    assert response.status_code == 422
    assert "file" in response.context["form"].errors
    assert not ReadingImport.objects.exists()
    assert not TemperatureReading.objects.exists()


def test_readings_import_upload_check_and_commit(client, people, tank):
    login(client, people["technician"])
    text = (
        "equipment,measured_at,temperature_c,probe_position\n"
        f"TANK-VP-01,{when(ago(30))},-185.10,Top of rack\n"
        f"TANK-VP-01,{when(ago(20))},-184.90,Top of rack\n"
    )
    upload = client.post(
        reverse("equipment:import-upload"),
        {"file": SimpleUploadedFile("logger.csv", text.encode(), "text/csv")},
    )
    batch = ReadingImport.objects.get()
    detail = reverse("equipment:import-detail", args=[batch.pk])
    assert upload.status_code == 302 and upload["Location"] == detail
    page = client.get(detail)
    assert page.context["state"] == "validated" and "-185.10" in page.content.decode()
    missing = client.post(detail, {"reason": ""})
    assert missing.status_code == 422
    login(client, people["viewer"])
    assert client.post(detail, {"reason": "Logger download"}).status_code == 403
    login(client, people["technician"])
    assert client.post(detail, {"reason": "Logger download"}).status_code == 302
    assert TemperatureReading.objects.filter(batch=batch).count() == 2
    assert client.get(detail).context["state"] == "committed"
    imports = client.get(reverse("equipment:import-list") + "?state=committed")
    assert imports.context["page_obj"].paginator.count == 1


def test_committed_import_opens_and_exports_only_its_effective_readings(client, people, tank):
    technician = people["technician"]
    start = ago(60)

    def validate(values):
        rows = ["measured_at,temperature_c,probe_position"]
        rows.extend(
            f"{(start + timedelta(minutes=minute)).isoformat()},{value},Example probe"
            for minute, value in values
        )
        return services.validate_reading_import(
            actor=technician,
            file=csv_file("\n".join(rows), name="logger.csv"),
            equipment_id=tank.pk,
        )

    selected = validate([(1, "-185.10"), (2, "-184.20"), (3, "-183.30")])
    other = validate([(4, "-182.40")])
    for batch in (selected, other):
        services.commit_reading_import(
            actor=technician, batch_id=batch.pk, reason="Logger download"
        )
    first, withdrawn, unchanged = selected.readings.order_by("measured_at")
    corrected = services.correct_reading(
        actor=technician, reading_id=first.pk, value=Decimal("-181.50"), reason="Checked the logger"
    )
    services.correct_reading(
        actor=technician, reading_id=withdrawn.pk, void=True, reason="Duplicate observation"
    )
    manual = services.record_reading(
        actor=technician, equipment_id=tank.pk, measured_at=ago(10), value=Decimal("-180.60")
    )

    login(client, people["viewer"])
    detail = client.get(reverse("equipment:import-detail", args=[selected.pk]))
    link = reverse("equipment:reading-list", query={"source": str(selected.pk)})
    assert f'href="{link}">Readings from this file</a>' in detail.content.decode()
    register = client.get(link)
    assert list(register.context["page_obj"]) == [unchanged, corrected]
    assert "Imported from logger.csv" in register.content.decode()
    export = client.get(register.context["export_url"])
    csv_rows = csv.DictReader(io.StringIO(export.content.decode()))
    assert [row["Temperature (°C)"] for row in csv_rows] == ["-183.30", "-181.50"]
    audit = AuditEvent.objects.get(action="equipment.exported")
    assert audit.after["filters"] == {"source": str(selected.pk)}
    assert audit.after["rows"] == 2

    readings = reverse("equipment:reading-list")
    assert set(client.get(readings, {"source": "import"}).context["page_obj"]) == {
        unchanged,
        corrected,
        other.readings.get(),
    }
    assert list(client.get(readings, {"source": "manual"}).context["page_obj"]) == [manual]
    uncommitted = validate([(5, "-180.00")])
    for invalid in (str(uncommitted.pk), str(UUID(int=1)), "missing"):
        result = client.get(readings, {"source": invalid})
        assert "source" in result.context["filter_form"].errors
        assert not result.context["page_obj"] and not result.context["export_url"]


def test_reading_times_distinguish_subsecond_measurements_and_the_repeated_hour(
    client, people, tank, settings
):
    settings.TIME_ZONE = "America/New_York"
    utc_times = (
        "2024-11-03T05:15:28.123456+00:00",
        "2024-11-03T05:15:28.123457+00:00",
        "2024-11-03T06:15:28.123456+00:00",
        "2024-11-03T06:15:29+00:00",
    )
    labels = (
        "2024-11-03 01:15:28.123456-04:00",
        "2024-11-03 01:15:28.123457-04:00",
        "2024-11-03 01:15:28.123456-05:00",
        "2024-11-03 01:15:29-05:00",
    )
    technician = people["technician"]
    batch = services.validate_reading_import(
        actor=technician,
        file=csv_file("measured_at,temperature_c\n" + "\n".join(f"{t},-181.25" for t in utc_times)),
        equipment_id=tank.pk,
    )
    login(client, people["viewer"])
    detail = reverse("equipment:import-detail", args=[batch.pk])
    preview = client.get(detail)
    preview_text = strip_tags(preview.content.decode())
    for label in labels:
        assert label in preview_text

    services.commit_reading_import(actor=technician, batch_id=batch.pk, reason="Logger review")
    excursion = services.open_excursion(
        actor=technician,
        equipment_id=tank.pk,
        started_at=datetime.fromisoformat(utc_times[0]),
        ended_at=datetime.fromisoformat(utc_times[-1]),
        detection="reading",
    )
    register = client.get(reverse("equipment:reading-list"), {"source": batch.pk})
    for response in (
        register,
        client.get(reverse("equipment:equipment-detail", args=[tank.pk])),
        client.get(reverse("equipment:excursion-detail", args=[excursion.pk])),
    ):
        assert response.status_code == 200
        page_text = strip_tags(response.content.decode())
        for label in labels:
            assert label in page_text

    export = client.get(register.context["export_url"])
    csv_rows = csv.DictReader(io.StringIO(export.content.decode()))
    assert csv_rows.fieldnames[-2:] == ["Limit assessment", "Measured at (UTC)"]
    rows = list(csv_rows)
    assert [row["Measured at (UTC)"] for row in rows] == list(reversed(utc_times))
    assert [row["Measured at"] for row in rows] == [label[:19] for label in reversed(labels)]


def test_readings_import_preview_shows_every_csv_row_and_commits_the_full_batch(
    client, people, tank, monitor
):
    technician = people["technician"]
    measured_at = ago(30)
    csv_rows = ["measured_at,temperature_c,probe_position,device"]
    csv_rows.extend(
        f"{(measured_at - timedelta(seconds=number)).isoformat()},-185.10,"
        f"Synthetic probe {number:03d},{monitor.code}"
        for number in range(1, 204)
    )
    batch = services.validate_reading_import(
        actor=technician, file=csv_file("\n".join(csv_rows)), equipment_id=tank.pk
    )
    detail = reverse("equipment:import-detail", args=[batch.pk])
    last_page = detail + "?preview_page=5"

    login(client, people["viewer"])
    response = client.get(detail)
    for page in range(1, 6):
        if page > 1:
            response = follow_pager(
                client, detail, response, f"?preview_page={page}#preview-heading"
            )
        assert response.status_code == 200
        html = response.content.decode()
        offset = (page - 1) * 50
        numbers = range(offset + 1, min(offset + 50, 203) + 1)
        assert re.findall(r'<th scope="row"[^>]*>(\d+)</th>', html) == [
            str(number + 1) for number in numbers
        ]
        assert re.findall(r"<td>(Synthetic probe \d+)</td>", html) == [
            f"Synthetic probe {number:03d}" for number in numbers
        ]
    assert 'href="?preview_page=4#preview-heading"' in html
    assert f">{monitor.code}</td>" in html
    assert 'data-vr-local-form="Record 203 readings"' not in html
    assert client.post(last_page, {"reason": "Logger download"}).status_code == 403

    login(client, people["nobody"])
    assert client.get(last_page).status_code == 403

    login(client, technician)
    response = client.get(last_page)
    action = f'method="post" action="{last_page}"'
    assert action in response.content.decode()
    missing = client.post(last_page, {"reason": ""})
    assert missing.status_code == 422 and "reason" in missing.context["form"].errors
    html = missing.content.decode()
    assert action in html and "Synthetic probe 203" in html and "Synthetic probe 001" not in html
    assert not TemperatureReading.objects.filter(batch=batch).exists()

    assert client.post(last_page, {"reason": "Logger download"}).status_code == 302
    assert batch.commit.reading_count == 203
    assert TemperatureReading.objects.filter(batch=batch).count() == 203
    response = client.get(last_page)
    assert response.context["state"] == "committed"
    assert "Synthetic probe 203" in response.content.decode()


def test_excursion_is_opened_submitted_and_closed_by_another_manager(client, people, world, tank):
    specimen = register(people["technician"], world)
    place(people["technician"], specimen, world.position("A1"))
    login(client, people["technician"])
    create = client.post(
        reverse("equipment:excursion-create"),
        {
            "equipment": tank.pk,
            "started_at": when(ago(120)),
            "detection": "alarm",
            "cause_category": "unknown",
            "note": "Alarm at night",
        },
    )
    excursion = Excursion.objects.get()
    detail = reverse("equipment:excursion-detail", args=[excursion.pk])
    assert create.status_code == 302 and create["Location"] == detail
    page = client.get(detail).content.decode()
    assert specimen.accession in page and "Computed from the recorded movements" in page

    submit = reverse("equipment:excursion-submit", args=[excursion.pk])
    incomplete = client.post(submit, {"expected_revision": 1})
    assert incomplete.status_code == 422 and "before submitting" in incomplete.content.decode()
    edit = client.post(
        reverse("equipment:excursion-edit", args=[excursion.pk]),
        {
            "started_at": when(ago(120)),
            "ended_at": when(ago(90)),
            "detection": "alarm",
            "cause_category": "ln2_supply",
            "cause": "Supply valve closed",
            "action": "Valve opened, tank refilled",
            "impact": "Vapor stayed below -150 °C at the rack tops",
            "expected_revision": 1,
        },
    )
    assert edit.status_code == 302
    assert client.post(submit, {"expected_revision": 2}).status_code == 302
    review = reverse("equipment:excursion-review", args=[excursion.pk])
    assert client.get(review).status_code == 403  # technicians do not review

    # A manager who submitted an excursion is offered no close and cannot post one.
    manager, admin = people["manager"], people["admin"]
    excursion.refresh_from_db()
    services.return_excursion(
        actor=manager, excursion_id=excursion.pk, expected_revision=3, note="Add the readings"
    )
    services.submit_excursion(actor=manager, excursion_id=excursion.pk, expected_revision=4)
    login(client, manager)
    page = client.get(detail).content.decode()
    assert "you can return it for more work" in page
    form = client.get(review).content.decode()
    assert 'value="close"' not in form
    refused = client.post(review, {"decision": "close", "note": "Fine", "expected_revision": 5})
    assert refused.status_code == 422
    assert Excursion.objects.get().status == "review"

    login(client, admin)
    closed = client.post(review, {"decision": "close", "note": "Reviewed", "expected_revision": 5})
    assert closed.status_code == 302
    excursion.refresh_from_db()
    assert excursion.status == "closed" and excursion.closed_by == admin
    page = client.get(detail).content.decode()
    assert "Captured when it was closed" in page and specimen.accession in page
    by_specimen = client.get(
        reverse("equipment:excursion-list") + f"?specimen={specimen.accession.lower()}"
    )
    assert list(by_specimen.context["page_obj"]) == [excursion]


def test_list_filters_match_the_dashboard_queues(client, people, tank, records):
    login(client, people["manager"])
    dashboard = client.get(reverse("bench-dashboard")).content.decode()
    for queue in ("Open temperature excursions", "Readings outside limits without an excursion"):
        assert queue in dashboard
    excursions = client.get(reverse("equipment:excursion-list") + "?status=active")
    assert excursions.context["page_obj"].paginator.count == 1
    due = client.get(reverse("equipment:due-list") + "?state=upcoming&within=7")
    assert due.context["page_obj"].paginator.count == 1
    services.record_ln2(
        actor=people["technician"],
        equipment_id=tank.pk,
        kind="level",
        occurred_at=ago(5),
        level=Decimal("12.00"),
    )
    low = client.get(reverse("equipment:equipment-list") + "?low_level=on")
    assert [row.code for row in low.context["page_obj"]] == ["TANK-VP-01"]
    bad = client.get(reverse("equipment:reading-list") + "?date_from=2026-11-12&date_to=2026-11-01")
    assert bad.status_code == 200 and bad.context["page_obj"].paginator.count == 0


def test_oversized_exports_return_to_the_selected_equipment_register(
    client, people, tank, records, monkeypatch
):
    login(client, people["viewer"])
    monkeypatch.setattr(exports, "EXPORT_CAP", 0)
    selections = [
        ("equipment", {"kind": "ln2_tank", "sort": "-name"}, tank),
        ("due", {"kind": "calibration", "sort": "-performed"}, records["service"]),
        ("ln2", {"kind": "level", "sort": "equipment"}, records["ln2"]),
        ("reading", {"outside": "any", "sort": "-value"}, records["reading"]),
        ("excursion", {"status": "active", "sort": "-number"}, records["excursion"]),
    ]
    for kind, filters, selected in selections:
        params = {"q": tank.code, **filters}
        url = reverse("equipment:export", args=[kind])
        refused = client.get(url, {**params, "page": "2", "per_page": "50"})
        assert refused.status_code == 302, kind
        assert "Content-Disposition" not in refused
        target = urlsplit(refused.url)
        assert target.path == reverse(f"equipment:{kind}-list")
        assert parse_qs(target.query) == {key: [value] for key, value in params.items()}

        returned = client.get(refused.url)
        assert returned.status_code == 200
        assert list(returned.context["page_obj"]) == [selected]
        assert not returned.context["export_url"]
    assert not AuditEvent.objects.filter(action="equipment.exported").exists()


def test_readings_csv_is_exact_filtered_and_audited(client, people, tank, monitor):
    tech = people["technician"]
    services.record_reading(
        actor=tech,
        equipment_id=tank.pk,
        measured_at=ago(30),
        value=Decimal("-185.10"),
        probe_position="=cmd",
        device=monitor,
    )
    services.record_reading(
        actor=tech, equipment_id=tank.pk, measured_at=ago(20), value=Decimal("-140.25")
    )
    login(client, people["viewer"])
    url = reverse("equipment:export", args=["reading"]) + "?outside=any"
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="equipment-reading.csv"'
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert rows[0] == [
        "Measured at",
        "Asset ID",
        "Temperature (°C)",
        "Probe position",
        "Monitor",
        "Lower limit (°C)",
        "Upper limit (°C)",
        "Outside limits",
        "Source",
        "Recorded by",
        "Note",
        "Limit assessment",
        "Measured at (UTC)",
    ]
    assert [row[2] for row in rows[1:]] == ["-140.25"]
    assert rows[1][7] == rows[1][11] == "Above upper limit"
    everything = list(
        csv.reader(
            io.StringIO(client.get(reverse("equipment:export", args=["reading"])).content.decode())
        )
    )
    within = next(row for row in everything[1:] if row[2] == "-185.10")
    assert within[3:9] == ["'=cmd", "MON-01", "-196.00", "-150.00", "", "Entered"]
    assert within[11] == "Within recorded limits"
    event = AuditEvent.objects.filter(action="equipment.exported").first()
    assert event.after["rows"] == 1 and event.after["filters"] == {"outside": "any"}
    assert client.get(reverse("equipment:export", args=["reading"]) + "?bogus=1").status_code == 400
    assert client.get(reverse("equipment:export", args=["nothing"])).status_code == 404


def test_register_and_export_assess_effective_readings_against_their_recorded_limits(
    client, people
):
    tech, manager = people["technician"], people["manager"]
    freezer = register_equipment(manager, code="FZ-LIMITS", kind="freezer")

    def record(probe, value):
        return services.record_reading(
            actor=tech,
            equipment_id=freezer.pk,
            measured_at=ago(20),
            value=Decimal(value),
            probe_position=probe,
        )

    record("Before limits", "12.00")
    original = record("Original probe", "15.00")
    withdrawn = record("Withdrawn probe", "16.00")
    freezer = services.save_equipment(
        actor=manager,
        equipment_id=freezer.pk,
        expected_revision=freezer.revision,
        reason="Set the upper limit",
        upper_limit=Decimal("0.00"),
    )
    services.correct_reading(
        actor=tech,
        reading_id=original.pk,
        reason="Probe mislabeled",
        probe_position="Corrected probe",
    )
    services.correct_reading(actor=tech, reading_id=withdrawn.pk, reason="Wrong probe", void=True)
    record("Upper endpoint", "0.00")
    record("Below upper limit", "-0.01")
    record("Above zero", "0.01")
    services.save_equipment(
        actor=manager,
        equipment_id=freezer.pk,
        expected_revision=freezer.revision,
        reason="Use a lower limit instead",
        lower_limit=Decimal("0.00"),
        upper_limit=None,
    )
    record("Lower endpoint", "0.00")
    record("Above lower limit", "0.01")
    record("Below zero", "-0.01")

    assessments = {
        "Before limits": ("", "No limits recorded"),
        "Corrected probe": ("", "No limits recorded"),
        "Upper endpoint": ("", "Within recorded limits"),
        "Below upper limit": ("", "Within recorded limits"),
        "Lower endpoint": ("", "Within recorded limits"),
        "Above lower limit": ("", "Within recorded limits"),
        "Above zero": ("Above upper limit", "Above upper limit"),
        "Below zero": ("Below lower limit", "Below lower limit"),
    }
    login(client, people["viewer"])
    register_url = reverse("equipment:reading-list")
    export_url = reverse("equipment:export", args=["reading"])
    for filters, probes in (
        ({"outside": "none"}, {"Before limits", "Corrected probe"}),
        (
            {"outside": "within"},
            {"Upper endpoint", "Below upper limit", "Lower endpoint", "Above lower limit"},
        ),
        ({"outside": "any"}, {"Above zero", "Below zero"}),
        ({"outside": "uncovered"}, {"Above zero", "Below zero"}),
        ({"outside": "none", "q": "Corrected"}, {"Corrected probe"}),
        ({}, set(assessments)),
    ):
        register_page = client.get(register_url, filters)
        assert register_page.status_code == 200
        assert {row.probe_position for row in register_page.context["page_obj"]} == probes
        export = client.get(export_url, filters)
        assert export.status_code == 200
        rows = list(csv.DictReader(io.StringIO(export.content.decode())))
        assert len(rows) == len(probes)
        assert {
            row["Probe position"]: (row["Outside limits"], row["Limit assessment"]) for row in rows
        } == {probe: assessments[probe] for probe in probes}


def test_list_pages_link_rows_by_their_identifier(client, people, tank, records):
    login(client, people["viewer"])
    page = client.get(reverse("equipment:equipment-list")).content.decode()
    link = reverse("equipment:equipment-detail", args=[tank.pk])
    assert re.search(rf'<th scope="row"><a class="vr-row-link vr-id" href="{link}">', page)
    excursions = client.get(reverse("equipment:excursion-list")).content.decode()
    assert records["excursion"].number in excursions
    readings = client.get(reverse("equipment:reading-list")).content.decode()
    correct = reverse("equipment:reading-correct", args=[records["reading"].pk])
    assert f'href="{correct}' not in readings  # no correction link for a viewer
