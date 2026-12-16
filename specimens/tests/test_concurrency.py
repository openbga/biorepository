"""Specimen services under real concurrency: two threads, each with its own connection.

The thread named "first" is held inside its transaction (after its writes and audit event, before
commit) while "second" runs; PostgreSQL's `pg_blocking_pids` confirms "second" waits on the lock
the first one holds (the StorageGate), then "first" commits and "second" revalidates.
"""

import csv
import io
import threading
import time

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import services
from specimens.models import (
    DisposalDecision,
    OutputRecord,
    Participant,
    Specimen,
    SpecimenIdentifier,
)
from storage import services as storage
from storage.models import MoveEvent, Occupancy

from .conftest import (
    ago,
    ask_disposal,
    catalogue,
    codes,
    fresh,
    gate_revision,
    make_user,
    occ_rev,
    register,
    stored,
)

pytestmark = pytest.mark.django_db(transaction=True)


class HoldFirst:
    """Hold the thread named "first" in specimens.services.record_event until released."""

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


def run(name, fn, outcomes, pids):
    def target():
        try:
            connection.ensure_connection()
            pids[name] = connection.connection.info.backend_pid
            outcomes[name] = fn()
        except Exception as exc:  # the assertions inspect it
            outcomes[name] = exc
        finally:
            connection.close()

    thread = threading.Thread(target=target, name=name, daemon=True)
    thread.start()
    return thread


def blocked(pid):
    with connection.cursor() as cursor:
        cursor.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", [pid])
        return cursor.fetchone()[0]


def race(hold, first, second):
    """Run `first` to the hold point, start `second`, prove it waits, then let both finish."""
    outcomes, pids = {}, {}
    threads = [run("first", first, outcomes, pids)]
    assert hold.reached.wait(15), outcomes.get("first")
    threads.append(run("second", second, outcomes, pids))
    try:
        deadline = time.monotonic() + 10
        while not ("second" in pids and blocked(pids["second"])):
            if time.monotonic() > deadline:
                pytest.fail(f"second did not wait for the first transaction: {outcomes}")
            time.sleep(0.01)
    finally:
        hold.release.set()
        for thread in threads:
            thread.join(30)
    return outcomes["first"], outcomes["second"]


def test_two_specimens_cannot_be_placed_into_the_same_free_position(people, world, monkeypatch):
    t, m = people["technician"], people["manager"]
    one, two = register(t, world), register(m, world)
    target = world.position("C2")
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (one, two)}

    def place(actor, specimen):
        def call():
            revision, occupancy = seen[specimen.pk]
            return services.place_specimen(
                actor=actor,
                specimen_id=specimen.pk,
                expected_revision=revision,
                expected_occupancy_revision=occupancy,
                position_id=target.pk,
                occurred_at=ago(100),
                reason="Stored after processing",
            )

        return call

    first, second = race(HoldFirst(monkeypatch), place(t, one), place(m, two))
    assert isinstance(first, Specimen)
    assert codes(second) == {"occupied"}  # the second one waited, then found the position taken
    assert Occupancy.objects.get(position=target).pk == one.occupancy_id
    assert fresh(two).occupancy.position_id is None
    assert fresh(two).custody.filter(kind="place").count() == 0


def test_two_batches_claiming_the_same_position_cannot_both_succeed(people, world, monkeypatch):
    t, m = people["technician"], people["manager"]
    one, two, three, four = (register(t, world) for _ in range(4))
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (one, two, three, four)}
    shared = world.position("B2")

    def batch(actor, rows):
        def call():
            return services.store_specimens(
                actor=actor,
                box_id=world.box.pk,
                rows=[
                    services.StoreRow(specimen.pk, *seen[specimen.pk], world.position(label).pk)
                    for specimen, label in rows
                ],
                occurred_at=ago(100),
                reason="Stored after processing",
            )

        return call

    first, second = race(
        HoldFirst(monkeypatch),
        batch(t, [(one, "B1"), (two, "B2")]),
        batch(m, [(three, "B2"), (four, "B3")]),
    )
    assert [s.pk for s in first] == [one.pk, two.pk]
    # The second batch waited for the storage lock, then found B2 taken: nothing of it is saved.
    assert codes(second) == {"occupied"}
    assert set(second.error_dict) == {f"{three.pk}:position"}
    assert Occupancy.objects.get(position=shared).pk == two.occupancy_id
    for specimen in (three, four):
        assert fresh(specimen).occupancy.position_id is None
        assert fresh(specimen).custody.filter(kind="place").count() == 0


