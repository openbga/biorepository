"""Storage pages: every page renders for each role it is meant for, forms post through the
services, denied roles get 403, and CSV exports are filtered, safe and audited."""

import csv
import io
import json
import re
from datetime import datetime, timedelta
from decimal import Decimal
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from django.urls import reverse
from django.utils.html import escape, strip_tags
from pytest_django.asserts import assertContains

from core.models import AuditEvent
from storage import services
from storage.models import (
    Box,
    ContainerType,
    LayoutNode,
    MoveEvent,
    Position,
    StorageClass,
    StorageGate,
    StorageTemplate,
    StorageUnit,
)

from .conftest import grid, new_item, place
from .test_occupancy import cell

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def template(tree, people):
    from storage import recipes

    return services.save_storage_catalogue(
        actor=people["manager"],
        kind="template",
        object_id=None,
        expected_revision=None,
        values={
            "code": "TANK",
            "name": "Tank",
            "definition": recipes.recipe_from_unit(tree.unit),
        },
        reason="",
    )


def page_urls(tree, template):
    position = cell(tree.box, "A1")
    return [
        reverse("storage:overview"),
        reverse("storage:map"),
        reverse("storage:unit-list"),
        reverse("storage:node-list"),
        reverse("storage:box-list"),
        reverse("storage:free-position-list"),
        reverse("storage:site-list"),
        reverse("storage:room-list"),
        reverse("storage:class-list"),
        reverse("storage:container-type-list"),
        reverse("storage:template-list"),
        reverse("storage:unit-detail", args=[tree.unit.pk]),
        reverse("storage:node-detail", args=[tree.tower.pk]),
        reverse("storage:node-detail", args=[tree.shelf1.pk]),
        reverse("storage:box-detail", args=[tree.box.pk]),
        reverse("storage:site-detail", args=[tree.site.pk]),
        reverse("storage:room-detail", args=[tree.room.pk]),
        reverse("storage:class-detail", args=[tree.cryogenic.pk]),
        reverse("storage:container-type-detail", args=[tree.grid.pk]),
        reverse("storage:template-detail", args=[template.pk]),
    ], [
        reverse("storage:unit-create"),
        reverse("storage:unit-edit", args=[tree.unit.pk]),
        reverse("storage:node-create") + f"?parent={tree.tower.pk}",
        reverse("storage:node-edit", args=[tree.tower.pk]),
        reverse("storage:box-create") + f"?node={tree.shelf1.pk}",
        reverse("storage:box-edit", args=[tree.box.pk]),
        reverse("storage:site-create"),
        reverse("storage:site-edit", args=[tree.site.pk]),
        reverse("storage:room-create"),
        reverse("storage:room-edit", args=[tree.room.pk]),
        reverse("storage:class-create"),
        reverse("storage:class-edit", args=[tree.cryogenic.pk]),
        reverse("storage:container-type-create") + f"?from={tree.grid.pk}",
        reverse("storage:container-type-edit", args=[tree.grid.pk]),
        reverse("storage:template-create") + f"?unit={tree.unit.pk}",
        reverse("storage:template-edit", args=[template.pk]),
        reverse("storage:template-apply", args=[template.pk]),
        reverse("storage:position-block", args=[position.pk]),
        reverse("storage:retire", args=["box", tree.box.pk]),
        reverse("storage:retire", args=["node", tree.shelf2.pk]),
        reverse("storage:retire", args=["unit", tree.other_unit.pk]),
    ]


def test_every_page_renders_for_its_roles(client, tree, people, template):
    t = people["technician"]
    place(t, new_item(t), cell(tree.box, "A1"))
    services.set_position_blocked(
        actor=people["manager"],
        position_id=cell(tree.box, "B2").pk,
        expected_revision=1,
        blocked=True,
        reason="Cracked",
    )
    reads, manages = page_urls(tree, template)
    move_urls = [
        reverse("storage:container-move", args=["box", tree.box.pk]),
        reverse("storage:container-move", args=["node", tree.tower.pk]),
    ]
    client.force_login(people["viewer"])
    for url in reads:
        response = client.get(url)
        assert response.status_code == 200, url
        assert not re.search(rb'href="[^"]*/(new|edit|move|retire|block)/', response.content), url
    for url in manages + move_urls:
        assert client.get(url).status_code == 403, url
    client.force_login(people["technician"])
    for url in move_urls:
        assert client.get(url).status_code == 200, url
    for url in manages:
        assert client.get(url).status_code == 403, url
    client.force_login(people["manager"])
    for url in reads + manages + move_urls:
        assert client.get(url).status_code == 200, url
    assert (
        client.get(reverse("storage:container-move", args=["site", tree.site.pk])).status_code
        == 404
    )


def test_viewer_opens_all_units_of_a_class_including_retired_units_beyond_preview(
    client, tree, people
):
    manager = people["manager"]
    storage_class = services.save_storage_catalogue(
        actor=manager,
        kind="class",
        object_id=None,
        expected_revision=None,
        values={"code": "EXAMPLE-CLASS", "name": "Example class"},
        reason="",
    )
    client.force_login(people["viewer"])
    detail = reverse("storage:class-detail", args=[storage_class.pk])
    register = reverse(
        "storage:unit-list", query={"storage_class": storage_class.pk, "status": "all"}
    )
    register_link = f'href="{escape(register)}">All units in this class</a>'
    empty = client.get(detail)
    assert b"No storage units use this class" in empty.content
    assert register_link not in empty.content.decode()

    StorageUnit.objects.bulk_create(
        [
            StorageUnit(
                code=f"EXAMPLE-{number:03d}",
                name=f"Example freezer {number}",
                room=tree.room,
                storage_class=storage_class,
                technology=tree.other_unit.technology,
                nominal_temperature=tree.other_unit.nominal_temperature,
                created_by=manager,
            )
            for number in range(1, 101)
        ]
    )
    full = client.get(detail)
    assert len(full.context["units"]) == 100
    assert b'<span class="vr-count">100</span>' in full.content
    assert register_link in full.content.decode()

    last = services.create_unit(
        actor=manager,
        code="EXAMPLE-101",
        name="Example retired freezer",
        room_id=tree.room.pk,
        storage_class_id=storage_class.pk,
        technology=tree.other_unit.technology,
        nominal_temperature=tree.other_unit.nominal_temperature,
    )
    services.retire_storage(
        actor=manager,
        kind="unit",
        object_id=last.pk,
        expected_revision=last.revision,
        reason="Example freezer replaced",
    )
    preview = client.get(detail)
    assert len(preview.context["units"]) == 100
    assert b'<span class="vr-count">First 100 shown</span>' in preview.content
    assert last.code.encode() not in preview.content
    assert register_link in preview.content.decode()
    final_page = client.get(register + "&per_page=100&page=2").context["page_obj"]
    assert final_page.paginator.count == 101
    assert [unit.pk for unit in final_page] == [last.pk]


def test_viewer_follows_container_type_version_to_its_retired_box(client, tree, people):
    manager = people["manager"]
    next_grid = grid(manager, code=tree.grid.code, rows=2, columns=2)
    client.force_login(people["viewer"])
    unused = client.get(reverse("storage:container-type-detail", args=[next_grid.pk]))
    assert unused.status_code == 200
    assert b">All boxes using this version</a>" not in unused.content

    services.create_box(
        actor=manager,
        node_id=tree.rack.pk,
        code="BOX-NEXT",
        name="Box using next grid version",
        slot=1,
        container_type_id=next_grid.pk,
    )
    services.retire_storage(
        actor=manager,
        kind="box",
        object_id=tree.box.pk,
        expected_revision=tree.box.revision,
        reason="Example box replaced",
    )

    detail = reverse("storage:container-type-detail", args=[tree.grid.pk])
    register = reverse("storage:box-list", query={"container_type": tree.grid.pk, "status": "all"})
    response = client.get(detail)
    assert response.status_code == 200
    assert response.context["obj"].box_count == 0
    assert (
        f'href="{escape(register)}">All boxes using this version</a>' in response.content.decode()
    )

    response = client.get(register)
    assert response.status_code == 200
    assert [(box.pk, box.is_active) for box in response.context["page_obj"]] == [
        (tree.box.pk, False)
    ]
    client.force_login(people["nobody"])
    assert client.get(detail).status_code == 403
    assert client.get(register).status_code == 403


