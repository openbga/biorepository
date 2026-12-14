"""Recording and completing random location checks (8.3, part 2), and linking deviations."""

import random
import threading
import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections, connection
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from quality import deviation_services
from quality import location_check_services as services
from quality.models import Deviation, LocationCheckFinalization
from specimens import services as specimen_services
from specimens.models import CustodyEvent, QuantityEntry, Specimen
from specimens.tests.conftest import (
    ago,
    ask_disposal,
    check_in,
    check_out,
    decide,
    execute,
    fresh,
    gate_revision,
    hold,
    move_box,
    occ_rev,
    place,
    register,
    release,
    stored,
)
from storage import queries as storage_queries
from storage import services as storage
from storage.models import MoveEvent, MoveMember, Occupancy, StorageGate

from .test_location_checks import REASON, create, second_unit  # noqa: F401

pytestmark = pytest.mark.django_db


def found_all(check, **overrides):
    """Every sampled specimen found at its position, except the given accessions."""
    results = {}
    for row in check.specimens:
        entry = {"result": "found", "observed_location": "", "explanation": ""}
        entry.update(overrides.get(row["accession"], {}))
        results[row["specimen_id"]] = entry
    return results


def complete(people, check, results=None, actor="technician", reason="All checked"):
    return services.complete_location_check(
        actor=people[actor],
        check_id=check.pk,
        results=found_all(check) if results is None else results,
        reason=reason,
    )


def inventory():
    """Everything a completion must leave alone: claims, specimens, custody, stock, moves."""
    return {
        "claims": sorted(
            Occupancy.objects.values_list("pk", "position_id", "revision", "last_occurred_at")
        ),
        "specimens": sorted(
            Specimen.objects.values_list(
                "pk", "status", "quantity_on_hand", "revision", "custodian", "open_checkout"
            )
        ),
        "custody": CustodyEvent.objects.count(),
        "quantities": QuantityEntry.objects.count(),
        "moves": MoveEvent.objects.count(),
        "gate": StorageGate.objects.get(pk=1).revision,
    }


@pytest.fixture
def sampled(people, world):
    """A check of three specimens: two in BOX-001 (A1, B2), one in BOX-002 (A1)."""
    tech = people["technician"]
    a = stored(tech, world, "A1")
    b = stored(tech, world, "B2")
    c = register(tech, world)
    place(tech, c, world.position("A1", world.box2))
    check = create(people, requested=3)
    return check, fresh(a), fresh(b), fresh(c)


def test_completion_freezes_every_result_and_changes_no_inventory(people, sampled):
    check, a, b, c = sampled
    before = inventory()
    results = found_all(
        check,
        **{
            b.accession: {"result": "not_found", "explanation": "Box searched twice; not there."},
            c.accession: {
                "result": "elsewhere",
                "observed_location": " BOX-002 C3 ",
                "explanation": "Swapped with the neighbouring tube.",
            },
        },
    )
    complete(people, check, results, reason="Monthly check done")

    assert inventory() == before
    check = services.get_location_check(actor=people["viewer"], check_id=check.pk)
    final = check.finalization
    assert (check.status, final.actor, final.reason) == (
        "completed",
        people["technician"],
        "Monthly check done",
    )
    assert final.counts == {"found": 1, "elsewhere": 1, "not_found": 1, "label": 0}
    by_accession = {row["accession"]: row for row in final.results}
    assert [row["accession"] for row in final.results] == [r["accession"] for r in check.specimens]
    assert by_accession[a.accession] == {
        "specimen_id": str(a.pk),
        "accession": a.accession,
        "expected": "VP-01 / T-01 / T-01-S1 / BOX-001 / A1",
        "result": "found",
        "observed_location": "",
        "explanation": "",
    }
    assert by_accession[c.accession]["observed_location"] == "BOX-002 C3"
    assert by_accession[b.accession]["explanation"] == "Box searched twice; not there."
    event = AuditEvent.objects.get(action="quality.location_check_completed")
    assert (event.actor, event.reason, event.object_id) == (
        people["technician"],
        "Monthly check done",
        str(check.pk),
    )
    assert event.after == {
        "finalization": final.pk,
        "counts": final.counts,
        "discrepancies": {b.accession: "not_found", c.accession: "elsewhere"},
    }
    assert services.discrepancy_count(final.counts) == 2


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"result": "not_found"}, "Explain the discrepancy"),
        ({"result": "label", "explanation": "   "}, "Explain the discrepancy"),
        ({"result": "elsewhere", "explanation": "Moved"}, "Record where"),
        ({"result": "found", "observed_location": "BOX-002 A1"}, "Clear where"),
        ({"result": "lost", "explanation": "?"}, "Choose what was found"),
        ({"result": ""}, "Choose what was found"),
        ({"result": "not_found", "explanation": "x" * 4001}, "at most 4,000"),
        (
            {"result": "elsewhere", "observed_location": "x" * 201, "explanation": "y"},
            "at most 200",
        ),
    ],
)
def test_each_discrepancy_needs_an_explanation(people, sampled, entry, message):
    check, a, *_ = sampled
    with pytest.raises(ValidationError) as caught:
        complete(people, check, found_all(check, **{a.accession: entry}))
    assert message in " ".join(caught.value.messages)
    assert not LocationCheckFinalization.objects.exists()
    assert not AuditEvent.objects.filter(action="quality.location_check_completed").exists()


