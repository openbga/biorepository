import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from storage import dashboard, services
from storage.models import Position

from .conftest import new_item, place


def test_capacity_counts_the_units_free_positions_for_both_pages(client, tree, people):
    manager = people["manager"]
    place(manager, new_item(manager), Position.objects.get(box=tree.box, label="A1"))
    services.set_position_blocked(
        actor=manager,
        position_id=Position.objects.get(box=tree.box, label="A2").pk,
        expected_revision=1,
        blocked=True,
        reason="Synthetic damage",
    )
    retired = services.create_box(
        actor=manager,
        node_id=tree.rack.pk,
        code="EXAMPLE-RETIRED",
        name="",
        slot=1,
        container_type_id=tree.grid.pk,
    )
    services.retire_storage(
        actor=manager, kind="box", object_id=retired.pk, expected_revision=1, reason="Removed"
    )

    storage = dashboard.storage_capacity(manager)
    assert dashboard.storage_capacity(people["viewer"]) == storage
    assert {u["code"]: u["positions"] for u in storage["storage_census"]} == {
        tree.unit.code: 81,
        tree.other_unit.code: 0,
    }
    assert storage["capacity"] == [
        {
            "code": tree.unit.code,
            "path": f"{tree.room} / {tree.unit.code}",
            "installed": 81,
            "free": 79,
            "share": "98% free",
            "url": reverse("storage:free-position-list", query={"unit": tree.unit.pk}),
        }
    ]
    client.force_login(people["viewer"])
    register = client.get(storage["capacity"][0]["url"])
    assert register.context["filter_form"].is_valid()
    assert register.context["page_obj"].paginator.count == 79


def test_capacity_ranks_exact_shares_and_breaks_ties_by_code(people, monkeypatch):
    # Z and A both display 50%. Their order decides which one fits in the five rows.
    readings = [
        {"code": code, "id": n, "path": code, "free": free, "positions": installed}
        for n, (code, free, installed) in enumerate(
            [
                ("EMPTY", 0, 0),
                ("A", 100, 201),
                ("Z", 99, 200),
                ("TIE-B", 1, 3),
                ("TIE-A", 2, 6),
                ("ALMOST-FULL", 1, 1000),
                ("FULL", 0, 100),
            ]
        )
    ]
    monkeypatch.setattr(dashboard, "census", lambda *, actor: readings)
    rows = dashboard.storage_capacity(people["admin"])["capacity"]
    assert [(u["code"], u["share"]) for u in rows] == [
        ("FULL", "0% free"),
        ("ALMOST-FULL", "Less than 1% free"),
        ("TIE-A", "33% free"),
        ("TIE-B", "33% free"),
        ("Z", "50% free"),
    ]


def test_capacity_requires_a_storage_read_role(people):
    with pytest.raises(PermissionDenied):
        dashboard.storage_capacity(people["nobody"])