def test_viewer_follows_inactive_template_version_from_preview_to_register_and_csv(
    client, tree, people, template
):
    manager = people["manager"]
    detail = reverse("storage:template-detail", args=[template.pk])
    register = reverse("storage:unit-list", query={"template": template.pk, "status": "all"})
    register_link = f'href="{escape(register)}">All units from this version</a>'
    client.force_login(people["viewer"])
    unused = client.get(detail)
    assert unused.status_code == 200
    assert b"Not applied yet" in unused.content
    assert b">All units from this version</a>" not in unused.content

    codes = [f"EXAMPLE-TANK-{number:03d}" for number in range(1, 102)]
    units = StorageUnit.objects.bulk_create(
        [
            StorageUnit(
                code=code,
                name=code,
                room=tree.room,
                storage_class=tree.cryogenic,
                technology=tree.unit.technology,
                nominal_temperature=tree.unit.nominal_temperature,
                template=template,
                created_by=manager,
            )
            for code in reversed(codes[:100])
        ]
    )
    first = units[-1]
    services.retire_storage(
        actor=manager,
        kind="unit",
        object_id=first.pk,
        expected_revision=first.revision,
        reason="Example tank replaced",
    )
    full = client.get(detail)
    assert full.status_code == 200
    assert [unit.code for unit in full.context["units"]] == codes[:100]
    assert b'<span class="vr-count">100</span>' in full.content
    assert register_link in full.content.decode()

    last = services.instantiate_template(
        actor=manager,
        template_id=template.pk,
        room_id=tree.room.pk,
        unit_code=codes[-1],
        unit_name="Example tank past preview",
    )
    next_template = services.save_storage_catalogue(
        actor=manager,
        kind="template",
        object_id=None,
        expected_revision=None,
        values={
            "code": template.code,
            "name": "New tank layout",
            "definition": template.definition,
        },
        reason="",
    )
    services.instantiate_template(
        actor=manager,
        template_id=next_template.pk,
        room_id=tree.room.pk,
        unit_code="EXAMPLE-TANK-NEXT",
        unit_name="Example tank using next template version",
    )
    services.save_storage_catalogue(
        actor=manager,
        kind="template",
        object_id=template.pk,
        expected_revision=template.revision,
        values={"is_active": False},
        reason="Example template replaced",
    )

    preview = client.get(detail)
    assert preview.status_code == 200
    assert [unit.code for unit in preview.context["units"]] == codes[:100]
    assert not preview.context["units"][0].is_active
    assert b'<span class="vr-count">First 100 shown</span>' in preview.content
    assert last.code.encode() not in preview.content
    assert register_link in preview.content.decode()

    first_page = client.get(f"{register}&per_page=100")
    assert first_page.status_code == 200
    assert [unit.code for unit in first_page.context["page_obj"]] == codes[:100]
    next_link = re.search(r'href="([^"]+)" rel="next"', first_page.content.decode())
    assert next_link
    next_url = unescape(next_link[1])
    assert parse_qs(urlsplit(next_url).query) == {
        "template": [str(template.pk)],
        "status": ["all"],
        "per_page": ["100"],
        "page": ["2"],
    }
    second_page = client.get(reverse("storage:unit-list") + next_url)
    assert second_page.status_code == 200
    assert [unit.pk for unit in second_page.context["page_obj"]] == [last.pk]

    download = second_page.context["export_url"]
    assert f'href="{escape(download)}"' in second_page.content.decode()
    export = client.get(download)
    assert export.status_code == 200
    rows = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    assert [(row["Code"], row["Status"]) for row in rows] == [
        (codes[0], "Retired"),
        *((code, "Active") for code in codes[1:]),
    ]

    client.force_login(people["nobody"])
    assert client.get(detail).status_code == 403
    assert client.get(register).status_code == 403
    assert client.get(download).status_code == 403


def test_box_page_shows_grid_states(client, tree, people):
    t = people["technician"]
    item = new_item(t)
    place(t, item, cell(tree.box, "C4"))
    client.force_login(people["viewer"])
    content = client.get(reverse("storage:box-detail", args=[tree.box.pk])).content.decode()
    assert "Occupied" in content and str(item.pk)[:8] in content
    assert content.count('id="position-') == 81
    zero = '<dd class="vr-id"><span class="vr-muted">0</span></dd>'
    blocked = 'data-state="blocked"></span>Blocked</dt>' + zero
    assert blocked in content  # zero is shown, not left blank


def test_active_box_links_current_block_reasons_to_their_positions(client, tree, people):
    manager = people["manager"]
    first = cell(tree.box, "B2")
    last = cell(tree.box, "I9")
    reasons = [(first, "Cracked well"), (last, "Inspect <rim> & base\nSlot  A\tB")]
    for position, reason in reversed(reasons):
        services.set_position_blocked(
            actor=manager,
            position_id=position.pk,
            expected_revision=position.revision,
            blocked=True,
            reason=reason,
        )

    url = reverse("storage:box-detail", args=[tree.box.pk])
    for role in ("viewer", "technician", "manager"):
        client.force_login(people[role])
        response = client.get(url)
        assertContains(response, 'href="#box-blocked"')
        content = response.content.decode()
        assert content.index(f'id="blocked-{first.pk}"') < content.index(f'id="blocked-{last.pk}"')
        for position, reason in reasons:
            assertContains(response, f'id="block-reason-{position.pk}">{escape(reason)}</td>')
            assertContains(response, f'href="#position-{position.pk}"')
            manage = reverse("storage:position-block", args=[position.pk])
            if role == "manager":
                assertContains(response, f'href="{manage}"')
            else:
                assertContains(response, f'href="#blocked-{position.pk}"')
                assert manage not in content

    for position in (first, last):
        position.refresh_from_db()
        services.set_position_blocked(
            actor=manager,
            position_id=position.pk,
            expected_revision=position.revision,
            blocked=False,
            reason="Well returned to use",
        )
        content = client.get(url).content.decode()
        assert f'id="block-reason-{position.pk}"' not in content
    assert 'href="#box-blocked"' not in content
    assert 'id="box-blocked"' not in content


def test_retired_box_keeps_its_positions_and_block_reason_without_offering_storage(
    client, tree, people
):
    manager = people["manager"]
    original = {str(pk): label for pk, label in tree.box.positions.values_list("pk", "label")}
    blocked = cell(tree.box, "B2")
    services.set_position_blocked(
        actor=manager,
        position_id=blocked.pk,
        expected_revision=blocked.revision,
        blocked=True,
        reason="Cracked base",
    )
    services.retire_storage(
        actor=manager,
        kind="box",
        object_id=tree.box.pk,
        expected_revision=tree.box.revision,
        reason="Box replaced",
    )

    for actor in (people["viewer"], manager):
        client.force_login(actor)
        response = client.get(reverse("storage:box-detail", args=[tree.box.pk]))
        assert response.status_code == 200
        content = response.content.decode()
        cells = re.findall(
            r'<td id="position-([^"]+)" data-state="([^"]+)"[^>]*>(.*?)</td>', content, re.S
        )
        assert len(cells) == len(original)
        assert {pk for pk, _, _ in cells} == original.keys()
        for pk, state, body in cells:
            assert state == "unavailable"
            assert f">{original[pk]}</span>" in body
            assert ", unavailable" in body and "<a " not in body
        description_id = f"prior-block-{blocked.pk}"
        assert (
            f'id="position-{blocked.pk}" data-state="unavailable" '
            f'aria-describedby="{description_id}"' in content
        )
        assert re.search(
            rf'<p id="{description_id}"[^>]*><a[^>]*href="#position-{blocked.pk}">'
            r"B2</a> was blocked at retirement\. Cracked base</p>",
            content,
        )
        assert reverse("storage:free-position-list", query={"box": tree.box.pk}) not in content
        assert (
            'data-state="unavailable"></span>Unavailable</dt><dd class="vr-id">81</dd>' in content
        )
        assert "Specimens are stored in its positions" not in content