def test_every_sampled_specimen_needs_exactly_one_result(people, sampled):
    check, a, *_ = sampled
    partial = found_all(check)
    partial.pop(str(a.pk))
    extra = {**found_all(check), "00000000-0000-0000-0000-000000000000": {"result": "found"}}
    for results in (partial, extra, {}, [], None, {str(a.pk): "found"}):
        with pytest.raises(ValidationError, match="every sampled specimen"):
            services.complete_location_check(
                actor=people["technician"], check_id=check.pk, results=results, reason="Done"
            )
    with pytest.raises(ValidationError):
        complete(people, check, reason="  ")
    assert not LocationCheckFinalization.objects.exists()


def test_a_finalized_check_cannot_be_completed_again(people, sampled):
    check, *_ = sampled
    services.cancel_location_check(actor=people["manager"], check_id=check.pk, reason="Wrong day")
    with pytest.raises(ValidationError) as caught:
        complete(people, check)
    assert caught.value.code == "invalid_transition"
    other = create(people, requested=3)
    complete(people, other)
    with pytest.raises(ValidationError) as caught:
        complete(people, other)
    assert caught.value.code == "invalid_transition"
    with pytest.raises(ValidationError):
        services.cancel_location_check(actor=people["manager"], check_id=other.pk, reason="No")
    assert LocationCheckFinalization.objects.get(location_check=other).outcome == "completed"


def refused(people, check):
    with pytest.raises(services.StaleCheck) as caught:
        complete(people, check)
    assert caught.value.code == "stale_snapshot"
    assert not LocationCheckFinalization.objects.exists()
    return caught.value


def test_completion_is_refused_and_names_specimens_after_a_container_above_their_box_moves(
    people, world, sampled
):
    check, a, b, c = sampled
    # The tower's shelf 1 holds BOX-001 (a, b) and BOX-002 (c); move shelf 2 (empty) first:
    # an unrelated container move leaves the check usable.
    world.shelf2.refresh_from_db()
    storage.move_container(
        actor=people["manager"],
        kind="node",
        object_id=world.shelf2.pk,
        expected_revision=world.shelf2.revision,
        expected_gate_revision=gate_revision(),
        target_kind="unit",
        target_id=world.unit.pk,
        target_slot=3,
        occurred_at=timezone.now(),
        reason="Empty shelf moved",
    )
    assert services.affected_specimens(actor=people["viewer"], check=check) == []
    move_box(people["manager"], world.box2, world.shelf2)  # c's box moves
    world.shelf1.refresh_from_db()
    storage.move_container(
        actor=people["manager"],
        kind="node",
        object_id=world.shelf1.pk,
        expected_revision=world.shelf1.revision,
        expected_gate_revision=gate_revision(),
        target_kind="unit",
        target_id=world.unit.pk,
        target_slot=2,
        occurred_at=timezone.now(),
        reason="Shelf moved out of the tower",
    )
    error = refused(people, check)
    expected = [row["accession"] for row in check.specimens]
    assert error.affected == expected
    assert set(expected) == {a.accession, b.accession, c.accession}
    assert all(accession in error.messages[0] for accession in expected)
    assert "Cancel this check and start a new one" in error.messages[0]


