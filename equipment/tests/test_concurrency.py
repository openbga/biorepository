"""Equipment services under real concurrency: two threads, each with its own connection.

The thread named "first" is held after its writes and audit event, before commit, while "second"
runs; `pg_blocking_pids` proves "second" waits on the equipment row lock, then revalidates.
"""

import threading
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from equipment import services
from equipment.models import (
    AffectedSpecimen,
    Excursion,
    ExcursionEvent,
    LN2Entry,
    ReadingImportCommit,
    ServiceEvent,
    TemperatureReading,
)
from specimens import services as specimen_services
from specimens.models import Hold
from specimens.tests.test_concurrency import HoldFirst as HoldSpecimenFirst
from specimens.tests.test_concurrency import race, run

from .conftest import ago, csv_file, make_user, place, register

pytestmark = pytest.mark.django_db(transaction=True)


class HoldFirst:
    """Hold the thread named "first" in equipment.services.record_event until released."""

    def __init__(self, monkeypatch):
        self.reached, self.release = threading.Event(), threading.Event()
        real = services.record_event

        def held(**kwargs):
            event = real(**kwargs)
            if threading.current_thread().name == "first" and not self.reached.is_set():
                self.reached.set()
                assert self.release.wait(15)
            return event

        monkeypatch.setattr(services, "record_event", held)


def codes(outcome):
    assert isinstance(outcome, ValidationError), outcome
    if hasattr(outcome, "error_dict"):
        return {e.code for errors in outcome.error_dict.values() for e in errors}
    return {error.code for error in outcome.error_list}


def test_two_people_recording_the_same_reading_leave_one(people, tank, monkeypatch):
    at = ago(30)

    def record(actor):
        return lambda: services.record_reading(
            actor=actor,
            equipment_id=tank.pk,
            measured_at=at,
            value=Decimal("-180.00"),
            probe_position="Top of rack",
        )

    first, second = race(
        HoldFirst(monkeypatch), record(people["technician"]), record(people["technician2"])
    )
    assert isinstance(first, TemperatureReading)
    assert codes(second) == {"unique"}
    assert TemperatureReading.objects.filter(equipment=tank).count() == 1


def test_import_waits_for_monitor_retirement_and_rechecks_it(people, tank, monitor, monkeypatch):
    technician, manager = people["technician"], people["manager"]
    batch = services.validate_reading_import(
        actor=technician,
        equipment_id=tank.pk,
        file=csv_file(
            "measured_at,temperature_c,device\n"
            f"{ago(40).isoformat()},-182.00,\n"
            f"{ago(30).isoformat()},-181.00,{monitor.code}\n"
        ),
    )
    assert batch.is_valid

    def retire():
        return services.change_status(
            actor=manager,
            equipment_id=monitor.pk,
            expected_revision=monitor.revision,
            status="retired",
            occurred_at=ago(10),
            reason="Equipment review",
        )

    def commit():
        return services.commit_reading_import(
            actor=technician, batch_id=batch.pk, reason="Download"
        )

    first, second = race(HoldFirst(monkeypatch), retire, commit)
    assert first.status == "retired"
    assert codes(second) == {"invalid_import"} and "Row 3" in str(second)
    assert not batch.readings.exists()
    assert not ReadingImportCommit.objects.filter(batch=batch).exists()

    monitor.refresh_from_db()
    services.change_status(
        actor=manager,
        equipment_id=monitor.pk,
        expected_revision=monitor.revision,
        status="out_of_service",
        occurred_at=ago(5),
        reason="Retirement corrected during equipment review",
    )
    assert commit().reading_count == 2
    assert list(batch.readings.order_by("measured_at").values_list("device_id", flat=True)) == [
        None,
        monitor.pk,
    ]


def test_two_reviewers_closing_one_excursion_leave_one_close(people, world, tank, monkeypatch):
    excursion = services.open_excursion(
        actor=people["technician"],
        equipment_id=tank.pk,
        started_at=ago(50),
        ended_at=ago(40),
        detection="alarm",
        cause="Fill valve stuck",
        action="Valve freed, tank refilled",
        impact="No boxes above the warm zone",
    )
    services.submit_excursion(
        actor=people["technician"], excursion_id=excursion.pk, expected_revision=1
    )
    second_manager = make_user("eq-manager-2", "manager")

    def close(actor):
        return lambda: services.close_excursion(
            actor=actor, excursion_id=excursion.pk, expected_revision=2, note="Reviewed"
        )

    first, second = race(HoldFirst(monkeypatch), close(people["manager"]), close(second_manager))
    assert isinstance(first, Excursion)
    assert codes(second) == {"stale_revision"}
    assert ExcursionEvent.objects.filter(excursion=excursion, kind="closed").count() == 1
    assert AffectedSpecimen.objects.filter(excursion=excursion).count() == 0