def _checked_out(actor, world, label):
    specimen = stored(actor, world, label)
    specimen.refresh_from_db()
    services.check_out(
        actor=actor,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        recipient_id=actor.pk,
        destination="Processing bench 2",
        occurred_at=ago(200),
        reason="Aliquoting",
    )
    return fresh(specimen)


def _box_batch(kind, actor, world, rows, seen):
    """A batch check-in or relocation of (specimen, BOX-002 label) rows with the revisions seen."""

    def call():
        common = {"actor": actor, "box_id": world.box2.pk, "occurred_at": ago(100)}
        if kind == "check_in":
            return services.check_in_specimens(
                **common,
                rows=[
                    services.CheckInRow(
                        s.pk, *seen[s.pk], world.position(label, world.box2).pk, False
                    )
                    for s, label in rows
                ],
                recipient_id=actor.pk,
                reason="Returned after aliquoting",
            )
        return services.relocate_specimens(
            **common,
            rows=[
                services.StoreRow(s.pk, *seen[s.pk], world.position(label, world.box2).pk)
                for s, label in rows
            ],
            reason="Consolidating part-empty boxes",
        )

    return call


@pytest.mark.parametrize(
    "kinds",
    [("check_in", "check_in"), ("relocate", "relocate"), ("relocate", "check_in")],
    ids=["two-check-ins", "two-relocations", "relocation-then-check-in"],
)
def test_two_check_in_or_relocation_batches_cannot_claim_the_same_position(
    people, world, monkeypatch, kinds
):
    t, m = people["technician"], people["manager"]
    make = {"check_in": _checked_out, "relocate": stored}
    one, two = (make[kinds[0]](t, world, label) for label in ("A1", "A2"))
    three, four = (make[kinds[1]](m, world, label) for label in ("B1", "B2"))
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (one, two, three, four)}
    before = {s.pk: fresh(s).occupancy.position_id for s in (three, four)}
    shared = world.position("B2", world.box2)
    first, second = race(
        HoldFirst(monkeypatch),
        _box_batch(kinds[0], t, world, [(one, "B1"), (two, "B2")], seen),
        _box_batch(kinds[1], m, world, [(three, "B2"), (four, "B3")], seen),
    )
    assert [s.pk for s in first] == [one.pk, two.pk]
    # The second batch waited for the storage lock, then found B2 taken: nothing of it is saved.
    assert codes(second) == {"occupied"}
    assert set(second.error_dict) == {f"{three.pk}:position"}
    assert Occupancy.objects.get(position=shared).pk == two.occupancy_id
    for specimen in (three, four):
        assert fresh(specimen).occupancy.position_id == before[specimen.pk]
        assert not fresh(specimen).custody.filter(kind__in=("check_in", "relocate")).exists()


@pytest.mark.parametrize("single_first", [True, False], ids=["single-first", "batch-first"])
def test_a_single_placement_and_a_batch_cannot_share_a_position(
    people, world, monkeypatch, single_first
):
    t, m = people["technician"], people["manager"]
    alone, one, two = (register(t, world) for _ in range(3))
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (alone, one, two)}
    shared = world.position("A2")

    def single():
        return services.place_specimen(
            actor=m,
            specimen_id=alone.pk,
            expected_revision=seen[alone.pk][0],
            expected_occupancy_revision=seen[alone.pk][1],
            position_id=shared.pk,
            occurred_at=ago(100),
            reason="Stored after processing",
        )

    def batch():
        return services.store_specimens(
            actor=t,
            box_id=world.box.pk,
            rows=[
                services.StoreRow(s.pk, *seen[s.pk], world.position(label).pk)
                for s, label in ((one, "A1"), (two, "A2"))
            ],
            occurred_at=ago(100),
            reason="Stored after processing",
        )

    calls = (single, batch) if single_first else (batch, single)
    first, second = race(HoldFirst(monkeypatch), *calls)
    # Whichever waited for the storage lock found A2 taken and saved nothing.
    assert codes(second) == {"occupied"}
    if single_first:
        assert isinstance(first, Specimen)
        assert set(second.error_dict) == {f"{two.pk}:position"}
        assert Occupancy.objects.get(position=shared).pk == alone.occupancy_id
        losers = (one, two)
    else:
        assert [s.pk for s in first] == [one.pk, two.pk]
        assert Occupancy.objects.get(position=shared).pk == two.occupancy_id
        losers = (alone,)
    for specimen in losers:
        assert fresh(specimen).occupancy.position_id is None
        assert fresh(specimen).custody.filter(kind="place").count() == 0


