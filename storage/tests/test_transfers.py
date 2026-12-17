"""Transfers reuse the ordinary container move for every outward and return event."""

import csv
import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from storage import exports, services, transfers
from storage.models import MoveEvent, Transfer, TransferItem, TransferReturn
from storage.transfers import Placement

from .conftest import ago, gate_revision, new_item, place
from .test_occupancy import cell

pytestmark = pytest.mark.django_db


def rack(manager, unit, code, slot):
    return services.create_node(
        actor=manager,
        unit_id=unit.pk,
        parent_id=None,
        code=code,
        name=code,
        kind="rack",
        slot=slot,
        child_slots=0,
        box_slots=2,
    )


def record(actor, source, destination, *rows, **kwargs):
    placements = []
    for node, slot in rows:
        node.refresh_from_db()
        placements.append(Placement(node.pk, node.revision, slot))
    return transfers.transfer_contents(
        actor=actor,
        source_id=source.pk,
        destination_id=destination.pk,
        placements=placements,
        expected_gate_revision=kwargs.pop("gate", gate_revision()),
        occurred_at=kwargs.pop("when", timezone.now()),
        reason="Synthetic incident EX-001",
        **kwargs,
    )


def test_atomic_move_with_contents_partial_return_and_taken_slot(tree, people, client):
    tech = people["technician"]
    extra = rack(people["manager"], tree.unit, "R-02", 2)
    claim = new_item(tech)
    place(tech, claim, cell(tree.box, "A1"))
    proposals = transfers.proposed_slots([tree.tower, extra], {1: "R-01"})
    assert proposals == {tree.tower.pk: 3, extra.pk: 2}
    gate = gate_revision()
    transfer = record(tech, tree.unit, tree.other_unit, (tree.tower, 3), (extra, 2))
    assert gate_revision() == gate + 1
    assert transfer.items.count() == 2
    event = MoveEvent.objects.get(node=tree.tower)
    member = event.members.get(occupancy=claim)
    assert member.from_path["unit"]["code"] == tree.unit.code
    assert member.to_path["unit"]["code"] == tree.other_unit.code
    assert member.from_position_id == member.to_position_id
    tree.shelf1.refresh_from_db()
    assert tree.shelf1.unit_id == tree.other_unit.pk
    assert event.outward.transfer == transfer
    assert AuditEvent.objects.get(action="storage.transfer_recorded").actor == tech

    other = rack(people["manager"], tree.unit, "OTHER", 1)
    client.force_login(tech)
    url = reverse("storage:transfer-return", args=[transfer.pk])
    form_page = client.get(url)
    assert f'Taken by <span class="vr-id">{other.code}</span>' in form_page.text
    form = form_page.context["form"]
    assert form[f"slot_{extra.pk}"].value() == 2
    assert form[f"slot_{tree.tower.pk}"].value() is None
    with pytest.raises(ValidationError, match="T-01"):
        record(tech, tree.other_unit, tree.unit, (extra, 2), (tree.tower, 1), return_of=transfer.pk)
    assert not TransferReturn.objects.exists()
    record(tech, tree.other_unit, tree.unit, (extra, 2), return_of=transfer.pk)
    assert transfers.pending_items(transfer).get().move.node == tree.tower
    assert (
        "Partly returned" in client.get(reverse("storage:transfer-detail", args=[transfer.pk])).text
    )
    record(tech, tree.other_unit, tree.unit, (tree.tower, 3), return_of=transfer.pk)
    tree.tower.refresh_from_db()
    assert tree.tower.unit == tree.unit and tree.tower.slot == 3
    assert TransferReturn.objects.count() == 2
    assert not transfers.pending_items(transfer).exists()
    assert AuditEvent.objects.filter(action="storage.transfer_returned").count() == 2
    assert transfer.number in client.get(reverse("storage:node-detail", args=[tree.tower.pk])).text
    for model in (Transfer, TransferItem, TransferReturn):
        with pytest.raises(DatabaseError), transaction.atomic():
            pk = model.objects.first().pk
            model.objects.filter(pk=pk).update(id=pk)


def test_one_failure_names_the_container_and_rolls_everything_back(tree, people):
    extra = rack(people["manager"], tree.unit, "R-02", 2)
    original = gate_revision()
    with pytest.raises(ValidationError, match="R-02"):
        record(people["technician"], tree.unit, tree.other_unit, (tree.tower, 2), (extra, 2))
    tree.tower.refresh_from_db()
    assert tree.tower.unit == tree.unit and tree.tower.slot == 1
    assert not MoveEvent.objects.exists() and not Transfer.objects.exists()
    assert gate_revision() == original
    item = new_item(people["technician"])
    place(people["technician"], item, cell(tree.box, "A1"))
    with pytest.raises(ValidationError, match="T-01.*earlier"):
        record(
            people["technician"],
            tree.unit,
            tree.other_unit,
            (extra, 2),
            (tree.tower, 3),
            when=ago(45),
        )
    assert not Transfer.objects.exists() and not MoveEvent.objects.filter(node=extra).exists()