def test_two_corrections_of_one_entry_leave_one(people, tank, monkeypatch):
    entry = services.record_ln2(
        actor=people["technician"],
        equipment_id=tank.pk,
        kind="level",
        occurred_at=ago(20),
        level=Decimal("30.0"),
    )

    def correct(actor, level):
        return lambda: services.correct_ln2(
            actor=actor, entry_id=entry.pk, reason="Misread the dipstick", level=Decimal(level)
        )

    first, second = race(
        HoldFirst(monkeypatch), correct(people["manager"], "31.0"), correct(people["admin"], "32.0")
    )
    assert isinstance(first, LN2Entry)
    assert codes(second) == {"invalid_transition"}
    assert LN2Entry.objects.filter(corrects=entry).count() == 1
    assert ServiceEvent.objects.count() == 0


def test_linked_service_row_stays_visible_if_another_entry_commits_during_the_read(
    client, people, tank
):
    technician = people["technician"]
    values = {
        "kind": "repair",
        "performed_on": timezone.localdate(),
        "performed_by": technician,
        "outcome": "completed",
    }
    target = ServiceEvent.objects.create(
        equipment=tank, recorded_by=technician, recorded_at=ago(60), **values
    )
    ServiceEvent.objects.bulk_create(
        ServiceEvent(equipment=tank, recorded_by=technician, **values) for _ in range(49)
    )
    bookmark = reverse(
        "equipment:equipment-detail",
        args=[tank.pk],
        query={"service_page": f"event-{target.pk}"},
        fragment=f"service-{target.pk}",
    )
    client.force_login(people["viewer"])
    outcomes = {}

    def append():
        return services.record_service_event(actor=technician, equipment_id=tank.pk, **values)

    def append_after_rank_count(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        # Commit on another connection after counting the rows ahead of the target,
        # before the page's SELECT reads its rows.
        if (
            not outcomes
            and sql.startswith("SELECT COUNT(")
            and 'FROM "equipment_serviceevent"' in sql
            and '"performed_on" >' in sql
        ):
            writer = run("writer", append, outcomes, {})
            writer.join(15)
            assert isinstance(outcomes.get("writer"), ServiceEvent), outcomes
        return result

    with connection.execute_wrapper(append_after_rank_count):
        response = client.get(bookmark)
    assert "writer" in outcomes
    assert response.status_code == 200
    assert f'id="service-{target.pk}"'.encode() in response.content


def excursion_hold_setup(people, world, tank):
    technician = people["technician"]
    specimen = register(technician, world)
    place(technician, specimen, world.position("A1"), occurred_at=ago(250))
    specimen.refresh_from_db()
    excursion = services.open_excursion(
        actor=technician,
        equipment_id=tank.pk,
        started_at=ago(200),
        ended_at=ago(100),
        detection="alarm",
        cause="Synthetic probe event",
        action="Probe checked",
        impact="Review affected material",
    )

    def place_holds():
        return services.place_excursion_holds(
            actor=technician,
            excursion_id=excursion.pk,
            expected_revision=excursion.revision,
            specimen_ids=[specimen.pk],
            specimen_revisions={specimen.pk: specimen.revision},
            scope="use",
            reason="Review affected stock",
        )

    return excursion, specimen, place_holds


def test_concurrent_excursion_hold_batches_leave_one_and_reject_replay(
    people, world, tank, monkeypatch
):
    excursion, specimen, place_holds = excursion_hold_setup(people, world, tank)
    first, second = race(HoldFirst(monkeypatch), place_holds, place_holds)
    assert isinstance(first, list) and len(first) == 1
    assert codes(second) == {"stale_revision"}
    assert Hold.objects.filter(specimen=specimen).count() == 1
    assert ExcursionEvent.objects.filter(excursion=excursion, kind="note").count() == 1


def test_excursion_batch_waits_for_specimen_mutation_and_rechecks_reviewed_revision(
    people, world, tank, monkeypatch
):
    excursion, specimen, place_holds = excursion_hold_setup(people, world, tank)

    def other_hold():
        return specimen_services.place_hold(
            actor=people["technician2"],
            specimen_id=specimen.pk,
            expected_revision=specimen.revision,
            scope="disposal",
            occurred_at=ago(50),
            reason="Separate manual review",
        )

    first, second = race(HoldSpecimenFirst(monkeypatch), other_hold, place_holds)
    assert isinstance(first, Hold)
    assert codes(second) == {"stale_revision"}
    assert Hold.objects.filter(specimen=specimen).count() == 1
    assert not ExcursionEvent.objects.filter(excursion=excursion, kind="note").exists()


def test_excursion_batch_waits_for_close_without_lock_cycle(people, world, tank, monkeypatch):
    excursion, specimen, _ = excursion_hold_setup(people, world, tank)
    excursion = services.submit_excursion(
        actor=people["technician"],
        excursion_id=excursion.pk,
        expected_revision=excursion.revision,
    )

    def close():
        return services.close_excursion(
            actor=people["manager"],
            excursion_id=excursion.pk,
            expected_revision=excursion.revision,
            note="Reviewed",
        )

    def place_holds():
        return services.place_excursion_holds(
            actor=people["technician"],
            excursion_id=excursion.pk,
            expected_revision=excursion.revision,
            specimen_ids=[specimen.pk],
            specimen_revisions={specimen.pk: specimen.revision},
            scope="use",
            reason="Review stock",
        )

    first, second = race(HoldFirst(monkeypatch), close, place_holds)
    assert isinstance(first, Excursion)
    assert codes(second) == {"stale_revision"}
    assert not Hold.objects.exists()
