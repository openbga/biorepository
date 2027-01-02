"""Storage locks under real concurrency: two threads, each with its own PostgreSQL connection.

The thread named "first" is held inside its transaction (after its writes and audit event,
before commit) while "second" runs; `blocked` asks PostgreSQL whether "second" is blocked
behind it. Then "first" commits and "second" revalidates against the committed state.
"""

import csv
import io
import threading
import time
from contextlib import contextmanager

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse

from core.models import AuditEvent
from storage import queries, services
from storage.models import Box, MoveEvent, Occupancy, Position, Site, StorageGate

from .conftest import ago, gate_revision, new_item, place
from .test_moves import move
from .test_occupancy import cell

pytestmark = pytest.mark.django_db(transaction=True)


class Hold:
    """Hold the thread named "first" in storage.services.record_event until released."""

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


def codes(exc):
    assert isinstance(exc, ValidationError), exc
    if hasattr(exc, "error_dict"):
        return {e.code for errors in exc.error_dict.values() for e in errors}
    return {e.code for e in exc.error_list}


def test_two_people_cannot_store_into_the_same_position(tree, people, monkeypatch):
    t = people["technician"]
    one, two = new_item(t, ago(60)), new_item(t, ago(60))
    target = cell(tree.box, "E5")
    hold = Hold(monkeypatch)
    first, second = race(
        hold,
        lambda: place(t, one, target, ago(10)),
        lambda: place(people["manager"], two, target, ago(10)),
    )
    assert isinstance(first, MoveEvent)
    assert codes(second) == {"occupied"}
    assert Occupancy.objects.get(position=target).pk == one.pk
    assert Occupancy.objects.get(pk=two.pk).position is None


def test_two_boxes_cannot_take_the_same_slot(tree, people, monkeypatch):
    m = people["manager"]

    def create(code):
        return lambda: services.create_box(
            actor=m,
            node_id=tree.shelf2.pk,
            code=code,
            name="",
            slot=1,
            container_type_id=tree.grid.pk,
        )

    first, second = race(Hold(monkeypatch), create("BOX-A"), create("BOX-B"))
    assert isinstance(first, Box)
    assert codes(second) == {"occupied"}
    assert not Box.objects.filter(code="BOX-B").exists()
    assert not Position.objects.filter(box__code="BOX-B").exists()


@pytest.mark.parametrize("resize_first", [True, False])
def test_box_creation_and_slot_reduction_are_serialized(tree, people, monkeypatch, resize_first):
    shelf = tree.shelf2

    def create():
        return services.create_box(
            actor=people["manager"],
            node_id=shelf.pk,
            code="TEST-LAST-BOX",
            name="",
            slot=2,
            container_type_id=tree.grid.pk,
        )

    def resize():
        return services.edit_storage_definition(
            actor=people["manager"],
            kind="node",
            object_id=shelf.pk,
            expected_revision=shelf.revision,
            values={"box_slots": 1},
            reason="Shorten the example shelf",
        )

    operations = (resize, create) if resize_first else (create, resize)
    before = gate_revision()
    _, rejected = race(Hold(monkeypatch), *operations)
    assert codes(rejected) == ({"invalid"} if resize_first else {"occupied"})
    shelf.refresh_from_db()
    assert shelf.box_slots == (1 if resize_first else 2)
    assert shelf.boxes.filter(slot=2).exists() == (not resize_first)
    assert gate_revision() == before + 1


def test_a_move_after_a_concurrent_change_is_stale(tree, people, monkeypatch):
    t = people["technician"]
    item = new_item(t, ago(60))
    seen_gate = gate_revision()
    seen_box = Box.objects.get(pk=tree.box.pk).revision

    def move_box():
        return services.move_container(
            actor=t,
            kind="box",
            object_id=tree.box.pk,
            expected_revision=seen_box,
            expected_gate_revision=seen_gate,
            target_kind="node",
            target_id=tree.rack.pk,
            target_slot=1,
            occurred_at=ago(5),
            reason="Move to freezer",
        )

    first, second = race(
        Hold(monkeypatch), lambda: place(t, item, cell(tree.box, "A1"), ago(10)), move_box
    )
    assert isinstance(first, MoveEvent)
    # The form was opened before the placement: the box's contents changed underneath it.
    assert codes(second) == {"stale_revision"}
    assert Box.objects.get(pk=tree.box.pk).node_id == tree.shelf1.pk