def _check_out_batch(actor, specimens, seen):
    def call():
        return services.check_out_specimens(
            actor=actor,
            rows=[services.CheckOutRow(s.pk, *seen[s.pk], True) for s in specimens],
            recipient_id=actor.pk,
            destination="Processing bench 2",
            occurred_at=ago(100),
            reason="Aliquoting",
        )

    return call


def test_a_hold_placed_while_a_batch_check_out_waits_is_caught_under_the_lock(
    people, world, monkeypatch
):
    t, m = people["technician"], people["manager"]
    one, two = stored(t, world, "A1"), stored(t, world, "A2")
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (one, two)}  # when the form opened

    def place_hold():
        return services.place_hold(
            actor=m,
            specimen_id=two.pk,
            expected_revision=seen[two.pk][0],
            scope="use",
            occurred_at=ago(150),
            reason="Quality review",
        )

    first, second = race(HoldFirst(monkeypatch), place_hold, _check_out_batch(t, [one, two], seen))
    assert not isinstance(first, Exception), first
    # The batch waited for the storage lock, then found specimen two changed: nothing is saved.
    assert set(second.error_dict) == {str(two.pk)}
    assert fresh(two).accession in " ".join(second.messages)
    for specimen in (one, two):
        assert fresh(specimen).open_checkout_id is None
        assert fresh(specimen).occupancy.position_id is not None
        assert fresh(specimen).custody.filter(kind="check_out").count() == 0


def test_two_batch_check_outs_of_the_same_specimen_cannot_both_succeed(people, world, monkeypatch):
    t, m = people["technician"], people["manager"]
    one, shared, three = (stored(t, world, label) for label in ("A1", "A2", "A3"))
    seen = {s.pk: (s.revision, occ_rev(s)) for s in (one, shared, three)}
    first, second = race(
        HoldFirst(monkeypatch),
        _check_out_batch(t, [one, shared], seen),
        _check_out_batch(m, [shared, three], seen),
    )
    assert [s.pk for s in first] == [one.pk, shared.pk]
    assert set(second.error_dict) == {str(shared.pk)}
    assert fresh(shared).custody.filter(kind="check_out").count() == 1
    assert fresh(shared).open_checkout.actor_id == t.pk
    assert fresh(three).open_checkout_id is None
    assert fresh(three).custody.filter(kind="check_out").count() == 0


def test_two_concurrent_approvals_leave_one_decision(people, world, monkeypatch):
    t = people["technician"]
    second_approver = make_user("sp-approver-2", "technician", approver=True)
    specimen = stored(t, world)
    request = ask_disposal(t, specimen)
    revision = fresh(specimen).revision

    def approve(actor):
        return lambda: services.decide_disposal(
            actor=actor,
            request_id=request.pk,
            expected_revision=revision,
            decision="approve",
            reason="Checked against the closure notice",
        )

    first, second = race(
        HoldFirst(monkeypatch), approve(people["approver"]), approve(second_approver)
    )
    assert isinstance(first, DisposalDecision)
    assert codes(second) <= {"stale_revision", "invalid_transition"}
    assert DisposalDecision.objects.filter(request=request).count() == 1
    assert DisposalDecision.objects.get(request=request).actor_id == people["approver"].pk


def test_concurrent_registrations_get_distinct_accessions(people, world, monkeypatch):
    t, m = people["technician"], people["manager"]
    first, second = race(
        HoldFirst(monkeypatch), lambda: register(t, world), lambda: register(m, world)
    )
    assert isinstance(first, Specimen) and isinstance(second, Specimen)
    assert first.accession != second.accession
    assert Specimen.objects.count() == 2
    assert len({s.occupancy_id for s in Specimen.objects.all()}) == 2


def test_a_failed_concurrent_transaction_leaves_nothing_behind(people, world, monkeypatch):
    t = people["technician"]
    target = world.position("C2")
    first, second = race(
        HoldFirst(monkeypatch),
        lambda: register(t, world, position=target),
        lambda: register(t, world, position=target),
    )
    assert isinstance(first, Specimen) and codes(second) == {"occupied"}
    assert Specimen.objects.count() == 1  # the loser registered nothing at all