def test_nominal_temperature_floor_on_unit_form(client, tree, people):
    manager = people["manager"]
    client.force_login(manager)
    data = {
        "room": tree.room.pk,
        "code": "SYN-BOUND",
        "name": "Synthetic boundary check",
        "technology": "mechanical",
        "storage_class": tree.cryogenic.pk,
        "nominal_temperature": "-273.15",
    }
    created = client.post(reverse("storage:unit-create"), data)
    assert created.status_code == 302
    unit = StorageUnit.objects.get(code=data["code"])
    assert unit.nominal_temperature == Decimal("-273.15")
    events = AuditEvent.objects.filter(object_type="storage.storageunit", object_id=str(unit.pk))
    creation = events.get(action="storage.unit_created")
    assert creation.after["nominal_temperature"] == "-273.15"
    assert creation.after["temperature_unit"] == "°C"

    edit_url = reverse("storage:unit-edit", args=[unit.pk])
    edit = {
        "name": "Renamed synthetic unit",
        "storage_class": tree.cryogenic.pk,
        "nominal_temperature": "-273.16",
        "reason": "Corrected unit name",
        "expected_revision": unit.revision,
    }
    rejected = client.post(edit_url, edit)
    assert rejected.status_code == 422
    field = rejected.context["form"]["nominal_temperature"]
    assert field.errors and field.value() == "-273.16"
    unit.refresh_from_db()
    assert unit.name == data["name"] and unit.nominal_temperature == Decimal("-273.15")
    assert events.count() == 1

    edit["nominal_temperature"] = "-273.15"
    assert client.post(edit_url, edit).status_code == 302
    unit.refresh_from_db()
    assert unit.name == edit["name"] and unit.nominal_temperature == Decimal("-273.15")
    change = events.get(action="storage.unit_updated")
    assert change.before["nominal_temperature"] == change.after["nominal_temperature"] == "-273.15"
    assert change.actor == manager and change.reason == edit["reason"]


def test_manager_defines_storage_through_the_forms(client, tree, people):
    client.force_login(people["manager"])
    response = client.post(
        reverse("storage:unit-create"),
        {
            "room": tree.room.pk,
            "code": "vp-09",
            "name": "Tank VP-09",
            "technology": "ln2_vapor",
            "storage_class": tree.cryogenic.pk,
            "nominal_temperature": "-165.50",
        },
    )
    unit = StorageUnit.objects.get(code="VP-09")
    assert response.status_code == 302 and response["Location"].endswith(f"{unit.pk}/")
    client.post(
        reverse("storage:node-create"),
        {
            "unit": unit.pk,
            "kind": "rack",
            "code": "VP-09-R1",
            "name": "Rack 1",
            "slot": 1,
            "child_slots": 0,
            "box_slots": 4,
        },
    )
    rack = LayoutNode.objects.get(code="VP-09-R1")
    response = client.post(
        reverse("storage:box-create"),
        {"node": rack.pk, "slot": 1, "container_type": tree.grid.pk, "code": "B-9", "name": ""},
    )
    box = Box.objects.get(code="B-9")
    assert response.status_code == 302 and box.positions.count() == 81
    # Duplicate code: errors stay on the form, input kept (422).
    response = client.post(
        reverse("storage:box-create"),
        {"node": rack.pk, "slot": 2, "container_type": tree.grid.pk, "code": "b-9", "name": ""},
    )
    assert response.status_code == 422
    assert "already in use" in response.content.decode()
    # Reasoned edit with a stale revision.
    response = client.post(
        reverse("storage:unit-edit", args=[unit.pk]),
        {
            "name": "Renamed",
            "storage_class": tree.cryogenic.pk,
            "nominal_temperature": "-165.50",
            "reason": "Label",
            "expected_revision": 7,
        },
    )
    assert (
        response.status_code == 422 and "changed since you opened it" in response.content.decode()
    )


def test_move_block_and_retire_through_the_action_forms(client, tree, people):
    t = people["technician"]
    place(t, new_item(t), cell(tree.box, "A1"))
    client.force_login(t)
    gate = StorageGate.objects.get(pk=1).revision
    url = reverse("storage:container-move", args=["box", tree.box.pk])
    data = {
        "target": f"node:{tree.rack.pk}",
        "target_slot": 1,
        "occurred_at": "",
        "reason": "Tank defrost",
        "expected_revision": 1,
        "expected_gate_revision": gate,
    }
    from django.utils import timezone

    data["occurred_at"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()
    event = MoveEvent.objects.get(kind="container_move")
    assert event.members.count() == 1
    # Replaying the stale form is refused and the form offers the fresh revisions.
    response = client.post(url, data)
    assert response.status_code == 422
    client.force_login(people["manager"])
    position = cell(tree.box, "A2")
    response = client.post(
        reverse("storage:position-block", args=[position.pk]),
        {"reason": "Cracked well", "expected_revision": 1},
    )
    assert response.status_code == 302
    assert Position.objects.get(pk=position.pk).blocked
    response = client.post(
        reverse("storage:retire", args=["box", tree.box.pk]),
        {"reason": "Old", "expected_revision": Box.objects.get(pk=tree.box.pk).revision},
    )
    assert response.status_code == 422 and "still holds items" in response.content.decode()


def test_move_default_follows_recent_placement_during_repeated_hour(client, tree, people, settings):
    from django.utils import timezone

    settings.TIME_ZONE = "America/New_York"
    when = datetime.fromisoformat("2025-11-02T01:30:04.012345-05:00")
    actor = people["technician"]
    item = new_item(actor, occurred_at=when - timedelta(hours=1))
    place(actor, item, cell(tree.box, "A1"), occurred_at=when - timedelta(microseconds=1))
    client.force_login(actor)
    url = reverse("storage:container-move", args=["box", tree.box.pk])
    with timezone.override("UTC"), patch("storage.forms.timezone", wraps=timezone) as clock:
        clock.now.return_value = when
        form = client.get(url).context["form"]
    moved_at = form["occurred_at"].value()
    assert moved_at == when.isoformat()
    data = {
        "target": f"node:{tree.rack.pk}",
        "target_slot": 1,
        "occurred_at": moved_at,
        "reason": "Consolidating shelves",
        "expected_revision": form["expected_revision"].value(),
        "expected_gate_revision": form["expected_gate_revision"].value(),
    }
    for invalid, message in (
        ("2025-11-02T01:30:04", "occurs twice"),
        ("2025-03-09T02:15", "was skipped"),
        ("2025-11-02T01:30:04.0123456-05:00", "six fractional digits"),
    ):
        with timezone.override("UTC"):
            response = client.post(url, {**data, "occurred_at": invalid})
        assert response.status_code == 422
        bound = response.context["form"]["occurred_at"]
        assert bound.value() == invalid and message in bound.errors[0]
    assert not MoveEvent.objects.filter(kind="container_move").exists()
    assert client.post(url, data).status_code == 302
    event = MoveEvent.objects.get(kind="container_move")
    assert event.occurred_at == when and event.members.count() == 1


def test_template_create_keeps_both_box_lists_for_correction(client, people, template):
    client.force_login(people["manager"])
    url = reverse("storage:template-create")
    # A second, empty boxes list would otherwise replace the list containing the box.
    shelf = template.definition["nodes"][0]["children"][0]
    assert shelf["boxes"]
    original = json.dumps(shelf)
    repeated = original[:-1] + ', "boxes": []}'
    recipe = json.dumps(template.definition).replace(original, repeated, 1)
    payload = {"code": "SYN-LAYOUT", "name": "Synthetic layout", "definition": recipe}
    response = client.post(url, payload)
    assert response.status_code == 422
    form = response.context["form"]
    assert '"boxes"' in form.errors["definition"][0]
    assert form["definition"].value() == recipe
    assert not StorageTemplate.objects.filter(code=payload["code"]).exists()

    payload["definition"] = json.dumps(template.definition)
    assert client.post(url, payload).status_code == 302
    saved = StorageTemplate.objects.get(code=payload["code"])
    assert saved.definition == template.definition


@pytest.mark.parametrize("value", [True, ["shelf"], {"kind": "shelf"}])
def test_template_rejects_wrong_recipe_types_before_creating_a_version(
    client, people, template, value
):
    client.force_login(people["manager"])
    definition = template.definition
    if value is True:
        definition["schema"] = value
        message = "schema"
    else:
        shelf = definition["nodes"][0]["children"][0]
        shelf["kind"] = value
        message = f"{shelf['suffix']}: kind"
    recipe = json.dumps(definition, indent=2)
    response = client.post(
        reverse("storage:template-create"),
        {"code": template.code, "name": "Synthetic layout", "definition": recipe},
    )
    assert response.status_code == 422
    field = response.context["form"]["definition"]
    assert field.value() == recipe and message in field.errors[0]
    assert StorageTemplate.objects.filter(code=template.code).count() == 1


def test_template_edit_rejects_repeated_root_key(client, people, template):
    client.force_login(people["manager"])
    recipe = '{"schema": 1, ' + json.dumps(template.definition)[1:]
    revision = template.revision
    response = client.post(
        reverse("storage:template-edit", args=[template.pk]),
        {
            "name": "Changed name",
            "definition": recipe,
            "is_active": "on",
            "reason": "Correct a synthetic layout",
            "expected_revision": revision,
        },
    )
    assert response.status_code == 422
    assert '"schema"' in response.context["form"].errors["definition"][0]
    template.refresh_from_db()
    assert template.name == "Tank" and template.revision == revision


def test_template_apply_creates_a_unit(client, tree, people, template):
    client.force_login(people["manager"])
    response = client.post(
        reverse("storage:template-apply", args=[template.pk]),
        {"room": tree.room.pk, "unit_code": "VP-03", "unit_name": "Tank VP-03"},
    )
    unit = StorageUnit.objects.get(code="VP-03")
    assert response.status_code == 302 and unit.template == template
    assert LayoutNode.objects.filter(code="VP-03-T-01-S1").exists()


def test_list_filters_sorts_and_states(client, tree, people):
    client.force_login(people["viewer"])
    url = reverse("storage:unit-list")
    content = client.get(url, {"sort": "-free"}).content.decode()
    assert content.index("MF-01") < content.index("VP-01") or "VP-01" in content
    assert "VP-01" in client.get(url, {"free": "yes"}).content.decode()
    assert "Nothing matches" in client.get(url, {"q": "zzz"}).content.decode()
    error = client.get(url, {"site": "not-a-uuid"}).content.decode()
    assert "cannot be applied" in error
    assert client.get(url, {"per_page": "7"}).status_code == 400
    free = client.get(reverse("storage:free-position-list"), {"box": tree.box.pk})
    assert free.context["page_obj"].paginator.count == 81


def displayed_path(html):
    return re.sub(r"\s*/\s*", "/", strip_tags(html).strip())


def test_node_register_locations_match_full_paths_in_the_sorted_csv(client, tree, people):
    client.force_login(people["viewer"])
    register = client.get(reverse("storage:node-list"), {"unit": tree.unit.pk, "sort": "-path"})
    assert register.status_code == 200
    content = register.content.decode()
    headers = re.findall(r'<th\b[^>]*data-vr-col="([^"]+)"', content)
    location_column = headers.index("path")
    code_column = headers.index("code")
    body = re.search(r"<tbody>(.*?)</tbody>", content, re.S).group(1)
    rows = re.findall(r"<tr>(.*?)</tr>", body, re.S)
    displayed = []
    for row in rows:
        cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.S)
        displayed.append(
            (strip_tags(cells[code_column]).strip(), displayed_path(cells[location_column]))
        )

    assert displayed == [
        (tree.shelf2.code, f"{tree.tower.code}/{tree.shelf2.code}"),
        (tree.shelf1.code, f"{tree.tower.code}/{tree.shelf1.code}"),
        (tree.tower.code, tree.tower.code),
    ]
    export = client.get(register.context["export_url"])
    assert export.status_code == 200
    exported = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    assert [(row["Code"], row["Path"]) for row in exported] == displayed