def test_completion_is_refused_after_a_box_is_moved_away_and_back_with_a_backdated_time(
    people, world, sampled
):
    check, a, b, c = sampled
    frozen = {row["accession"]: row["location"] for row in check.specimens}
    move_box(people["manager"], world.box, world.shelf2, occurred_at=ago(30))
    move_box(people["manager"], world.box, world.shelf1, slot=1, occurred_at=ago(20))
    # Back where it was, and both moves claim times before the draw.
    assert MoveEvent.objects.filter(occurred_at__lt=check.created_at, box=world.box).count() == 2
    now = storage_queries.locations(
        actor=people["viewer"], occupancy_ids=[fresh(a).occupancy_id, fresh(b).occupancy_id]
    )
    assert now[fresh(a).occupancy_id] == frozen[a.accession]
    assert now[fresh(b).occupancy_id] == frozen[b.accession]
    error = refused(people, check)
    assert error.affected == [a.accession, b.accession]  # c's box did not move


def test_renaming_a_unit_leaves_the_check_usable_but_a_changed_code_does_not(
    people, world, sampled
):
    """Names describe a unit and are not compared. Codes change only through maintenance
    outside the services (the services never change them); the frozen path is then wrong."""
    check, a, b, c = sampled
    world.unit.refresh_from_db()
    storage.edit_storage_definition(
        actor=people["manager"],
        kind="unit",
        object_id=world.unit.pk,
        expected_revision=world.unit.revision,
        values={"name": "Tank VP-01 (renamed)"},
        reason="Clearer name",
    )
    assert services.affected_specimens(actor=people["viewer"], check=check) == []
    type(world.box2).objects.filter(pk=world.box2.pk).update(code="BOX-902")
    assert services.affected_specimens(actor=people["viewer"], check=check) == [c.accession]


@pytest.mark.parametrize(
    "change",
    [
        "hold_placed",
        "hold_released",
        "disposal_requested",
        "disposal_refused",
        "custody_transferred",
        "quantity_adjusted",
    ],
)
def test_changes_that_leave_a_specimen_in_place_leave_the_check_completable(
    people, sampled, change
):
    """A hold, a disposal request and the like raise the storage key's revision but record no
    movement: the specimen is still at its expected location, so the check completes."""
    check, a, *_ = sampled
    tech, manager = people["technician"], people["manager"]
    row = next(r for r in check.specimens if r["accession"] == a.accession)
    if change in ("hold_placed", "hold_released"):
        held = hold(tech, a)
        if change == "hold_released":
            release(manager, held)
    elif change in ("disposal_requested", "disposal_refused"):
        disposal = ask_disposal(tech, a)
        if change == "disposal_refused":
            decide(people["approver"], disposal, decision="reject", reason="Still needed")
    elif change == "custody_transferred":
        specimen_services.transfer_custody(
            actor=tech,
            specimen_id=a.pk,
            expected_revision=fresh(a).revision,
            expected_occupancy_revision=occ_rev(a),
            recipient_id=manager.pk,
            destination="",
            occurred_at=ago(5),
            reason="Shift handover",
        )
    else:
        specimen_services.adjust_quantity(
            actor=manager,
            specimen_id=a.pk,
            expected_revision=fresh(a).revision,
            delta="-0.100000",
            supplied_text="",
            occurred_at=ago(5),
            reason="Recount",
        )
    claim = Occupancy.objects.get(pk=row["occupancy_id"])
    assert claim.revision > row["occupancy_revision"]  # the change did touch the storage key
    assert str(claim.position_id) == row["position_id"]
    assert not MoveMember.objects.filter(
        occupancy=claim, event__recorded_at__gte=check.created_at
    ).exists()

    assert services.affected_specimens(actor=people["viewer"], check=check) == []
    complete(people, check)
    assert LocationCheckFinalization.objects.get(location_check=check).outcome == "completed"