def test_two_saves_of_one_unique_identifier_value_leave_one(people, world, monkeypatch):
    """Two specimens claim one value. After the gate opens the unique index refuses the second."""
    t, m = people["technician"], people["manager"]
    barcode = catalogue(m, "identifier_kind", code="BARCODE", name="Container barcode")
    one, two = register(t, world), register(m, world)
    revisions = {s.pk: fresh(s).revision for s in (one, two)}

    def claim(actor, specimen):
        return lambda: services.add_identifier(
            actor=actor,
            specimen_id=specimen.pk,
            expected_revision=revisions[specimen.pk],
            kind_id=barcode.pk,
            value="BC-0001",
        )

    first, second = race(HoldFirst(monkeypatch), claim(t, one), claim(m, two))
    assert isinstance(first, SpecimenIdentifier)
    assert codes(second) == {"unique"}
    assert one.accession in " ".join(second.messages)
    assert list(SpecimenIdentifier.objects.values_list("specimen_id", flat=True)) == [one.pk]
    assert fresh(two).revision == revisions[two.pk]  # the loser changed nothing


@pytest.mark.parametrize("order", ["add first", "edit first", "retire first"])
def test_first_identifier_and_kind_edit_serialize(people, world, monkeypatch, order):
    t, m = people["technician"], people["manager"]
    kind = catalogue(m, "identifier_kind", code="SITE", name="Site", unique_values=False)
    specimen = register(t, world)
    revision = fresh(specimen).revision

    def add():
        return services.add_identifier(
            actor=t,
            specimen_id=specimen.pk,
            expected_revision=revision,
            kind_id=kind.pk,
            value="SITE-1",
        )

    def edit():
        return services.save_specimen_catalogue(
            actor=m,
            kind="identifier_kind",
            object_id=kind.pk,
            expected_revision=kind.revision,
            values={"is_active": False} if order == "retire first" else {"unique_values": True},
            reason="Catalogue review",
        )

    if order == "add first":
        added, changed = race(HoldFirst(monkeypatch), add, edit)
        assert codes(changed) == {"invalid_transition"}
    else:
        changed, added = race(HoldFirst(monkeypatch), edit, add)
        assert changed.pk == kind.pk
    if order == "retire first":
        assert codes(added) == {"invalid"}
        assert not SpecimenIdentifier.objects.exists()
        assert fresh(specimen).revision == revision
    else:
        kind.refresh_from_db()
        assert added.unique_values == kind.unique_values == (order == "edit first")
        assert SpecimenIdentifier.objects.get().unique_values == kind.unique_values


@pytest.mark.parametrize("kind", ["specimen", "participant"])
def test_export_refuses_rows_added_over_the_limit_before_download(
    client, people, world, monkeypatch, kind
):
    if kind == "specimen":
        register(people["technician"], world)
        url = reverse("specimens:export")
        model = Specimen
    else:
        # The catalogue already contains the participant in the specimen fixture.
        url = reverse("specimens:catalogue-export", args=["participant"])
        model = Participant

    def add_matching_row():
        if kind == "specimen":
            return register(people["technician"], world)
        return catalogue(people["manager"], "participant", code="P-000124")

    client.force_login(people["viewer"])
    monkeypatch.setattr("specimens.exports.MAX_ROWS", 1)
    outcomes = {}

    def grow_selection(execute, sql, params, many, context):
        # Commit on a separate connection immediately before the ordered export query.
        if f'FROM "{model._meta.db_table}"' in sql and "ORDER BY" in sql and not outcomes:
            writer = run("writer", add_matching_row, outcomes, {})
            writer.join(15)
            assert isinstance(outcomes.get("writer"), model), outcomes
        return execute(sql, params, many, context)

    with connection.execute_wrapper(grow_selection):
        response = client.get(url)
    assert "writer" in outcomes
    assert response.status_code == 302
    assert "Content-Disposition" not in response
    assert any(
        "narrow the filters" in str(msg).lower() for msg in get_messages(response.wsgi_request)
    )
    assert not OutputRecord.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=["specimens.export", "specimens.catalogue_export"]
    ).exists()