def test_refuse_stale_duplicate_nested_and_oversized_transfers(tree, people):
    tech = people["technician"]
    for rows in ([], [(tree.shelf1, 2)], [(tree.rack, 2)], [(tree.tower, 2), (tree.tower, 3)]):
        with pytest.raises(ValidationError):
            record(tech, tree.unit, tree.other_unit, *rows)
    with pytest.raises(ValidationError, match="200"):
        transfers.transfer_contents(
            actor=tech,
            source_id=tree.unit.pk,
            destination_id=tree.other_unit.pk,
            placements=[Placement(tree.tower.pk, 1, 2)] * 201,
            expected_gate_revision=gate_revision(),
            occurred_at=timezone.now(),
            reason="Test",
        )
    with pytest.raises(ValidationError, match="Storage changed"):
        record(tech, tree.unit, tree.other_unit, (tree.tower, 3), gate=gate_revision() - 1)
    with pytest.raises(ValidationError):
        record(tech, tree.unit, tree.unit, (tree.tower, 3))
    assert not Transfer.objects.exists()


def test_transfer_pages_and_csv_are_authorized_and_filtered(tree, people, client):
    transfer = record(people["technician"], tree.unit, tree.other_unit, (tree.tower, 2))
    detail = reverse("storage:transfer-detail", args=[transfer.pk])
    register = reverse("storage:transfer-list")
    create = reverse("storage:transfer-create", args=[tree.unit.pk])
    send_back = reverse("storage:transfer-return", args=[transfer.pk])
    export = reverse("storage:export", args=["transfer"])
    for role in ("viewer", "nobody"):
        user = people[role]
        client.force_login(user)
        with pytest.raises(PermissionDenied):
            record(user, tree.other_unit, tree.unit, (tree.tower, 1), return_of=transfer.pk)
        for url in (create, send_back):
            assert client.get(url).status_code == client.post(url, {}).status_code == 403
    for url in (detail, register, export):
        assert client.get(url).status_code == 403
    with pytest.raises(PermissionDenied):
        exports.export_storage(actor=people["nobody"], kind="transfer", filters={})
    client.force_login(people["viewer"])
    assert send_back not in client.get(detail).text
    today = timezone.localdate()
    for unit in (tree.unit, tree.other_unit):
        assert detail in client.get(reverse("storage:unit-detail", args=[unit.pk])).text
        filters = {"unit": unit.pk, "date_from": today, "date_to": today, "returned": "no"}
        assert detail in client.get(register, filters).text
        rows = list(csv.DictReader(io.StringIO(client.get(export, filters).content.decode())))
        assert [
            (row["Transfer"], row["Status"], row["Moved"], row["Returned"]) for row in rows
        ] == [(transfer.number, "Transferred", "1", "0")]
    assert (
        client.get(export, {"sort": "old-column"}).content
        == client.get(export, {"sort": "-time"}).content
    )
    assert detail in client.get(register, {"q": transfer.number}).text
    assert detail not in client.get(register, {"returned": "yes"}).text
    assert detail not in client.get(register, {"date_to": "2001-01-01"}).text
    assert (
        detail
        not in client.get(register, {"date_from": "2026-12-15", "date_to": "2026-12-14"}).text
    )
    record(people["technician"], tree.other_unit, tree.unit, (tree.tower, 1), return_of=transfer.pk)
    assert detail in client.get(register, {"returned": "yes"}).text
    assert detail not in client.get(register, {"returned": "no"}).text


def test_invalid_transfer_filters_cannot_broaden_the_register_or_download(tree, people, client):
    record(people["technician"], tree.unit, tree.other_unit, (tree.tower, 2))
    client.force_login(people["viewer"])
    for invalid in (
        {"unit": [tree.unit.pk, ""]},
        {"returned": ["yes", ""]},
        {"date_to": ["2001-01-01", ""]},
        {"sort": ["time", "-time"]},
        {"q": ["SYN-ONE", ""]},
        {"missing": "value"},
    ):
        page = client.get(reverse("storage:transfer-list"), invalid)
        assert page.context["filter_form"].errors and not page.context["export_url"]
        assert not page.context["page_obj"].paginator.count
        assert "Clear the filters" in page.text
        download = client.get(reverse("storage:export", args=["transfer"]), invalid)
        assert download.status_code == 400
    assert not AuditEvent.objects.filter(action="storage.exported").exists()