@pytest.mark.parametrize("change", ["relocated", "checked_out", "disposed", "shelf_moved"])
def test_location_changes_are_caught_without_the_recorded_time_rule(people, world, sampled, change):
    """The position and path rules on their own. The change is recorded by a server whose clock
    is behind the draw's, so its recorded time falls before the draw and the recorded-move rule
    misses it; the specimen is still named because it is no longer where the check expects."""
    check, a, b, c = sampled
    tech = people["technician"]
    behind = check.created_at - timedelta(minutes=1)
    with patch("django.utils.timezone.now", return_value=behind):
        if change == "relocated":
            specimen_services.relocate_specimen(
                actor=tech,
                specimen_id=a.pk,
                expected_revision=fresh(a).revision,
                expected_occupancy_revision=occ_rev(a),
                position_id=world.position("C3").pk,
                occurred_at=behind,
                reason="Consolidating",
            )
        elif change == "checked_out":
            check_out(tech, a, tech, occurred_at=behind)
        elif change == "disposed":
            disposal = ask_disposal(tech, a)
            decide(people["approver"], disposal)
            execute(tech, disposal, occurred_at=behind)
        else:
            world.shelf1.refresh_from_db()
            storage.move_container(
                actor=people["manager"],
                kind="node",
                object_id=world.shelf1.pk,
                expected_revision=world.shelf1.revision,
                expected_gate_revision=gate_revision(),
                target_kind="unit",
                target_id=world.unit.pk,
                target_slot=2,
                occurred_at=behind,
                reason="Shelf moved out of the tower",
            )
    assert MoveMember.objects.filter(occupancy_id=a.occupancy_id).count() == 2  # placed, changed
    assert not MoveMember.objects.filter(event__recorded_at__gte=check.created_at).exists()
    expected = (
        [row["accession"] for row in check.specimens] if change == "shelf_moved" else [a.accession]
    )
    assert refused(people, check).affected == expected


@pytest.mark.parametrize("change", ["relocated", "away_and_back", "checked_out", "disposed"])
def test_specimen_changes_since_the_draw_refuse_completion(people, world, sampled, change):
    check, a, b, c = sampled
    tech = people["technician"]
    if change == "relocated":
        storage_specimen = fresh(a)
        specimen_services.relocate_specimen(
            actor=tech,
            specimen_id=a.pk,
            expected_revision=storage_specimen.revision,
            expected_occupancy_revision=storage_specimen.occupancy.revision,
            position_id=world.position("C3").pk,
            occurred_at=timezone.now(),
            reason="Consolidating",
        )
    elif change == "away_and_back":
        check_out(tech, a, tech, occurred_at=ago(40))
        check_in(tech, a, world.position("A1"), occurred_at=ago(35))
    elif change == "checked_out":
        check_out(tech, a, tech)
    else:
        disposal = ask_disposal(tech, a)
        decide(people["approver"], disposal)
        execute(tech, disposal)
    assert refused(people, check).affected == [a.accession]


def test_movement_of_other_specimens_leaves_the_check_usable(people, world, sampled):
    check, *_ = sampled
    tech = people["technician"]
    neighbour = stored(tech, world, "C1")  # same box, not sampled
    check_out(tech, neighbour, tech)
    check_in(tech, neighbour, world.position("C2"))
    complete(people, check)
    assert fresh(neighbour).occupancy.position == world.position("C2")