def test_viewer_opens_box_register_and_csv_for_active_and_retired_locations(client, tree, people):
    manager = people["manager"]
    for shelf, code in ((tree.shelf2, "BOX-002"), (tree.rack, "BOX-OUTSIDE")):
        services.create_box(
            actor=manager,
            node_id=shelf.pk,
            code=code,
            name=code,
            slot=1,
            container_type_id=tree.grid.pk,
        )
    for kind, record in (("box", tree.box), ("node", tree.shelf1)):
        services.retire_storage(
            actor=manager,
            kind=kind,
            object_id=record.pk,
            expected_revision=record.revision,
            reason="Example shelf and box replaced",
        )

    client.force_login(people["viewer"])
    for location, expected_rows in (
        (tree.tower, [(tree.box.code, "Retired"), ("BOX-002", "Active")]),
        (tree.shelf1, [(tree.box.code, "Retired")]),
    ):
        detail = client.get(reverse("storage:node-detail", args=[location.pk]))
        register = reverse("storage:box-list", query={"node": location.pk, "status": "all"})
        assert f'href="{escape(register)}"' in detail.content.decode()

        response = client.get(register)
        assert response.context["filter_form"].is_valid()
        assert [box.code for box in response.context["page_obj"]] == [
            code for code, _ in expected_rows
        ]
        export = client.get(response.context["export_url"])
        assert export.status_code == 200
        rows = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
        assert [(row["Code"], row["Status"]) for row in rows] == expected_rows

    lookup = reverse("lookup", args=["box-locations"])
    assert client.get(lookup, {"q": tree.shelf1.code}).json()["results"] == [
        {"value": str(tree.shelf1.pk), "text": f"{tree.shelf1.code} (retired)"}
    ]
    malformed = client.get(reverse("storage:box-list"), {"node": "unknown-location"})
    assert malformed.status_code == 200
    assert "node" in malformed.context["filter_form"].errors
    assert malformed.context["export_url"] is None

    active_only = client.get(reverse("storage:box-list"), {"node": tree.shelf1.pk})
    assert active_only.context["filter_form"].is_valid()
    assert not active_only.context["page_obj"].paginator.count
    for picker, code in (
        ("active-storage-nodes", tree.shelf1.code),
        ("active-storage-boxes", tree.box.code),
    ):
        options = client.get(reverse("lookup", args=[picker]), {"q": code})
        assert options.json()["results"] == []
    free = client.get(
        reverse("storage:free-position-list"), {"node": tree.shelf1.pk, "box": tree.box.pk}
    )
    assert set(free.context["filter_form"].errors) == {"node", "box"}
    assert free.context["export_url"] is None


def test_free_position_location_pickers_search_the_path_and_keep_selected_codes(
    client, tree, people
):
    box = services.create_box(
        actor=people["manager"],
        node_id=tree.shelf1.pk,
        code="BOX-002",
        name="Example reserve",
        slot=2,
        container_type_id=tree.grid.pk,
    )
    client.force_login(people["viewer"])
    url = reverse("storage:free-position-list")
    initial = client.get(url).content.decode()
    filtered = client.get(url, {"node": tree.shelf1.pk, "box": box.pk})
    for field, picker, term, record in (
        ("node", "active-storage-nodes", "shelf vp-01 t-01/t-01-s1", tree.shelf1),
        ("box", "active-storage-boxes", "reserve vp-01 t-01/t-01-s1", box),
    ):
        lookup = reverse("lookup", args=[picker])
        results = client.get(lookup, {"q": term}).json()
        assert results == {
            "results": [{"value": str(record.pk), "text": record.code}],
            "more": False,
        }
        pattern = rf'<select\b[^>]*\bname="{field}"[^>]*>.*?</select>'
        blank = re.search(pattern, initial, re.S)[0]
        selected = re.search(pattern, filtered.content.decode(), re.S)[0]
        assert f'data-vr-lookup="{lookup}"' in blank
        assert blank.count("<option") == 1
        assert selected.count("<option") == 2
        assert re.search(
            rf'<option value="{record.pk}" selected[^>]*>{record.code}</option>', selected
        )

    assert filtered.context["page_obj"].paginator.count == 81
    export = client.get(filtered.context["export_url"])
    rows = list(csv.DictReader(io.StringIO(export.content.decode(), newline="")))
    assert [(row["Box"], row["Position"]) for row in rows] == [
        (box.code, label)
        for label in box.positions.order_by("ordinal").values_list("label", flat=True)
    ]


