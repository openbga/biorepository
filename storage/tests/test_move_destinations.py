import pytest
from django.urls import reverse

from storage import services
from storage.models import MoveEvent

from .conftest import gate_revision
from .test_moves import move

pytestmark = pytest.mark.django_db


def destinations(form):
    return {value for value, _ in form.fields["target"].choices if value}


def move_data(form, target, slot):
    return {
        "target": f"node:{target.pk}",
        "target_slot": slot,
        "occurred_at": form["occurred_at"].value(),
        "reason": "Synthetic storage reorganization",
        "expected_gate_revision": form["expected_gate_revision"].value(),
        "expected_revision": form["expected_revision"].value(),
    }


def test_box_destination_disappears_when_its_last_slot_fills(client, tree, people):
    manager = people["manager"]
    for node in (tree.shelf2, tree.rack):
        services.retire_storage(
            actor=manager, kind="node", object_id=node.pk, expected_revision=1, reason="Empty shelf"
        )
    client.force_login(people["technician"])
    url = reverse("storage:container-move", args=["box", tree.box.pk])
    form = client.get(url).context["form"]
    assert destinations(form) == {f"node:{tree.shelf1.pk}"}
    pending = move_data(form, tree.shelf1, 2)

    blocker = services.create_box(
        actor=manager,
        node_id=tree.shelf1.pk,
        code="SECOND",
        name="Second box",
        slot=2,
        container_type_id=tree.grid.pk,
    )
    response = client.post(url, pending)
    assert response.status_code == 422
    rejected = response.context["form"]
    assert not destinations(rejected)
    assert rejected["target"].errors
    assert rejected["reason"].value() == pending["reason"]
    assert not MoveEvent.objects.exists()
    action_html = (
        response.content.decode().split('<form class="vr-form"', 1)[1].split("</form>", 1)[0]
    )
    assert 'type="submit"' not in action_html
    assert f'href="{reverse("storage:box-detail", args=[tree.box.pk])}">Cancel</a>' in action_html
    assert all("disabled" in field.as_widget() for field in rejected.visible_fields())

    services.retire_storage(
        actor=manager, kind="box", object_id=blocker.pk, expected_revision=1, reason="Empty box"
    )
    form = client.get(url).context["form"]
    assert destinations(form) == {f"node:{tree.shelf1.pk}"}
    assert client.post(url, move_data(form, tree.shelf1, 2)).status_code == 302
    tree.box.refresh_from_db()
    assert (tree.box.node_id, tree.box.slot) == (tree.shelf1.pk, 2)


def test_unavailable_destination_can_be_replaced_on_first_retry(client, tree, people):
    manager = people["manager"]
    box = services.create_box(
        actor=manager,
        node_id=tree.rack.pk,
        code="MOVING",
        name="Moving box",
        slot=1,
        container_type_id=tree.grid.pk,
    )
    client.force_login(people["technician"])
    url = reverse("storage:container-move", args=["box", box.pk])
    pending = move_data(client.get(url).context["form"], tree.shelf1, 2)

    # This recorded move fills the destination and changes both revision tokens.
    move(manager, box, tree.shelf1, 2)
    response = client.post(url, pending)
    assert response.status_code == 422
    retry = response.context["form"]
    assert f"node:{tree.shelf1.pk}" not in destinations(retry)
    assert f"node:{tree.shelf2.pk}" in destinations(retry)
    assert retry["target"].errors
    assert "current location and contents" in " ".join(retry.non_field_errors())
    assert MoveEvent.objects.filter(box=box).count() == 1
    box.refresh_from_db()
    assert int(retry["expected_revision"].value()) == box.revision
    assert int(retry["expected_gate_revision"].value()) == gate_revision()
    for name in ("reason", "target_slot", "occurred_at"):
        assert str(retry[name].value()) == str(pending[name])

    corrected = {name: retry[name].value() for name in retry.fields}
    corrected["target"] = f"node:{tree.shelf2.pk}"
    assert client.post(url, corrected).status_code == 302
    box.refresh_from_db()
    assert (box.node_id, box.slot) == (tree.shelf2.pk, 2)


def test_rack_destinations_fit_its_whole_subtree(client, tree, people):
    manager = people["manager"]

    def node(code, kind, slot, parent=None):
        return services.create_node(
            actor=manager,
            unit_id=tree.unit.pk,
            parent_id=parent.pk if parent else None,
            code=code,
            name=code,
            kind=kind,
            slot=slot,
            child_slots=1,
            box_slots=0,
        )

    rack = node("MOVING", "rack", 2)
    inside = node("INSIDE", "shelf", 1, parent=rack)
    top_shelf = node("TOP-SHELF", "shelf", 3)
    nested_shelf = node("NESTED-SHELF", "shelf", 3, parent=tree.tower)
    top_levels = {f"unit:{unit.pk}" for unit in (tree.unit, tree.other_unit)}
    client.force_login(people["technician"])
    url = reverse("storage:container-move", args=["node", rack.pk])

    # The nested shelf fits the two-level rack exactly. The tower cannot hold a rack,
    # and the shelf inside the rack cannot be its destination.
    assert destinations(client.get(url).context["form"]) == {
        *top_levels,
        f"node:{top_shelf.pk}",
        f"node:{nested_shelf.pk}",
    }

    # A retired descendant moves with its rack and still occupies a level in the layout.
    deepest = node("RETIRED", "rack", 1, parent=inside)
    services.retire_storage(
        actor=manager, kind="node", object_id=deepest.pk, expected_revision=1, reason="Unused"
    )
    form = client.get(url).context["form"]
    assert destinations(form) == {*top_levels, f"node:{top_shelf.pk}"}
    assert client.post(url, move_data(form, top_shelf, 1)).status_code == 302
    deepest.refresh_from_db()
    assert deepest.depth == 4
    # That move filled the last child slot on the top shelf.
    assert destinations(client.get(url).context["form"]) == top_levels