def test_audit_event_failure_rolls_back_completion(people, sampled):
    check, *_ = sampled
    with patch("quality.location_check_services.record_event", side_effect=RuntimeError("x")):
        with pytest.raises(RuntimeError):
            complete(people, check)
    assert not LocationCheckFinalization.objects.exists()
    complete(people, check)
    assert LocationCheckFinalization.objects.get().outcome == "completed"


@pytest.mark.parametrize("role", ["nobody", "bare_superuser", "viewer"])
def test_completion_and_recheck_enforce_roles_in_the_service(people, sampled, role):
    check, *_ = sampled
    actor = people["nobody"] if role == "bare_superuser" else people[role]
    if role == "bare_superuser":
        actor.is_superuser = True
        actor.save()
    with pytest.raises(PermissionDenied):
        services.complete_location_check(
            actor=actor, check_id=check.pk, results=found_all(check), reason="Try"
        )
    if role == "viewer":
        assert services.affected_specimens(actor=actor, check=check) == []
    else:
        with pytest.raises(PermissionDenied):
            services.affected_specimens(actor=actor, check=check)
    assert not LocationCheckFinalization.objects.exists()


def post_data(check, **rows):
    data = {"reason": "Checked at the freezer"}
    for index, row in enumerate(check.specimens):
        entry = rows.get(row["accession"], {"result": "found"})
        data[f"result_{index}"] = entry.get("result", "")
        data[f"observed_{index}"] = entry.get("observed_location", "")
        data[f"explanation_{index}"] = entry.get("explanation", "")
    return data


def test_complete_page_refuses_viewers_and_role_less_accounts(client, people, sampled):
    check, *_ = sampled
    url = reverse("quality:location-check-complete", args=[check.pk])
    for who in ("viewer", "nobody"):
        client.force_login(people[who])
        assert client.get(url).status_code == 403
        assert client.post(url, post_data(check)).status_code == 403
    assert not LocationCheckFinalization.objects.exists()
    client.force_login(people["viewer"])
    page = client.get(reverse("quality:location-check-detail", args=[check.pk])).content.decode()
    new_deviation = reverse("quality:deviation-create", query={"location_check": check.pk})
    assert url not in page and new_deviation.replace("&", "&amp;") not in page


def test_complete_page_keeps_input_on_errors_then_completes(client, people, sampled):
    check, a, b, c = sampled
    url = reverse("quality:location-check-complete", args=[check.pk])
    detail = reverse("quality:location-check-detail", args=[check.pk])
    client.force_login(people["technician"])
    page = client.get(detail).content.decode()
    assert url in page
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert all(accession in html for accession in (a.accession, b.accession, c.accession))
    assert "Not yet recorded" in html and 'selected value="found"' not in html

    data = post_data(
        check,
        **{
            b.accession: {"result": "not_found"},
            c.accession: {"result": "elsewhere", "explanation": "Seen next door"},
        },
    )
    response = client.post(url, data)
    assert response.status_code == 200
    form = response.context["form"]
    index = {row["accession"]: i for i, row in enumerate(check.specimens)}
    assert form.errors[f"explanation_{index[b.accession]}"] == ["Explain the discrepancy."]
    assert form.errors[f"observed_{index[c.accession]}"] == ["Record where it was found."]
    assert "Seen next door" in response.content.decode()
    assert not LocationCheckFinalization.objects.exists()

    data[f"explanation_{index[b.accession]}"] = "Searched the box and its neighbours."
    data[f"observed_{index[c.accession]}"] = "BOX-002 B1"
    response = client.post(url, data)
    assert response.status_code == 302 and response["Location"] == detail
    page = client.get(detail).content.decode()
    assert "Completed" in page and "Not found" in page and "BOX-002 B1" in page
    assert "Searched the box and its neighbours." in page
    assert response.wsgi_request is not None
    assert client.get(detail).context["discrepancies"] == 2
    blocked = client.get(url)
    assert "already finalized" in blocked.content.decode()
    assert "Complete check</button>" not in blocked.content.decode()