def test_a_failed_audit_rolls_back_the_whole_operation(tree, people, monkeypatch):
    before = (Box.objects.count(), Position.objects.count(), StorageGate.objects.get().revision)

    def broken(**kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(services, "record_event", broken)
    with pytest.raises(RuntimeError):
        services.create_box(
            actor=people["manager"],
            node_id=tree.shelf2.pk,
            code="BOX-LOST",
            name="",
            slot=1,
            container_type_id=tree.grid.pk,
        )
    after = (Box.objects.count(), Position.objects.count(), StorageGate.objects.get().revision)
    assert after == before


@pytest.mark.parametrize("cap", [2, 1], ids=["exact-limit", "over-limit"])
def test_storage_export_uses_the_downloaded_rows_for_the_limit_and_audit(
    client, people, monkeypatch, cap
):
    def add_site(code):
        return services.create_site(actor=people["manager"], code=code, name=code, timezone="UTC")

    add_site("EXAMPLE-A")
    client.force_login(people["viewer"])
    monkeypatch.setattr("storage.exports.EXPORT_CAP", cap)
    register = reverse("storage:site-list")
    selection = {"q": "EXAMPLE-", "sort": "code"}
    link = client.get(register, selection).context["export_url"]
    outcomes = {}

    def add_site_before_row_read(execute, sql, params, many, context):
        # Commit the second site after any preliminary count, just before PostgreSQL reads
        # the ordered rows. This interleaving needs neither sleeps nor a mocked row count.
        if 'FROM "storage_site"' in sql and "ORDER BY" in sql and not outcomes:
            worker = run("writer", lambda: add_site("EXAMPLE-B"), outcomes, {})
            worker.join(15)
            assert isinstance(outcomes.get("writer"), Site), outcomes
        return execute(sql, params, many, context)

    with connection.execute_wrapper(add_site_before_row_read):
        response = client.get(link)
    assert "writer" in outcomes
    audits = AuditEvent.objects.filter(action="storage.exported", object_id="site")
    if cap == 1:
        assert response.status_code == 302
        assert "Content-Disposition" not in response
        assert not audits.exists()
        recovered = client.get(response.url)
        assert recovered.wsgi_request.path == register
        assert recovered.context["page_obj"].paginator.count == 2
        assert not recovered.context["export_url"]
        narrowed = client.get(register, {**selection, "q": "EXAMPLE-A"})
        download = client.get(narrowed.context["export_url"])
        assert download.status_code == 200 and download["Content-Type"].startswith("text/csv")
        rows = list(csv.reader(io.StringIO(download.content.decode())))[1:]
        assert [row[0] for row in rows] == ["EXAMPLE-A"]
        assert audits.get().after["rows"] == 1
    else:
        assert response.status_code == 200
        rows = list(csv.reader(io.StringIO(response.content.decode())))[1:]
        assert [row[0] for row in rows] == ["EXAMPLE-A", "EXAMPLE-B"]
        assert audits.get().after["rows"] == len(rows)


@pytest.fixture
def moving_subtree(tree, people):
    manager = people["manager"]

    def add_node(code, kind, parent, slot, *, child_slots=0, box_slots=0):
        return services.create_node(
            actor=manager,
            unit_id=tree.unit.pk,
            parent_id=parent.pk,
            code=code,
            name=code,
            kind=kind,
            slot=slot,
            child_slots=child_slots,
            box_slots=box_slots,
        )

    ancestor = add_node("SYN-SHELF", "shelf", tree.tower, 3, child_slots=2)
    selected = add_node("SYN-RACK", "rack", ancestor, 1, child_slots=1)
    sibling = add_node("SYN-RACK-2", "rack", ancestor, 2, box_slots=1)
    move(manager, tree.shelf1, selected, 1, ago(45))
    sibling_box = services.create_box(
        actor=manager,
        node_id=sibling.pk,
        code="BOX-NEIGHBOR",
        name="Neighbor box",
        slot=1,
        container_type_id=tree.grid.pk,
    )
    item = new_item(manager)
    place(manager, item, cell(tree.box, "A1"))
    place(manager, new_item(manager), cell(sibling_box, "A1"))

    @contextmanager
    def commit_before_reading(model):
        outcomes = {}

        def move_before_selection(execute, sql, params, many, context):
            # The location ID has been validated. Commit the ancestor's move just before
            # PostgreSQL reads the matching rows (or counts them for pagination).
            if f'FROM "{model._meta.db_table}"' in sql and not outcomes:
                worker = run(
                    "writer",
                    lambda: move(manager, ancestor, tree.other_unit, 2, target_kind="unit"),
                    outcomes,
                    {},
                )
                worker.join(15)
                assert isinstance(outcomes.get("writer"), MoveEvent), outcomes
            return execute(sql, params, many, context)

        with connection.execute_wrapper(move_before_selection):
            yield
        assert "writer" in outcomes

    path = f"{ancestor.code}/{selected.code}/{tree.shelf1.code}"
    return selected, item, path, commit_before_reading


@pytest.mark.parametrize(
    ("kind", "view", "model"),
    [("box", "box-list", Box), ("position", "free-position-list", Position)],
    ids=["boxes", "free-positions"],
)
@pytest.mark.parametrize("download", [False, True], ids=["list", "csv"])
def test_subtree_register_follows_ancestor_move(
    client, tree, people, moving_subtree, kind, view, model, download
):
    selected, _, expected_path, commit_before_reading = moving_subtree
    client.force_login(people["viewer"])
    filters = {"node": str(selected.pk), "unit": str(tree.other_unit.pk)}
    labels = [""]
    if kind == "position":
        labels = list(
            tree.box.positions.exclude(label="A1")
            .order_by("ordinal")
            .values_list("label", flat=True)
        )
    expected_rows = [
        (tree.box.code, label, tree.other_unit.code, expected_path) for label in labels
    ]

    if download:
        url = reverse("storage:export", args=[kind])
        with commit_before_reading(model):
            response = client.get(url, filters)
        assert response.status_code == 200
        rows = csv.DictReader(io.StringIO(response.content.decode(), newline=""))
        code_column = "Code" if kind == "box" else "Box"
        assert [
            (row[code_column], row.get("Position", ""), row["Storage unit"], row["Rack or shelf"])
            for row in rows
        ] == expected_rows
        audit = AuditEvent.objects.get(action="storage.exported", object_id=kind)
        assert audit.actor == people["viewer"]
        assert audit.after["filters"] == filters and audit.after["rows"] == len(expected_rows)
    else:
        url = reverse(f"storage:{view}")
        with commit_before_reading(model):
            response = client.get(url, filters)
        assert response.status_code == 200 and response.context["filter_form"].is_valid()
        page = response.context["page_obj"]
        assert page.paginator.count == len(expected_rows)
        actual = []
        for row in page:
            box, label = (row, "") if kind == "box" else (row.box, row.label)
            actual.append((box.code, label, box.node.unit.code, box.node.path))
        assert actual == expected_rows[: page.paginator.per_page]
        old_unit = client.get(url, {**filters, "unit": tree.unit.pk})
        assert old_unit.context["page_obj"].paginator.count == 0


@pytest.mark.parametrize("model", [Position, Occupancy], ids=["capacity", "occupants"])
def test_node_reads_follow_ancestor_move(tree, people, moving_subtree, model):
    selected, item, path, commit_before_reading = moving_subtree
    scope = {"actor": people["viewer"], "kind": "node", "object_id": selected.pk}
    with commit_before_reading(model):
        if model is Position:
            result = queries.capacity(**scope)
        else:
            result = queries.occupants(**scope)

    if model is Position:
        assert result == queries.Capacity(installed=81, blocked=0, usable=81, occupied=1, free=80)
    else:
        assert [occupant.occupancy_id for occupant in result] == [item.pk]
        codes = [tree.other_unit.code, *path.split("/"), tree.box.code, "A1"]
        assert result[0].path["display"] == " / ".join(codes)


def test_two_transfers_cannot_claim_the_same_slot(tree, people, monkeypatch):
    from storage.models import Transfer
    from storage.transfers import Placement, transfer_contents

    tech = people["technician"]
    target = services.create_unit(
        actor=people["manager"],
        room_id=tree.room.pk,
        code="SYN-TRANSFER",
        name="Synthetic transfer destination",
        storage_class_id=tree.cryogenic.pk,
        technology="mechanical",
        nominal_temperature=tree.other_unit.nominal_temperature,
    )
    gate = gate_revision()

    def transfer(unit, node):
        return lambda: transfer_contents(
            actor=tech,
            source_id=unit.pk,
            destination_id=target.pk,
            placements=[Placement(node.pk, node.revision, 1)],
            expected_gate_revision=gate,
            occurred_at=ago(1),
            reason="Synthetic transfer",
        )

    first, second = race(
        Hold(monkeypatch), transfer(tree.unit, tree.tower), transfer(tree.other_unit, tree.rack)
    )
    assert isinstance(first, Transfer), first
    assert codes(second) == {"stale_revision"}
    assert target.nodes.filter(parent=None, slot=1).get() == tree.tower
    assert Transfer.objects.count() == 1