def test_free_position_lookups_distinguish_siblings_at_the_end_of_a_long_path(client, tree, people):
    manager = people["manager"]
    parent = None
    for depth, kind in enumerate(("rack", "shelf", "rack"), start=1):
        parent = services.create_node(
            actor=manager,
            unit_id=tree.unit.pk,
            parent_id=parent.pk if parent else None,
            kind=kind,
            code=f"EXAMPLE-NORTH-ARCHIVE-STORAGE-LEVEL-{depth}",
            name=f"Level {depth}",
            slot=2,
            child_slots=2,
            box_slots=0,
        )
    locations = []
    for slot in (1, 2):
        shelf = services.create_node(
            actor=manager,
            unit_id=tree.unit.pk,
            parent_id=parent.pk,
            kind="shelf",
            code=f"EXAMPLE-SHELF-{slot}",
            name=f"Shelf {slot}",
            slot=slot,
            child_slots=0,
            box_slots=1,
        )
        box = services.create_box(
            actor=manager,
            node_id=shelf.pk,
            code=f"EXAMPLE-BOX-{slot}",
            name=f"Box {slot}",
            slot=1,
            container_type_id=tree.grid.pk,
        )
        locations.append((shelf, box))
    client.force_login(people["viewer"])
    assert len(parent.path) > 100
    for shelf, box in locations:
        for lookup, expected in (("active-storage-nodes", shelf), ("active-storage-boxes", box)):
            result = client.get(reverse("lookup", args=[lookup]), {"q": shelf.path}).json()
            assert result["results"] == [{"value": str(expected.pk), "text": expected.code}]


def test_box_register_links_the_complete_rack_or_shelf_path(client, tree, people):
    rack_box = services.create_box(
        actor=people["manager"],
        node_id=tree.rack.pk,
        code="BOX-ON-RACK",
        name="Box on rack",
        slot=1,
        container_type_id=tree.grid.pk,
    )
    client.force_login(people["viewer"])
    register = client.get(reverse("storage:box-list"))
    assert register.status_code == 200
    rows = re.findall(r"<tr>(.*?)</tr>", register.content.decode(), re.S)
    locations = (
        (tree.box, tree.shelf1, f"{tree.tower.code}/{tree.shelf1.code}"),
        (rack_box, tree.rack, tree.rack.code),
    )
    for box, node, path in locations:
        box_url = reverse("storage:box-detail", args=[box.pk])
        node_url = reverse("storage:node-detail", args=[node.pk])
        row = next(row for row in rows if f'href="{box_url}"' in row)
        location = re.search(rf'<a\b[^>]*href="{re.escape(node_url)}"[^>]*>(.*?)</a>', row)
        assert location, row
        assert displayed_path(location[1]) == path

    export = client.get(register.context["export_url"])
    assert export.status_code == 200
    exported = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    assert {row["Code"]: row["Rack or shelf"] for row in exported} == {
        box.code: path for box, _, path in locations
    }


def test_box_register_and_csv_order_container_codes_and_versions_across_pages(client, tree, people):
    manager = people["manager"]
    rack = services.create_node(
        actor=manager,
        unit_id=tree.other_unit.pk,
        parent_id=None,
        code="R-ORDER",
        name="Sort test rack",
        kind="rack",
        slot=2,
        child_slots=0,
        box_slots=26,
    )
    codes_and_versions = (("ORDER-A", 2), ("ORDER-A", 10), ("ORDER-Z", 1))
    v2, v10, other = (
        ContainerType.objects.create(
            code=code,
            version=version,
            name="Sort test container",
            rows=1,
            columns=1,
            label_scheme=ContainerType.LabelScheme.NUMERIC,
            fill_order=ContainerType.FillOrder.ROW_MAJOR,
            created_by=manager,
        )
        for code, version in codes_and_versions
    )
    boxes = [
        services.create_box(
            actor=manager,
            node_id=rack.pk,
            code=f"SORT-BOX-{slot:02d}",
            name="Sort test box",
            slot=slot,
            container_type_id=container_type.pk,
        )
        for slot, container_type in enumerate((v10, other, *([v2] * 24)), start=1)
    ]
    v10_box, other_box, *v2_boxes = boxes
    tied_codes = [box.code for box in sorted(v2_boxes, key=lambda box: box.pk)]

    client.force_login(people["viewer"])
    register_url = reverse("storage:box-list")
    for sort, expected in (
        ("grid", [*tied_codes, v10_box.code, other_box.code]),
        ("-grid", [other_box.code, v10_box.code, *tied_codes]),
    ):
        params = {"unit": tree.other_unit.pk, "sort": sort, "per_page": 25}
        first = client.get(register_url, params)
        second = client.get(register_url, {**params, "page": 2, "unrelated": "ignored"})
        assert first.status_code == second.status_code == 200
        assert [box.code for box in first.context["page_obj"]] == expected[:25]
        assert [box.code for box in second.context["page_obj"]] == expected[25:]

        download_url = second.context["export_url"]
        query = parse_qs(urlsplit(download_url).query)
        assert query == {"unit": [str(tree.other_unit.pk)], "sort": [sort]}
        assert f'href="{escape(download_url)}"' in second.content.decode()
        export = client.get(download_url)
        assert export.status_code == 200
        rows = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
        assert [row["Code"] for row in rows] == expected


def test_catalogue_csv_preserves_the_filtered_sort_across_pages(client, people, monkeypatch):
    codes = [f"EXAMPLE-CLASS-{number:02d}" for number in range(1, 27)]
    StorageClass.objects.bulk_create(
        [
            StorageClass(code=code, name=code, created_by=people["manager"])
            for code in [*codes, "OTHER-CLASS"]
        ]
        + [
            StorageClass(
                code="EXAMPLE-CLASS-INACTIVE",
                name="Inactive test class",
                is_active=False,
                created_by=people["manager"],
            )
        ]
    )
    expected = codes[::-1]
    client.force_login(people["viewer"])
    list_url = reverse("storage:class-list")
    params = {
        "q": " EXAMPLE-CLASS ",
        "active": "true",
        "sort": "-name",
        "page": 2,
        "per_page": 25,
        "unrelated": "ignored",
    }
    monkeypatch.setattr("storage.exports.EXPORT_CAP", 25)
    oversized = client.get(list_url, params)
    assert oversized.status_code == 200
    assert len(oversized.context["page_obj"]) == 1
    assert not oversized.context["export_url"]

    monkeypatch.setattr("storage.exports.EXPORT_CAP", len(expected))
    response = client.get(list_url, params)
    assert response.status_code == 200
    assert [row.code for row in response.context["page_obj"]] == expected[25:]
    download_url = response.context["export_url"]
    query = parse_qs(urlsplit(download_url).query)
    assert query == {"q": ["EXAMPLE-CLASS"], "active": ["true"], "sort": ["-name"]}
    assert f'href="{escape(download_url)}"' in response.content.decode()
    export = client.get(download_url)
    assert export.status_code == 200
    rows = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    assert [row["Code"] for row in rows] == expected


def test_storage_registers_link_free_counts_to_the_location_in_each_row(client, tree, people):
    client.force_login(people["viewer"])
    for scope, locations in (
        ("room", [(tree.room, 81)]),
        ("unit", [(tree.unit, 81), (tree.other_unit, 0)]),
        ("node", [(tree.tower, 81), (tree.shelf1, 81), (tree.shelf2, 0)]),
        ("box", [(tree.box, 81)]),
    ):
        response = client.get(reverse(f"storage:{scope}-list"))
        assert response.status_code == 200
        content = response.content.decode()
        headers = re.findall(r'<th\b[^>]*data-vr-col="([^"]+)"', content)
        free_column = headers.index("free")
        rows = re.findall(r"<tr>(.*?)</tr>", content, re.S)
        for location, count in locations:
            detail = reverse(f"storage:{scope}-detail", args=[location.pk])
            row = next(row for row in rows if f'href="{detail}"' in row)
            cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.S)
            free_cell = cells[free_column]
            if count:
                url = reverse("storage:free-position-list", query={scope: location.pk})
                assert f'href="{url}"' in free_cell
                assert strip_tags(free_cell).strip() == f"{count} free positions in {location.code}"
            else:
                assert strip_tags(free_cell).strip() == "0"
                assert "<a " not in free_cell