def test_complete_page_names_affected_specimens_and_offers_cancel(client, people, world, sampled):
    check, a, b, c = sampled
    url = reverse("quality:location-check-complete", args=[check.pk])
    client.force_login(people["technician"])
    data = post_data(check)
    move_box(people["manager"], world.box2, world.shelf2)
    for response in (client.get(url), client.post(url, data)):
        html = response.content.decode()
        assert response.status_code == 200
        assert "Storage changed for 1 sampled specimen since the draw" in html
        assert c.accession in response.context["affected"]
        assert response.context["affected"] == [c.accession]
        assert reverse("quality:location-check-cancel", args=[check.pk]) in html
        assert "Complete check</button>" not in html
    assert not LocationCheckFinalization.objects.exists()


def test_complete_page_reports_a_change_committed_after_it_opened(client, people, world, sampled):
    """The form was clean when opened; the service's recheck under the lock still names the
    specimen when the POST arrives after a move."""
    check, a, b, c = sampled
    url = reverse("quality:location-check-complete", args=[check.pk])
    client.force_login(people["technician"])
    real = services.affected_specimens
    calls = []

    def first_clean(*, actor, check):
        calls.append(1)
        return [] if len(calls) == 1 else real(actor=actor, check=check)

    move_box(people["manager"], world.box2, world.shelf2)
    with patch.object(services, "affected_specimens", side_effect=first_clean):
        response = client.post(url, post_data(check))
    assert response.context["affected"] == [c.accession]
    assert "Storage changed for 1 sampled specimen" in response.content.decode()
    assert not LocationCheckFinalization.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_completion_waits_for_the_storage_gate_and_sees_the_move(people, world):
    """A box move holding the storage gate commits first; completion then names the specimen."""
    tech = people["technician"]
    a = stored(tech, world, "A1")
    check = create(people, requested=1, rng=random.Random(1))
    holding = threading.Event()
    result = {}

    def move_while_holding_gate():
        close_old_connections()
        try:
            with storage.operation():
                storage.lock_gate()
                holding.set()
                time.sleep(0.5)
                move_box(people["manager"], world.box, world.shelf2)
        finally:
            connection.close()

    def finish():
        close_old_connections()
        try:
            holding.wait(timeout=10)
            try:
                complete(people, check)
            except services.StaleCheck as exc:
                result["affected"] = exc.affected
            else:
                result["completed"] = True
        finally:
            connection.close()

    threads = [threading.Thread(target=move_while_holding_gate), threading.Thread(target=finish)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert result == {"affected": [a.accession]}
    assert not LocationCheckFinalization.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_move_waits_for_a_completion_holding_the_gate(people, world):
    """Completion holds the storage gate until it commits, so a move queued behind it cannot
    slip in between the recheck and the saved results."""
    tech = people["technician"]
    stored(tech, world, "A1")
    check = create(people, requested=1, rng=random.Random(1))
    started = threading.Event()
    order = []
    real = services._results

    def slow_results(check, results):
        started.set()
        time.sleep(0.5)
        order.append("results validated")
        return real(check, results)

    def finish():
        close_old_connections()
        try:
            with patch.object(services, "_results", side_effect=slow_results):
                complete(people, check)
            order.append("completed")
        finally:
            connection.close()

    def move():
        close_old_connections()
        try:
            started.wait(timeout=10)
            move_box(people["manager"], world.box, world.shelf2)
            order.append("moved")
        finally:
            connection.close()

    threads = [threading.Thread(target=finish), threading.Thread(target=move)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert order == ["results validated", "completed", "moved"]
    assert LocationCheckFinalization.objects.get().outcome == "completed"


# --- deviation link ------------------------------------------------------------------------


def deviation_values(**extra):
    return {
        "title": "Synthetic tube not found at location check",
        "occurred_at": timezone.now(),
        "description": "One sampled tube was not at its position (synthetic).",
        **extra,
    }


def test_a_deviation_links_to_the_check_and_the_check_shows_it(client, people, sampled):
    check, a, *_ = sampled
    complete(
        people,
        check,
        found_all(check, **{a.accession: {"result": "not_found", "explanation": "Not there"}}),
    )
    deviation = deviation_services.create_deviation(
        actor=people["manager"],
        values=deviation_values(location_check_id=check.pk),
        reason="Raised from the location check",
    )
    assert deviation.location_check == check
    assert list(check.deviations.all()) == [deviation]
    event = deviation.events.get()
    assert event.changes["location_check_id"] == [None, check.pk]

    client.force_login(people["viewer"])
    page = client.get(reverse("quality:location-check-detail", args=[check.pk])).content.decode()
    assert reverse("quality:deviation-detail", args=[deviation.pk]) in page
    assert deviation.number in page and deviation.title in page
    page = client.get(reverse("quality:deviation-detail", args=[deviation.pk])).content.decode()
    assert reverse("quality:location-check-detail", args=[check.pk]) in page
    assert check.number in page

    deviation = deviation_services.update_deviation(
        actor=people["manager"],
        deviation_id=deviation.pk,
        expected_revision=deviation.revision,
        values={"location_check_id": None},
        reason="Linked by mistake",
    )
    assert deviation.events.last().changes["location_check_id"] == [check.pk, None]
    history = client.get(reverse("quality:deviation-detail", args=[deviation.pk]))
    assert check.number in history.content.decode()  # the history keeps the earlier link
    assert not check.deviations.exists()


def test_a_deviation_cannot_link_a_missing_check(people):
    with pytest.raises((ValidationError, Exception)):
        deviation_services.create_deviation(
            actor=people["manager"],
            values=deviation_values(location_check_id=999999),
            reason="Bad link",
        )
    assert not Deviation.objects.exists()


def test_new_deviation_from_the_check_opens_with_the_check_linked(client, people, sampled):
    check, *_ = sampled
    client.force_login(people["manager"])
    detail = client.get(reverse("quality:location-check-detail", args=[check.pk]))
    create_url = reverse("quality:deviation-create", query={"location_check": check.pk})
    assert create_url.replace("&", "&amp;") in detail.content.decode()
    response = client.get(create_url)
    assert response.context["form"]["location_check"].value() == check.pk
    data = {
        "title": "Synthetic label unreadable at check",
        "occurred_at": timezone.localtime().strftime("%Y-%m-%d %H:%M"),
        "description": "Label smudged (synthetic).",
        "location_check": check.pk,
        "reason": "Raised from the check",
    }
    response = client.post(reverse("quality:deviation-create"), data)
    assert response.status_code == 302, response.context["form"].errors
    assert Deviation.objects.get().location_check == check
    client.force_login(people["viewer"])
    assert client.get(create_url).status_code == 403


def test_demo_seed_completes_a_check_from_two_units_and_links_a_deviation(
    people,
    world,
    second_unit,  # noqa: F811 -- the fixture imported above
):
    from quality import seed as quality_seed

    tech = people["technician"]
    for label in ("A1", "A2", "A3", "B1", "B2", "B3"):
        stored(tech, world, label)
    for label in ("A1", "A2", "A3", "B1", "B2"):
        specimen = register(tech, world)
        place(tech, specimen, second_unit.box.positions.get(label=label))
    before = inventory()
    quality_seed._location_checks(manager=people["manager"], technician=tech)
    after = inventory()
    assert after == before
    done, open_check = sorted(
        services.location_checks(actor=people["viewer"]), key=lambda check: check.pk
    )
    assert (done.status, open_check.status) == ("completed", "open")
    assert done.requested == 10 and done.pool_size == 11
    assert {unit["code"] for unit in done.scope["units"]} == {"VP-01", "MF-02"}
    assert done.finalization.actor == tech
    assert done.finalization.counts == {"found": 9, "elsewhere": 0, "not_found": 1, "label": 0}
    deviation = done.deviations.get()
    assert deviation.created_by == people["manager"]
    missing = next(r for r in done.finalization.results if r["result"] == "not_found")
    assert missing["explanation"] and missing["accession"] in deviation.description
    assert open_check.requested == 10 and open_check.scope["units"] == []
