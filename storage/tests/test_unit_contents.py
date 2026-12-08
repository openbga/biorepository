import csv
import io
import re
from html import unescape

import pytest
from django.urls import reverse
from django.utils import timezone

from storage import services
from storage.models import Box, LayoutNode, Position

from .conftest import grid

pytestmark = pytest.mark.django_db


def unit_detail(unit):
    return reverse("storage:unit-detail", args=[unit.pk])


def register_link(response, label):
    link = re.search(rf'href="([^"]+)"[^>]*>\s*{label}\s*</a>', response.content.decode())
    assert link, label
    return unescape(link[1])


def test_unit_previews_first_100_locations_and_links_to_complete_register(client, tree, people):
    manager = people["manager"]
    unit = tree.other_unit
    retired = {
        "unit": unit,
        "created_by": manager,
        "is_active": False,
        "retired_at": timezone.now(),
        "retired_by": manager,
        "retirement_reason": "Example location replaced",
    }
    tower = LayoutNode.objects.create(
        code="EXAMPLE-LOCATION-000",
        name="Example tower",
        kind="tower",
        slot=2,
        child_slots=1,
        path="EXAMPLE-LOCATION-000",
        **retired,
    )
    child = LayoutNode.objects.create(
        code="Z-EXAMPLE-SHELF",
        name="Example shelf",
        kind="shelf",
        parent=tower,
        depth=2,
        slot=1,
        box_slots=1,
        path=f"{tower.path}/Z-EXAMPLE-SHELF",
        **retired,
    )
    codes = [f"EXAMPLE-LOCATION-{number:03d}" for number in range(1, 99)]
    racks = [
        LayoutNode(code=code, name=code, kind="rack", slot=slot, box_slots=1, path=code, **retired)
        for slot, code in enumerate(codes, start=3)
    ]
    LayoutNode.objects.bulk_create(list(reversed(racks[:-1])))
    client.force_login(people["viewer"])
    at_limit = client.get(unit_detail(unit))
    assert at_limit.status_code == 200
    assert [row.code for row in at_limit.context["nodes"]] == [
        tower.code,
        child.code,
        *codes[:-1],
        tree.rack.code,
    ]
    assert b'<span class="vr-count">100</span>' in at_limit.content

    racks[-1].save(force_insert=True)
    client.force_login(manager)
    preview = client.get(unit_detail(unit))
    assert [row.code for row in preview.context["nodes"]] == [tower.code, child.code, *codes]
    assert b"First 100 of 101" in preview.content
    assert re.search(
        rb"<button\b[^>]*\bdisabled\b[^>]*>Retire storage unit</button>", preview.content
    )
    assert b"Retire or move its racks, towers and shelves first." in preview.content

    client.force_login(people["viewer"])
    register = register_link(client.get(unit_detail(unit)), "Racks and shelves in this unit")
    response = client.get(f"{register}&sort=path&per_page=100&page=2")
    page = response.context["page_obj"]
    assert page.paginator.count == 101
    assert [row.pk for row in page] == [tree.rack.pk]
    search = client.get(f"{register}&q=Z-EXAMPLE-SHELF")
    assert [(row.pk, row.is_active) for row in search.context["page_obj"]] == [(child.pk, False)]


def test_unit_previews_first_100_active_boxes_by_path_and_slot(client, tree, people):
    manager = people["manager"]
    small_grid = grid(manager, code="EXAMPLE-1X1", rows=1, columns=1)
    rack = services.create_node(
        actor=manager,
        unit_id=tree.unit.pk,
        parent_id=None,
        code="EXAMPLE-RACK",
        name="Example rack",
        kind="rack",
        slot=2,
        child_slots=0,
        box_slots=100,
    )
    boxes = Box.objects.bulk_create(
        [
            Box(
                node=rack,
                code=f"EXAMPLE-BOX-{101 - slot:03d}",
                name="Example box",
                slot=slot,
                container_type=small_grid,
                created_by=manager,
            )
            for slot in range(99, 0, -1)
        ]
    )
    Position.objects.bulk_create(
        [
            Position(box=box, row=1, column=1, ordinal=1, label="A1", created_by=manager)
            for box in boxes
        ]
    )

    client.force_login(people["viewer"])
    detail = unit_detail(tree.unit)
    at_limit = client.get(detail)
    assert at_limit.status_code == 200
    expected = [box.pk for box in reversed(boxes)]
    assert [row.pk for row in at_limit.context["boxes"]] == [*expected, tree.box.pk]
    assert b'<span class="vr-count">100 active</span>' in at_limit.content

    last = services.create_box(
        actor=manager,
        node_id=rack.pk,
        code="EXAMPLE-BOX-001",
        name="Example box at slot 100",
        slot=100,
        container_type_id=small_grid.pk,
    )
    preview = client.get(detail)
    assert [row.pk for row in preview.context["boxes"]] == [*expected, last.pk]
    assert b"First 100 of 101 active" in preview.content

    register = register_link(preview, "Boxes in this unit")
    response = client.get(f"{register}&sort=location&per_page=100&page=2")
    page = response.context["page_obj"]
    assert page.paginator.count == 101
    assert [row.pk for row in page] == [tree.box.pk]


def test_unit_box_register_is_reachable_with_no_active_boxes(client, tree, people):
    client.force_login(people["viewer"])
    empty = client.get(unit_detail(tree.other_unit))
    assert b"No active boxes in this unit" in empty.content
    empty_register = client.get(register_link(empty, "Boxes in this unit"))
    assert empty_register.context["page_obj"].paginator.count == 0

    services.retire_storage(
        actor=people["manager"],
        kind="box",
        object_id=tree.box.pk,
        expected_revision=tree.box.revision,
        reason="Example box replaced",
    )
    preview = client.get(unit_detail(tree.unit))
    assert b"No active boxes in this unit" in preview.content
    response = client.get(register_link(preview, "Boxes in this unit"))
    assert [(box.pk, box.is_active) for box in response.context["page_obj"]] == [
        (tree.box.pk, False)
    ]
    export = client.get(response.context["export_url"])
    assert export.status_code == 200
    rows = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    assert [(row["Code"], row["Status"]) for row in rows] == [(tree.box.code, "Retired")]