def test_transfer_moves_csv_reports_recorded_slots_and_returns(tree, people, client):
    manager, tech = people["manager"], people["technician"]
    source, destination = tree.unit, tree.other_unit
    first = rack(manager, source, "Z-RACK", 2)
    second = rack(manager, source, "A-RACK", 10)
    outward_at = ago(10)
    transfer = record(tech, source, destination, (second, 4), (first, 5), when=outward_at)
    replacement = rack(manager, source, "REPLACEMENT", 2)
    returned_at = ago(5)
    record(tech, destination, source, (first, 6), return_of=transfer.pk, when=returned_at)
    other_transfer = record(tech, source, destination, (replacement, 8))

    def move_separately(node, unit, slot):
        node.refresh_from_db()
        services.move_container(
            actor=tech,
            kind="node",
            object_id=node.pk,
            expected_revision=node.revision,
            expected_gate_revision=gate_revision(),
            target_kind="unit",
            target_id=unit.pk,
            target_slot=slot,
            occurred_at=timezone.now(),
            reason="Synthetic follow-up move",
        )

    move_separately(second, source, 10)
    url = reverse("storage:transfer-moves-export", args=[transfer.pk])
    assert client.get(url).status_code == 302
    client.force_login(people["nobody"])
    assert client.get(url).status_code == 403
    with pytest.raises(PermissionDenied):
        exports.export_transfer_moves(actor=people["nobody"], transfer=transfer)
    assert not AuditEvent.objects.filter(action="storage.exported").exists()

    viewer = people["viewer"]
    client.force_login(viewer)
    missing = reverse("storage:transfer-moves-export", args=[other_transfer.pk + 1])
    assert client.get(missing).status_code == 404
    detail = client.get(reverse("storage:transfer-detail", args=[transfer.pk]))
    assert f'href="{url}"' in detail.text
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Disposition"] == (
        f'attachment; filename="storage-transfer-{transfer.number}-moves.csv"'
    )
    assert list(csv.reader(io.StringIO(response.content.decode()))) == [
        [
            "Transfer",
            "Rack or shelf",
            "Original unit",
            "Original slot",
            "Destination unit",
            "Destination slot",
            "Moved at (UTC)",
            "Returned",
            "Return unit",
            "Return slot",
            "Returned at (UTC)",
        ],
        [
            transfer.number,
            "Z-RACK",
            source.code,
            "2",
            destination.code,
            "5",
            outward_at.isoformat(),
            "yes",
            source.code,
            "6",
            returned_at.isoformat(),
        ],
        [
            transfer.number,
            "A-RACK",
            source.code,
            "10",
            destination.code,
            "4",
            outward_at.isoformat(),
            "no",
            "",
            "",
            "",
        ],
    ]
    event = AuditEvent.objects.get(action="storage.exported")
    assert event.actor == viewer
    assert event.after == {"kind": "transfer-moves", "transfer": transfer.number, "rows": 2}

    move_separately(first, destination, 7)
    assert client.get(url).content == response.content


def test_review_slots_then_submit_once(client, tree, people):
    client.force_login(people["technician"])
    url = reverse("storage:transfer-create", args=[tree.unit.pk])
    response = client.get(url)
    assert "occupied slots" in response.text and tree.tower.code in response.text
    assert tree.shelf1.code not in response.text
    review = client.post(
        url,
        {
            "destination": tree.other_unit.pk,
            "nodes": [tree.tower.pk],
            "expected_gate_revision": gate_revision(),
        },
    )
    assert review.status_code == 200 and not Transfer.objects.exists()
    form = review.context["form"]
    data = {field.name: field.value() for field in form}
    assert data[f"slot_{tree.tower.pk}"] == 2
    data.update(reason="Door repair", occurred_at=timezone.now().isoformat())
    data[f"slot_{tree.tower.pk}"] = 1
    refused = client.post(url, data)
    assert refused.status_code == 422 and tree.tower.code in refused.text
    assert not Transfer.objects.exists()
    data[f"slot_{tree.tower.pk}"] = 5
    response = client.post(url, data)
    assert response.status_code == 302
    assert response.url == reverse("storage:transfer-detail", args=[Transfer.objects.get().pk])
    tree.tower.refresh_from_db()
    assert tree.tower.unit == tree.other_unit and tree.tower.slot == 5
