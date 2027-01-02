"""Storage map navigation, edits, capacity and concurrent changes."""

import pytest
from django.urls import reverse

from storage import services, views

from .conftest import gate_revision, grid, new_item, place
from .test_moves import move
from .test_occupancy import cell

pytestmark = pytest.mark.django_db


def test_map_is_a_staff_read_even_with_a_valid_link(client, tree, people):
    url = reverse("storage:map", query={"box": tree.box.pk})
    assert client.get(url).status_code == 302
    client.force_login(people["nobody"])
    assert client.get(url).status_code == 403
    client.force_login(people["manager"])
    assert client.post(url).status_code == 405
    before = gate_revision()
    page = client.get(url)
    assert page.context["box"] == tree.box
    position = cell(tree.box, "A1")
    assert f'href="{reverse("storage:position-block", args=[position.pk])}"' not in page.text
    assert gate_revision() == before


def test_map_edits_require_management_and_a_reason(client, tree, people):
    url = reverse("storage:map", query={"unit": tree.unit.pk, "edit": 1})
    edit = reverse("storage:node-edit", args=[tree.shelf1.pk], query={"from_map": "flat"})
    edit_link = f'href="{reverse("storage:node-edit", args=[tree.shelf1.pk])}?from_map=3d"'
    values = {"name": tree.shelf1.name, "box_slots": 4, "expected_revision": 1, "reason": ""}
    for role in ("viewer", "technician"):
        client.force_login(people[role])
        page = client.get(url)
        assert not page.context["editing"] and edit_link not in page.text
        assert client.post(edit, values).status_code == 403
    client.force_login(people["manager"])
    assert edit_link in client.get(url).text
    assert client.post(edit, values).status_code == 422
    values["reason"] = "New synthetic shelf insert"
    saved = client.post(edit, values, follow=True)
    assert saved.context["editing"] and saved.context["projection"] == "flat"
    assert len(saved.context["tiers"][0][2]) == 4
    assert client.post(edit, values).status_code == 422  # stale


def test_empty_slot_links_do_not_substitute_a_different_slot(client, tree, people):
    client.force_login(people["manager"])
    for route, params, free, taken in (
        ("storage:node-create", {"parent": tree.tower.pk}, 4, 2),
        ("storage:box-create", {"node": tree.shelf1.pk}, 2, 1),
    ):
        url = reverse(route)
        params["from_map"] = "3d"
        form = client.get(url, {**params, "slot": free}).context["form"]
        assert form["slot"].value() == free
        stale = client.get(url, {**params, "slot": taken})
        assert stale.status_code == 302 and stale.url.startswith(reverse("storage:map"))


def test_map_without_active_units(client, people):
    client.force_login(people["viewer"])
    page = client.get(reverse("storage:map"))
    assert "No active storage units" in page.text and "new_unit_url" not in page.context
    client.force_login(people["manager"])
    create = reverse("storage:unit-create", query={"from_map": "3d"})
    assert f'href="{create}"' in client.get(reverse("storage:map")).text


def test_add_a_freezer_and_start_its_layout(client, people, tree):
    client.force_login(people["manager"])
    page = client.get(reverse("storage:map"), {"edit": 1, "view": "flat"})
    saved = client.post(
        page.context["new_unit_url"],
        {
            "room": tree.room.pk,
            "code": "SYN-FREEZER",
            "name": "Example freezer",
            "technology": "mechanical",
            "storage_class": tree.cryogenic.pk,
            "nominal_temperature": "-80.00",
        },
        follow=True,
    )
    assert saved.context["editing"] and saved.context["projection"] == "flat"
    unit = saved.context["unit"]
    assert unit.code == "SYN-FREEZER" and not saved.context["tiers"]
    form = client.get(
        reverse("storage:node-create"), {"unit": unit.pk, "from_map": "flat"}
    ).context["form"]
    assert str(form["unit"].value()) == str(unit.pk)
    assert form["slot"].value() == 1


def test_active_branch_and_empty_slots(client, tree, people):
    client.force_login(people["viewer"])
    url = reverse("storage:map")
    page = client.get(url)
    assert page.context["unit"] == tree.unit  # most installed positions
    assert page.context["box"] == tree.box
    assert page.context["tiers"] == [
        (1, tree.shelf1, [(1, tree.box), (2, None)]),
        (2, tree.shelf2, [(1, None), (2, None)]),
        (3, None, []),
        (4, None, []),
    ]
    assert "No rack or shelf" in page.text
    assert "No box" in page.text
    # An empty shelf must never select its sibling's box.
    empty = client.get(url, {"node": tree.shelf2.pk})
    assert empty.context["box"] is None
    assert empty.context["storage_path"][-1]["code"] == tree.shelf2.code
    assert "No box selected" in empty.text
    assert "vr-boxmap-cell" not in empty.text
    other = client.get(url, {"unit": tree.other_unit.pk})
    assert other.context["tiers"] == [(1, tree.rack, [(1, None), (2, None)])]
    assert tree.box.code not in other.text