@pytest.mark.parametrize("move_first", [True, False], ids=["before-selection", "after-selection"])
def test_location_export_uses_one_storage_snapshot(client, people, world, move_first):
    actor = people["manager"]
    specimen = stored(actor, world)
    rack, parent = [
        storage.create_node(
            actor=actor,
            unit_id=world.unit.pk,
            parent_id=None,
            code=code,
            name=code,
            kind=kind,
            slot=slot,
            child_slots=1,
            box_slots=0,
        )
        for code, kind, slot in [("SYN-RACK", "rack", 2), ("SYN-SHELF", "shelf", 3)]
    ]

    def move_into(node, destination):
        return storage.move_container(
            actor=actor,
            kind="node",
            object_id=node.pk,
            expected_revision=fresh(node).revision,
            expected_gate_revision=gate_revision(),
            target_kind="node",
            target_id=destination.pk,
            target_slot=1,
            occurred_at=timezone.now(),
            reason="Synthetic layout change",
        )

    move_into(world.shelf1, rack)
    outcomes = {}

    def move_rack():
        writer = run("writer", lambda: move_into(rack, parent), outcomes, {})
        writer.join(15)
        assert isinstance(outcomes.get("writer"), MoveEvent), outcomes

    def interleave(execute, sql, params, many, context):
        if 'FROM "specimens_specimen"' not in sql or "ORDER BY" not in sql or outcomes:
            return execute(sql, params, many, context)
        if move_first:
            move_rack()
        result = execute(sql, params, many, context)
        if not move_first:
            move_rack()
        return result

    client.force_login(people["viewer"])
    with connection.execute_wrapper(interleave):
        response = client.get(reverse("specimens:export"), {"node": rack.pk})
    assert "writer" in outcomes and response.status_code == 200
    rows = csv.DictReader(io.StringIO(response.content.decode()))
    path = [
        world.unit.code,
        *([parent.code] if move_first else []),
        rack.code,
        world.shelf1.code,
        world.box.code,
        "A1",
    ]
    assert [(row["accession"], row["location"]) for row in rows] == [
        (specimen.accession, " / ".join(path))
    ]


@pytest.mark.parametrize("rename_first", [True, False], ids=["rename-before", "end-after"])
def test_export_reads_identifier_values_and_selection_together(people, world, rename_first):
    from specimens.exports import export_specimens

    actor = people["manager"]
    specimen = register(actor, world)
    kind = catalogue(actor, "identifier_kind", code="OLD", name="Site reference")

    def add():
        return services.add_identifier(
            actor=actor,
            specimen_id=specimen.pk,
            expected_revision=fresh(specimen).revision,
            kind_id=kind.pk,
            value="SITE-1",
        )

    if not rename_first:
        identifier = add()

    def change():
        if rename_first:
            services.save_specimen_catalogue(
                actor=actor,
                kind="identifier_kind",
                object_id=kind.pk,
                expected_revision=kind.revision,
                values={"code": "NEW"},
                reason="Revised code",
            )
            return add()
        return services.end_identifier(
            actor=actor,
            identifier_id=identifier.pk,
            expected_revision=fresh(specimen).revision,
            reason="Old label removed",
        )

    outcomes = {}

    def commit_change():
        writer = run("writer", change, outcomes, {})
        writer.join(15)
        assert isinstance(outcomes.get("writer"), SpecimenIdentifier), outcomes

    def interleave(execute, sql, params, many, context):
        if 'FROM "specimens_specimen"' not in sql or "ORDER BY" not in sql or outcomes:
            return execute(sql, params, many, context)
        if rename_first:
            commit_change()
        result = execute(sql, params, many, context)
        if not rename_first:
            commit_change()
        return result

    with connection.execute_wrapper(interleave):
        data = export_specimens(actor=actor, filters={"identifier": "SITE-1"})
    assert "writer" in outcomes
    (row,) = csv.DictReader(io.StringIO(data.decode()))
    assert row["identifier_NEW" if rename_first else "identifier_OLD"] == "SITE-1"


def test_two_split_batches_cannot_both_store_a_child_in_the_same_position(
    people, world, monkeypatch
):
    tech = people["technician"]
    parents = [register(tech, world) for _ in range(4)]
    targets = [world.position(label).pk for label in ("A1", "A2", "A3", "A2")]
    rows = [
        services.SplitParent(parent.pk, parent.revision, occ_rev(parent), (position,))
        for parent, position in zip(parents, targets, strict=True)
    ]
    recipe = services.SplitRecipe("aliquot", 1, world.cryovial.pk, "0.25")

    def split(selected):
        return lambda: services.split_specimens(
            actor=tech,
            parents=selected,
            recipe=recipe,
            box_id=world.box.pk,
            occurred_at=ago(100),
            reason="Shared synthetic recipe",
        )

    first, second = race(HoldFirst(monkeypatch), split(rows[:2]), split(rows[2:]))
    assert len(first) == 2 and codes(second) == {"occupied"}
    assert parents[3].accession in str(second)
    assert list(Specimen.objects.filter(parent__in=parents[2:])) == []
    assert all(fresh(parent).quantity_on_hand == 2 for parent in parents[2:])
    assert not Occupancy.objects.filter(position_id=targets[2]).exists()
