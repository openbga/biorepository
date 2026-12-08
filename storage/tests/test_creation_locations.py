import pytest
from django.contrib import messages
from django.urls import reverse
from pytest_django.asserts import assertInHTML

from storage import services
from storage.models import Box, LayoutNode

pytestmark = pytest.mark.django_db


def choices(form, field):
    return {str(value) for value, _label in form.fields[field].choices}


def test_box_creation_rechecks_capacity_and_reuses_a_retired_box_slot(client, tree, people):
    manager = people["manager"]
    client.force_login(manager)
    url = reverse("storage:box-create")
    form = client.get(url, {"node": tree.shelf1.pk}).context["form"]
    assert form["node"].value() == tree.shelf1.pk
    assert form["slot"].value() == 2
    pending = {
        "node": tree.shelf1.pk,
        "slot": 2,
        "code": "SYN-NEW-BOX",
        "name": "Synthetic spare box",
        "container_type": tree.grid.pk,
    }

    blocker = services.create_box(
        actor=manager,
        node_id=tree.shelf1.pk,
        code="SYN-LAST-BOX",
        name="Synthetic last box",
        slot=2,
        container_type_id=tree.grid.pk,
    )
    stale_link = client.get(url, {"node": tree.shelf1.pk.hex})
    assert stale_link.status_code == 302
    assert stale_link["Location"] == reverse("storage:node-detail", args=[tree.shelf1.pk])
    assert any(m.level == messages.WARNING for m in messages.get_messages(stale_link.wsgi_request))

    response = client.post(url, pending)
    assert response.status_code == 422
    rejected = response.context["form"]
    assert rejected["node"].errors
    assert str(tree.shelf1.pk) not in choices(rejected, "node")
    assert str(tree.shelf2.pk) in choices(rejected, "node")
    assert rejected["code"].value() == pending["code"]
    assert not Box.objects.filter(code=pending["code"]).exists()

    services.retire_storage(
        actor=manager, kind="box", object_id=blocker.pk, expected_revision=1, reason="Empty box"
    )
    form = client.get(url, {"node": tree.shelf1.pk}).context["form"]
    assert str(tree.shelf1.pk) in choices(form, "node")
    assert form["slot"].value() == 2
    assert client.post(url, pending).status_code == 302
    box = Box.objects.get(code=pending["code"])
    assert (box.node_id, box.slot) == (tree.shelf1.pk, 2)


def test_node_creation_rechecks_capacity_and_reuses_a_retired_rack_slot(client, tree, people):
    manager = people["manager"]
    client.force_login(manager)
    url = reverse("storage:node-create")
    shelf = services.create_node(
        actor=manager,
        unit_id=tree.unit.pk,
        parent_id=None,
        code="SYN-SHELF",
        name="Spare shelf",
        kind="shelf",
        slot=2,
        child_slots=1,
        box_slots=0,
    )
    form = client.get(url, {"parent": shelf.pk}).context["form"]
    assert form["parent"].value() == shelf.pk
    pending = {
        "unit": tree.unit.pk,
        "parent": shelf.pk,
        "kind": "rack",
        "slot": 1,
        "code": "SYN-NEW-RACK",
        "name": "Synthetic spare rack",
        "child_slots": 0,
        "box_slots": 2,
    }
    blocker = services.create_node(
        actor=manager,
        unit_id=tree.unit.pk,
        parent_id=shelf.pk,
        code="SYN-LAST-RACK",
        name="Synthetic last rack",
        kind="rack",
        slot=1,
        child_slots=0,
        box_slots=2,
    )
    stale_link = client.get(url, {"parent": str(shelf.pk).upper()})
    assert stale_link.status_code == 302
    assert stale_link["Location"] == reverse("storage:node-detail", args=[shelf.pk])
    assert any(m.level == messages.WARNING for m in messages.get_messages(stale_link.wsgi_request))

    response = client.post(url, pending)
    assert response.status_code == 422
    rejected = response.context["form"]
    assert rejected["parent"].errors
    # A browser retry keeps the rejected location until the manager picks another one.
    assertInHTML(
        f'<option value="{shelf.pk}" selected>Previous location (unavailable)</option>',
        rejected["parent"].as_widget(),
    )
    assert str(shelf.pk) not in choices(client.get(url).context["form"], "parent")
    assert rejected["name"].value() == pending["name"]
    assert not LayoutNode.objects.filter(code=pending["code"]).exists()

    services.retire_storage(
        actor=manager, kind="node", object_id=blocker.pk, expected_revision=1, reason="Empty rack"
    )
    assert str(shelf.pk) in choices(client.get(url).context["form"], "parent")
    assert client.post(url, pending).status_code == 302
    node = LayoutNode.objects.get(code=pending["code"])
    assert (node.parent_id, node.slot) == (shelf.pk, 1)


def test_level_four_node_cannot_offer_another_level(client, tree, people):
    manager = people["manager"]
    parent = tree.tower
    for level, kind in [(2, "shelf"), (3, "rack"), (4, "shelf")]:
        parent = services.create_node(
            actor=manager,
            unit_id=tree.unit.pk,
            parent_id=parent.pk,
            code=f"SYN-LEVEL-{level}",
            name=f"Synthetic level {level}",
            kind=kind,
            slot=3 if level == 2 else 1,
            child_slots=2,
            box_slots=0,
        )
    client.force_login(manager)
    url = reverse("storage:node-create")
    available = choices(client.get(url).context["form"], "parent")
    assert str(parent.parent_id) in available
    assert str(parent.pk) not in available
    assert "" in available  # Top-level placement is still a separate choice.
    detail = client.get(reverse("storage:node-detail", args=[parent.pk]))
    assert f'href="{url}?parent={parent.pk}"' not in detail.content.decode()


def test_empty_box_location_list_has_no_create_action(client, people):
    client.force_login(people["manager"])
    response = client.get(reverse("storage:box-create"))
    assert response.status_code == 200
    form_html = (
        response.content.decode().split('<form class="vr-form"', 1)[1].split("</form>", 1)[0]
    )
    assert 'type="submit"' not in form_html
    assert f'href="{reverse("storage:box-list")}">Cancel</a>' in form_html