def test_first_free_follows_fill_order_and_skips_blocks_and_claims(client, tree, people):
    manager, tech = people["manager"], people["technician"]
    layout = grid(manager, "COLUMN", 2, 3, "numeric", "column_major")
    box = services.create_box(
        actor=manager,
        node_id=tree.rack.pk,
        slot=1,
        container_type_id=layout.pk,
        code="TEST-COLUMN",
        name="Column example",
    )
    blocked = cell(box, "1")
    services.set_position_blocked(
        actor=manager,
        position_id=blocked.pk,
        expected_revision=blocked.revision,
        blocked=True,
        reason="Example damage",
    )
    place(tech, new_item(tech), cell(box, "2"))
    place(tech, new_item(tech), cell(box, "3"))
    client.force_login(people["viewer"])
    url = reverse("storage:map", query={"box": box.pk, "view": "flat"})
    page = client.get(url)
    assert [[p.label for p in row] for _, row in page.context["grid_rows"]] == [
        ["1", "3", "5"],
        ["2", "4", "6"],
    ]
    assert page.context["first_free"].label == "4"
    assert page.context["box"].free == 3
    assert page.context["unit"].free == 3
    assert f"{reverse('storage:box-detail', args=[box.pk])}#blocked-{blocked.pk}" in page.text
    assert "is-3d" not in page.text
    for label in ("4", "5", "6"):
        place(tech, new_item(tech), cell(box, label))
    full = client.get(url)
    assert full.context["first_free"] is None
    assert "data-first-free" not in full.text


def test_unknown_or_retired_selection_never_falls_back_to_another_box(client, tree, people):
    services.retire_storage(
        actor=people["manager"],
        kind="node",
        object_id=tree.shelf2.pk,
        expected_revision=tree.shelf2.revision,
        reason="Synthetic shelf removed",
    )
    client.force_login(people["viewer"])
    url = reverse("storage:map")
    for query in (
        {"node": tree.shelf2.pk},
        {"box": "unknown"},
        {"box": ""},
        {"unit": [tree.unit.pk, tree.unit.pk]},
        {"unit": tree.unit.pk, "box": tree.box.pk},
    ):
        page = client.get(url, query)
        assert "Location unavailable" in page.text
        assert "vr-boxmap-cell" not in page.text
    assert tree.shelf2.code not in client.get(url).text


def test_sparse_top_slots_and_large_banks_stay_bounded(client, tree, people):
    bank = services.create_node(
        actor=people["manager"],
        unit_id=tree.other_unit.pk,
        parent_id=None,
        kind="rack",
        name="Sparse rack",
        code="TEST-SPARSE",
        slot=1_000_000,
        child_slots=0,
        box_slots=100,
    )
    client.force_login(people["viewer"])
    page = client.get(reverse("storage:map"), {"node": bank.pk})
    assert page.context["branches"] == [([tree.rack, bank], bank)]
    assert len(page.context["tiers"]) == 1
    number, shelf, slots = page.context["tiers"][0]
    assert (number, shelf) == (1_000_000, bank)
    assert len(slots) == 100


@pytest.mark.parametrize("keep_moving", [False, True])
def test_map_reloads_after_a_move_or_asks_for_a_refresh(
    client, tree, people, monkeypatch, keep_moving
):
    original = views.map_layout
    reads = []

    def during_move(**kwargs):
        result = original(**kwargs)
        reads.append(result["unit"])
        if len(reads) == 1:
            move(people["technician"], tree.box, tree.rack, 2)
        elif keep_moving:
            move(people["technician"], tree.box, tree.shelf1, 1)
        return result

    monkeypatch.setattr(views, "map_layout", during_move)
    client.force_login(people["viewer"])
    page = client.get(reverse("storage:map"), {"box": tree.box.pk})
    assert reads == [tree.unit, tree.other_unit]
    if keep_moving:
        assert "Storage changed while the map was loading" in page.text
        assert "vr-boxmap-cell" not in page.text
    else:
        assert page.context["unit"] == tree.other_unit
        assert page.context["box"].slot == 2
        assert tree.shelf1.code not in page.text