def test_location_records_link_only_positive_free_counts_to_the_counted_scope(client, tree, people):
    client.force_login(people["viewer"])
    register = reverse("storage:free-position-list")
    room = f"{register}?room={tree.room.pk}"
    unit = f"{register}?unit={tree.unit.pk}"
    tower = f"{register}?node={tree.tower.pk}"
    shelf = f"{register}?node={tree.shelf1.pk}"
    box = f"{register}?box={tree.box.pk}"

    for kind, record, expected in (
        ("site", tree.site, {room}),
        ("room", tree.room, {room, unit}),
        ("unit", tree.unit, {unit, tower, shelf, box}),
        ("node", tree.tower, {tower, shelf}),
        ("node", tree.shelf1, {shelf, box}),
        ("box", tree.box, {box}),
    ):
        response = client.get(reverse(f"storage:{kind}-detail", args=[record.pk]))
        assert response.status_code == 200
        links = re.findall(rf'href="({re.escape(register)}\?[^"]+)"', response.content.decode())
        assert set(links) == expected, (kind, record.code)

    empty = client.get(reverse("storage:unit-detail", args=[tree.other_unit.pk])).content.decode()
    assert f'href="{register}?' not in empty
    assert re.search(r">Free</dt>\s*<dd\b[^>]*>\s*(?:<span\b[^>]*>)?0\b", empty)


def test_viewer_follows_tower_free_count_to_available_box_position(client, tree, people):
    manager, technician = people["manager"], people["technician"]
    services.create_box(
        actor=manager,
        node_id=tree.rack.pk,
        code="OTHER-BOX",
        name="Other box",
        slot=1,
        container_type_id=tree.grid.pk,
    )
    place(technician, new_item(technician), cell(tree.box, "A1"))
    services.set_position_blocked(
        actor=manager,
        position_id=cell(tree.box, "A2").pk,
        expected_revision=1,
        blocked=True,
        reason="Damaged position",
    )
    gate = StorageGate.objects.get(pk=1).revision
    client.force_login(people["viewer"])
    tower = client.get(reverse("storage:node-detail", args=[tree.tower.pk]))
    scoped = reverse("storage:free-position-list", query={"node": tree.tower.pk})
    assert re.search(rf'<a\b[^>]*href="{re.escape(scoped)}"[^>]*>\s*79\b', tower.content.decode())
    positions = client.get(scoped)
    page = positions.context["page_obj"]
    assert page.paginator.count == 79
    assert page[0].pk == cell(tree.box, "A3").pk
    box = reverse("storage:box-detail", args=[tree.box.pk])
    anchor = f"position-{page[0].pk}"
    rows = re.findall(r"<tr>(.*?)</tr>", positions.content.decode(), re.S)
    row = next(row for row in rows if f'href="{box}#{anchor}"' in row)
    shelf = reverse("storage:node-detail", args=[tree.shelf1.pk])
    location = re.search(rf'<a\b[^>]*href="{re.escape(shelf)}"[^>]*>(.*?)</a>', row, re.S)
    assert location, row
    path = displayed_path(location[1])
    assert path == f"{tree.tower.code}/{tree.shelf1.code}"
    assert f'id="{anchor}" data-state="free"' in client.get(box).content.decode()
    export = client.get(positions.context["export_url"])
    assert export.status_code == 200
    exported = csv.DictReader(io.StringIO(export.content.decode(), newline=""))
    first = next(exported)
    assert (first["Box"], first["Position"], first["Rack or shelf"]) == (tree.box.code, "A3", path)
    assert StorageGate.objects.get(pk=1).revision == gate


def test_exports_match_filters_neutralize_formulas_and_are_audited(client, tree, people):
    services.edit_storage_definition(
        actor=people["manager"],
        kind="box",
        object_id=tree.box.pk,
        expected_revision=1,
        values={"name": "=HYPERLINK(1)"},
        reason="Test formula neutralization",
    )
    client.force_login(people["viewer"])
    response = client.get(reverse("storage:export", args=["box"]), {"unit": tree.unit.pk})
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert rows[0][:2] == ["Code", "Name"] and len(rows) == 2
    assert rows[1][1] == "'=HYPERLINK(1)"
    units = list(
        csv.reader(
            io.StringIO(client.get(reverse("storage:export", args=["unit"])).content.decode())
        )
    )
    assert {row[0]: row[6] for row in units[1:]}["VP-01"] == "-160.00"  # numbers stay numbers
    audit = AuditEvent.objects.filter(action="storage.exported").first()
    assert audit.actor == people["viewer"] and audit.after["rows"] == 1
    assert client.get(reverse("storage:export", args=["unit"]), {"bogus": "1"}).status_code == 400
    assert client.get(reverse("storage:export", args=["nope"])).status_code == 404
    catalogue = client.get(reverse("storage:catalogue-export", args=["container-type"]))
    assert b"GRID-9X9" in catalogue.content
    empty = client.get(reverse("storage:catalogue-export", args=["class"]), {"q": "ABSENT"})
    assert empty.status_code == 200
    assert len(list(csv.reader(io.StringIO(empty.content.decode())))) == 1  # Header only.
    audit = AuditEvent.objects.get(action="storage.exported", object_id="class")
    assert audit.after["rows"] == 0
    client.force_login(people["nobody"])
    assert client.get(reverse("storage:export", args=["unit"])).status_code == 403


@pytest.mark.parametrize(
    ("kind", "export_name", "code", "invalid_filter"),
    [
        ("unit", "export", "VP-01", {"room": "not-a-uuid"}),
        ("class", "catalogue-export", "CRYOGENIC", {"active": "unknown"}),
    ],
    ids=["register", "catalogue"],
)
def test_csv_availability_matches_valid_filter_results(
    client, tree, people, monkeypatch, kind, export_name, code, invalid_filter
):
    if kind == "class":
        StorageClass.objects.create(
            code="OTHER-CLASS", name="Other class", created_by=people["manager"]
        )
    monkeypatch.setattr("storage.exports.EXPORT_CAP", 1)
    client.force_login(people["viewer"])
    list_url = reverse(f"storage:{kind}-list")
    export_path = reverse(f"storage:{export_name}", args=[kind])
    audits = AuditEvent.objects.filter(action="storage.exported", object_id=kind)

    oversized = client.get(list_url)
    assert oversized.status_code == 200
    assert b"Narrow the filters to export CSV. The row limit is 1." in oversized.content
    assert not oversized.context["export_url"]
    assert f'href="{export_path}' not in oversized.content.decode()

    refused = client.get(export_path)
    assert refused.status_code == 302
    assert urlsplit(refused.url).path == list_url
    assert "Content-Disposition" not in refused
    assert not audits.exists()

    assert client.get(export_path, invalid_filter).status_code == 400
    invalid = client.get(list_url, invalid_filter)
    assert invalid.status_code == 200
    assert b"cannot be applied" in invalid.content
    assert not invalid.context["export_url"]
    assert f'href="{export_path}' not in invalid.content.decode()
    assert not audits.exists()

    for search, expected_codes in ((code, [code]), ("NO-MATCH-EXAMPLE", [])):
        register = client.get(list_url, {"q": search})
        assert register.status_code == 200
        download_url = register.context["export_url"]
        assert download_url.startswith(export_path)
        assert f'href="{escape(download_url)}"' in register.content.decode()
        downloaded = client.get(download_url)
        assert downloaded.status_code == 200
        rows = list(csv.reader(io.StringIO(downloaded.content.decode(), newline="")))
        assert rows[0][0] == "Code"
        assert [row[0] for row in rows[1:]] == expected_codes
    assert sorted(audit.after["rows"] for audit in audits) == [0, 1]


@pytest.mark.parametrize(
    ("register", "filters"),
    [
        ("unit", {"q": "Tank VP-01", "status": "all", "sort": "-name"}),
        ("node", {"q": "Shelf", "kind": "shelf", "sort": "-path"}),
        ("box", {"q": "BOX-001", "free": "yes", "sort": "-location"}),
        ("free-position", {"q": "BOX-001"}),
        ("site", {"q": "Example", "sort": "-timezone"}),
        ("room", {"q": "CRYO", "sort": "-occupied"}),
        ("class", {"q": "CRYOGENIC", "active": "true", "sort": "-units"}),
        ("container-type", {"q": "GRID-9X9", "active": "true", "sort": "-boxes"}),
        ("template", {"q": "TANK", "active": "true", "sort": "-units"}),
    ],
)
def test_csv_limit_returns_to_filtered_storage_register(
    client, template, people, monkeypatch, register, filters
):
    client.force_login(people["viewer"])
    list_url = reverse(f"storage:{register}-list")
    page = client.get(list_url, filters)
    link = page.context["export_url"]
    matches = page.context["page_obj"].paginator.count
    assert matches > 0
    href = re.escape(str(escape(link)))
    anchor = re.search(rf'<a\b[^>]*href="{href}"[^>]*>', page.content.decode())
    assert anchor and " download" not in anchor[0]  # The cap refusal navigates to HTML.

    # Exercise every return route at a small limit. The concurrent site test grows a
    # selection between opening the register and reading the rows for download.
    monkeypatch.setattr("storage.exports.EXPORT_CAP", matches - 1)
    refused = client.get(link, follow=True)
    assert len(refused.redirect_chain) == 1 and refused.redirect_chain[0][1] == 302
    target = urlsplit(refused.redirect_chain[0][0])
    assert target.path == list_url
    assert parse_qs(target.query) == {name: [value] for name, value in filters.items()}
    assert refused.status_code == 200
    assert b"Narrow the filters and export again." in refused.content
    assert not refused.context["export_url"]
    assert "Content-Disposition" not in refused
    assert not AuditEvent.objects.filter(action="storage.exported").exists()


def test_latest_move_can_be_corrected_once_from_the_record(client, tree, people, settings):
    from django.utils import timezone

    settings.TIME_ZONE = "America/New_York"
    first_time = "2025-11-02 01:30:04.012345-04:00"
    second_time = "2025-11-02 01:30:04-05:00"
    t = people["technician"]
    wrong = services.move_container(
        actor=t,
        kind="box",
        object_id=tree.box.pk,
        expected_revision=1,
        expected_gate_revision=StorageGate.objects.get(pk=1).revision,
        target_kind="node",
        target_id=tree.rack.pk,
        target_slot=1,
        occurred_at=datetime.fromisoformat(first_time),
        reason="Moved to the freezer",
    )
    detail = reverse("storage:box-detail", args=[tree.box.pk])
    url = reverse("storage:container-move", args=["box", tree.box.pk]) + f"?corrects={wrong.pk}"
    # Technicians move boxes but do not correct the record: no button, page or POST.
    client.force_login(t)
    assert f"?corrects={wrong.pk}" not in client.get(detail).content.decode()
    assert client.get(url).status_code == 403
    assert client.post(url, {"target": f"node:{tree.rack.pk}", "target_slot": 2}).status_code == 403
    assert not MoveEvent.objects.filter(kind="correction").exists()
    client.force_login(people["manager"])
    with timezone.override("UTC"):
        record = client.get(detail).content.decode()
        page = client.get(url).content.decode()
    assert f"?corrects={wrong.pk}" in record
    assert f"Correct move of {first_time}" in strip_tags(record)
    assert f"move that occurred at {first_time}" in strip_tags(page)
    assert "Correct move" in page and "The wrong record stays" in page
    response = client.post(
        url,
        {
            "target": f"node:{tree.rack.pk}",
            "target_slot": 2,
            "occurred_at": second_time,
            "reason": "Recorded the wrong slot",
            "expected_revision": Box.objects.get(pk=tree.box.pk).revision,
            "expected_gate_revision": StorageGate.objects.get(pk=1).revision,
        },
    )
    assert response.status_code == 302
    fixed = MoveEvent.objects.get(kind="correction")
    assert fixed.corrects == wrong and fixed.to_path["slot"] == 2
    # The wrong move is corrected now; only the newest uncorrected move is offered.
    assert (
        client.get(
            reverse("storage:container-move", args=["box", tree.box.pk]) + f"?corrects={wrong.pk}"
        ).status_code
        == 302
    )
    with timezone.override("UTC"):
        record = client.get(detail).content.decode()
        overview = client.get(reverse("storage:overview")).content.decode()
    assert f"?corrects={fixed.pk}" in record
    assert f"Corrects the move of {first_time}" in strip_tags(record)
    assert f"Correct move of {second_time}" in strip_tags(record)
    for content, tag in ((record, "th"), (overview, "td")):
        moves = content.split('id="moves-heading"', 1)[1].split("</table>", 1)[0]
        rows = re.findall(r"<tr>(.*?)</tr>", moves.split("<tbody>", 1)[1], re.S)
        for row, expected in zip(rows, (second_time, first_time), strict=True):
            moved_at = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", row, re.S)[1]
            assert expected in strip_tags(moved_at)
            machine_time = re.search(r'\bvalue="([^"]+)"', moved_at)[1]
            assert datetime.fromisoformat(machine_time) == datetime.fromisoformat(expected)


def record_change(obj, actor, number):
    return AuditEvent(
        id=UUID(int=number),
        actor=actor,
        action="storage.record_updated",
        object_type=obj._meta.label_lower,
        object_id=str(obj.pk),
        reason=f"Example record change {number:02d}",
    )


@pytest.mark.parametrize(
    ("kind", "tree_attr"),
    [
        ("site", "site"),
        ("room", "room"),
        ("unit", "unit"),
        ("node", "tower"),
        ("box", "box"),
        ("class", "cryogenic"),
        ("container-type", "grid"),
        ("template", None),
    ],
)
def test_record_history_pages(client, tree, people, template, monkeypatch, kind, tree_attr):
    from django.utils import timezone

    obj = getattr(tree, tree_attr) if tree_attr else template
    actor = people["manager"]
    detail = reverse(f"storage:{kind}-detail", args=[obj.pk])
    client.force_login(people["viewer"])

    # All 49 changes are newer than the creation event and share one timestamp.
    timestamp = timezone.now()
    same_time = [record_change(obj, actor, number) for number in range(49, 0, -1)]
    other_type = record_change(obj, actor, 52)
    other_type.object_type = "storage.unrelated"
    other_record = record_change(obj, actor, 53)
    other_record.object_id = str(UUID(int=0))
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        AuditEvent.objects.bulk_create([*same_time, other_type, other_record])
    boundary = client.get(detail).content.decode()
    assert boundary.count('class="vr-history-item"') == 50
    assert re.findall(r"Example record change (\d{2})", boundary) == [
        f"{n:02d}" for n in range(1, 50)
    ]
    assert "?history_page=" not in boundary

    # UUID orders equal-time changes across the page boundary. Time still takes precedence.
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        record_change(obj, actor, 50).save()
        clock.setattr(timezone, "now", lambda: timestamp + timezone.timedelta(seconds=1))
        newest = record_change(obj, actor, 51)
        newest.pk = UUID(int=0)
        newest.save()

    first = client.get(detail).content.decode()
    assert re.findall(r"Example record change (\d{2})", first) == [f"{n:02d}" for n in range(2, 52)]
    assert 'id="history-heading"' in first
    assert 'aria-labelledby="history-heading">' in first
    assert 'href="?history_page=2#history-heading"' in first

    older = client.get(detail, {"history_page": 2}).content.decode()
    assert older.count('class="vr-history-item"') == 2
    assert "Initial definition" in older
    assert re.findall(r"Example record change (\d{2})", older) == ["01"]
    assert 'href="?history_page=1#history-heading"' in older

    latest = client.get(detail, {"history_page": 1}).content.decode()
    assert 'aria-labelledby="history-heading" open>' in latest


@pytest.mark.parametrize("kind", ["box", "node"])
def test_container_move_history_pages(client, tree, people, kind):
    from django.utils import timezone

    if kind == "box":
        container = tree.box
        other = services.create_box(
            actor=people["manager"],
            node_id=tree.rack.pk,
            code="EXAMPLE-OTHER",
            name="Other box",
            slot=1,
            container_type_id=tree.grid.pk,
        )
    else:
        container, other = tree.tower, tree.rack
    detail = reverse(f"storage:{kind}-detail", args=[container.pk])
    timestamp = timezone.now()
    common = {
        "kind": MoveEvent.Kind.CONTAINER_MOVE,
        "actor": people["technician"],
        "occurred_at": timestamp,
        "recorded_at": timestamp,
    }
    # Identical event times straddle the page boundary. UUIDs break the tie.
    moves = [
        MoveEvent(
            id=UUID(int=number),
            reason=f"Example move {number:02d}",
            from_path={"unit": {"code": "EXAMPLE-FROM"}},
            to_path={"unit": {"code": "EXAMPLE-TO"}},
            **{kind: container},
            **common,
        )
        for number in range(1, 22)
    ]
    MoveEvent.objects.bulk_create(moves[:20])
    MoveEvent.objects.create(reason="Other container move", **{kind: other}, **common)
    client.force_login(people["viewer"])
    assert b'href="?page=2' not in client.get(detail).content

    moves[-1].save()
    first = client.get(detail).content.decode()
    assert re.findall(r"Example move (\d{2})", first) == [f"{n:02d}" for n in range(21, 1, -1)]
    assert 'href="?page=2' in first
    assert "Other container move" not in first and "?corrects=" not in first
    older = client.get(detail, {"page": 2}).content.decode()
    assert re.findall(r"Example move (\d{2})", older) == ["01"]
    assert "EXAMPLE-FROM" in older and "EXAMPLE-TO" in older and "Other container move" not in older
    assert 'href="?page=1' in older

    AuditEvent.objects.bulk_create(
        [record_change(container, people["manager"], number) for number in range(1, 51)]
    )
    moves_page_two = client.get(detail, {"page": 2}).content.decode()
    assert 'href="?page=2&amp;history_page=2#history-heading"' in moves_page_two
    assert "Example record change 50" in moves_page_two
    both_older = client.get(detail, {"page": 2, "history_page": 2}).content.decode()
    assert re.findall(r"Example move (\d{2})", both_older) == ["01"]
    assert "Initial definition" in both_older and "Example record change" not in both_older
    assert 'href="?page=1&amp;history_page=2#moves-heading"' in both_older
    assert 'href="?page=2&amp;history_page=1#history-heading"' in both_older
    for value, expected_page in (("invalid", 1), ("999", 2)):
        fallback = client.get(detail, {"page": 2, "history_page": value})
        assert fallback.status_code == 200
        assert fallback.context["history"].number == expected_page
        assert fallback.context["moves"].number == 2

    client.force_login(people["manager"])
    assert re.findall(r"\?corrects=([\w-]+)", client.get(detail).content.decode()) == [
        str(moves[-1].pk)
    ]
    assert b"?corrects=" not in client.get(detail, {"page": 2}).content
    client.force_login(people["nobody"])
    assert client.get(detail, {"page": 2, "history_page": 2}).status_code == 403


def test_box_page_links_its_occupants_to_the_specimen_list(client, tree, people):
    from .conftest import ago

    detail = reverse("storage:box-detail", args=[tree.box.pk])
    link = reverse("specimens:specimen-list") + f"?box={tree.box.code}"
    client.force_login(people["viewer"])
    assert link not in client.get(detail).content.decode()  # empty box: no link
    t = people["technician"]
    place(t, new_item(t, ago(60)), cell(tree.box, "A1"), ago(30))
    assert link in client.get(detail).content.decode()


def test_box_wells_and_table_name_specimens_through_the_specimens_tag(client, people):
    """The box page includes specimens' `attach_specimens` tag from a template only; storage
    Python imports nothing from specimens (see the import test below)."""
    from django.contrib.auth.models import Permission

    from specimens.models import Specimen
    from storage import seed

    m, t = people["manager"], people["technician"]
    m.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="approve_disposal")
    )
    seed.seed_storage(actor=m)
    from specimens.seed import seed_specimens  # test data only

    seed_specimens(manager=m, technician=t)
    specimen = (
        Specimen.objects.filter(occupancy__position__isnull=False)
        .select_related("occupancy__position__box")
        .order_by("accession")
        .first()
    )
    position = specimen.occupancy.position
    detail = reverse("storage:box-detail", args=[position.box_id])
    record = reverse("specimens:specimen-detail", args=[specimen.pk])
    client.force_login(people["viewer"])
    page = client.get(detail).content.decode()
    # The well links to the record and names the specimen; the table has a Specimen column.
    well = re.search(rf'<td id="position-{position.pk}"[^>]*>(.*?)</td>', page, re.S)
    assert f'href="{record}"' in well.group(1) and specimen.accession in well.group(1)
    assert f'title="{specimen.accession} · ' in well.group(0)
    assert '<th scope="col">Specimen</th>' in page
    assert page.count(f'href="{record}"') == 2
    # A reader without a staff role cannot open the page at all.
    client.force_login(people["nobody"])
    assert client.get(detail).status_code == 403
    # A specimen under an active hold shows as held, and the key counts it.
    from django.utils import timezone

    from specimens import services as specimen_services

    zero = '<dd class="vr-id"><span class="vr-muted">0</span></dd>'
    assert 'data-state="held"></span>On hold</dt>' + zero in page
    held = sum(1 for _ in re.finditer(r'<td id="position-[^"]+" data-state="held"', page))
    assert held == 0
    specimen_services.place_hold(
        actor=m,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        scope="use",
        occurred_at=timezone.now(),
        reason="Synthetic quality check",
    )
    client.force_login(people["viewer"])
    page = client.get(detail).content.decode()
    assert re.search(rf'<td id="position-{position.pk}" data-state="held"', page)
    assert 'data-state="held"></span>On hold</dt><dd class="vr-id">1</dd>' in page


def test_storage_records_render_without_the_specimens_and_equipment_apps(
    client, tree, people, monkeypatch
):
    from django.apps import apps

    t = people["technician"]
    place(t, new_item(t), cell(tree.box, "A1"))
    box = reverse("storage:box-detail", args=[tree.box.pk])
    unit = reverse("storage:unit-detail", args=[tree.unit.pk])
    equipment = reverse("equipment:equipment-list") + f"?storage_unit={tree.unit.pk}"
    client.force_login(people["viewer"])
    # Installed: a key with no specimen keeps the storage key; the unit links to equipment.
    page = client.get(box).content.decode()
    specimen_list = reverse("specimens:specimen-list") + f"?box={tree.box.code}"
    assert "Occupied, storage key" in page and specimen_list in page
    assert equipment in client.get(unit).content.decode()

    # Absent apps: the specimens tag library is never loaded and no link points at them.
    installed = apps.is_installed
    monkeypatch.setattr(
        apps,
        "is_installed",
        lambda label: label not in ("specimens", "equipment") and installed(label),
    )
    response = client.get(box)
    assert response.status_code == 200
    page = response.content.decode()
    assert "Occupied, storage key" in page and specimen_list not in page
    assert "storage/_attach_specimens.html" not in [t.name for t in response.templates]
    assert equipment not in client.get(unit).content.decode()
    rack = client.get(reverse("storage:node-detail", args=[tree.tower.pk]))
    assert rack.status_code == 200
    assert reverse("storage:box-list") + f"?node={tree.tower.pk}" in rack.content.decode()
    assert (
        reverse("specimens:specimen-list") + f"?node={tree.tower.pk}" not in rack.content.decode()
    )


def test_storage_python_does_not_import_specimens_or_equipment():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text()
        for app in ("specimens", "equipment"):
            assert f"from {app}" not in text and f"import {app}" not in text, path


def test_record_pages_carry_the_path_bar_and_the_overview_its_census(client, tree, people):
    client.force_login(people["viewer"])
    box = client.get(reverse("storage:box-detail", args=[tree.box.pk])).context["storage_path"]
    assert [level["kind"] for level in box][:3] == ["Site", "Room", "Tank"]
    assert box[-1] == {
        "kind": "Box",
        "code": tree.box.code,
        "url": "",
        "here": True,
        "freed": False,
    }
    assert box[2]["temp"] == "\N{MINUS SIGN}160 °C" and box[2]["cold"]
    unit = client.get(reverse("storage:unit-detail", args=[tree.unit.pk])).context
    assert unit["storage_path"][-1]["code"] == tree.unit.code and unit["storage_path"][-1]["here"]
    census = client.get(reverse("storage:overview")).context["storage_census"]
    row = next(entry for entry in census if entry["code"] == tree.unit.code)
    assert row["ln2"] and not row["fridge"] and 0 <= row["fill_step"] <= 10
    assert row["positions"] >= 81 and row["occupied"] == 0


def test_overview_names_sites_and_rooms_and_flags_open_excursions(
    client, tree, people, monkeypatch
):
    from storage import pathbar

    monkeypatch.setattr(pathbar, "EXCURSION_SOURCES", [lambda: [tree.unit.pk]])
    client.force_login(people["viewer"])
    page = client.get(reverse("storage:overview")).content.decode()
    assert f"{tree.unit.room.site.name} / {tree.unit.room.name}" in page
    assert "Excursion open" in page and "\N{MINUS SIGN}160 °C" in page
