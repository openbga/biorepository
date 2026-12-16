"""One recipe, separate lineage and history, and atomic failure for batch splits."""

from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import services
from specimens.models import CustodyEvent, Derivation, Specimen

from .conftest import ago, catalogue, fresh, occ_rev, place, register
from .test_store import block, stamp

pytestmark = pytest.mark.django_db
ROUTE = "specimens:split-specimens"


def open_split(client, *parents):
    return client.get(reverse(ROUTE, query=[("id", parent.pk) for parent in parents]))


def post(client, page, **changes):
    form = page.context["form"]
    data = {field.name: field.value() if field.value() is not None else "" for field in form}
    if rows := page.context["formset"]:
        data.update({field.html_name: field.value() for field in rows.management_form})
        data.update(
            {row["position_label"].html_name: row["position_label"].value() for row in rows}
        )
    data.update(changes)
    return client.post(reverse(ROUTE), data)


def review(client, world, *parents, **changes):
    return post(
        client,
        open_split(client, *parents),
        **{
            "container_type": str(world.cryovial.pk),
            "count": "2",
            "quantity": "0.2500",
            "occurred_at": stamp(ago(100)),
            "reason": "Shared synthetic recipe",
            **changes,
        },
    )


def test_aliquots_preview_edit_short_box_and_save_with_history_in_order(client, people, world):
    tech = people["technician"]
    one, two = register(tech, world), register(tech, world)
    place(tech, register(tech, world), world.position("A2"))
    block(people["manager"], world.position("B1"))
    client.force_login(tech)
    page = review(client, world, two, one, box=str(world.box.pk), count="4")
    assert page.status_code == 200
    assert page.context["reviewed"] and page.context["total"] == 8
    assert "7 free positions" in page.text
    assert [row["position_label"].value() for row in page.context["formset"]] == [
        "A1",
        "A3",
        "B2",
        "B3",
        "C1",
        "C2",
        "C3",
        "",
    ]
    assert Derivation.objects.count() == 0

    bad = post(client, page, **{"positions-0-position_label": "A3"})
    assert bad.status_code == 422 and "Choose a different position" in bad.text
    assert Derivation.objects.count() == 0
    saved = post(
        client, bad, **{"positions-0-position_label": "", "positions-7-position_label": "a1"}
    )
    assert saved.status_code == 302
    assert urlsplit(saved.url).path == reverse("specimens:label-preview")
    ids = parse_qs(urlsplit(saved.url).query)["id"]
    children = {str(c.pk): c for c in Specimen.objects.in_bulk(ids).values()}
    assert [children[key].parent_id for key in ids] == [
        two.pk,
    ] * 4 + [one.pk] * 4
    assert client.get(saved.url).context["printable"]
    labels = {
        str(c.pk): c.occupancy.position.label if c.occupancy.position else ""
        for c in children.values()
    }
    assert [labels[key] for key in ids] == ["", "A3", "B2", "B3", "C1", "C2", "C3", "A1"]
    for parent in (one, two):
        assert fresh(parent).quantity_on_hand == Decimal("1.0")
        entry = parent.ledger.get(kind="derive")
        assert entry.delta == Decimal("-1.0") and entry.actor_id == tech.pk
        assert entry.derivation.children.count() == 4
        assert AuditEvent.objects.filter(
            action="specimens.specimen_derived", object_id=str(parent.pk), actor=tech
        ).exists()
    for child in children.values():
        assert child.quantity_on_hand == Decimal("0.25")
        assert child.ledger.get().supplied_text == "0.2500"
        assert child.custody.filter(kind=CustodyEvent.Kind.REGISTER, actor=tech).exists()
        assert child.custody.filter(kind=CustodyEvent.Kind.PLACE).exists() == bool(
            labels[str(child.pk)]
        )


def test_ineligible_rows_and_short_parents_can_be_left_out(client, people, world):
    tech = people["technician"]
    one = register(tech, world)
    short = register(tech, world, quantity="0.25")
    stored = register(tech, world, position=world.position("A3"))
    client.force_login(tech)
    opening = open_split(client, one, short, stored)
    assert 'name="count"' in opening.text
    assert 'name="container_type"' in opening.text
    assert f"Unavailable {stored.accession}" in opening.text
    assert "Record a check-out" in opening.text

    page = review(client, world, one, short, stored)
    assert page.status_code == 422
    assert short.accession in page.text and "Only 0.25" in page.text
    assert Derivation.objects.count() == 0
    page = post(client, page, parents=[str(one.pk)])
    assert page.status_code == 200 and page.context["reviewed"]
    assert post(client, page).status_code == 302
    assert not Specimen.objects.filter(parent=short).exists()
    assert Specimen.objects.filter(parent=one).count() == 2


def test_a_hold_added_after_review_names_the_parent_and_aborts(client, people, world):
    tech = people["technician"]
    one, two = register(tech, world), register(tech, world)
    client.force_login(tech)
    page = review(client, world, one, two)
    services.place_hold(
        actor=people["manager"],
        specimen_id=two.pk,
        expected_revision=two.revision,
        scope="use",
        occurred_at=ago(80),
        reason="Synthetic hold",
    )
    refused = post(client, page)
    assert refused.status_code == 422
    assert two.accession in refused.text and "active use hold" in refused.text
    assert Derivation.objects.count() == 0


def test_batch_service_rolls_back_an_earlier_success_and_checks_role(people, world):
    tech = people["technician"]
    one, short = register(tech, world), register(tech, world, quantity="0.2")
    rows = [
        services.SplitParent(parent.pk, parent.revision, occ_rev(parent), (None,))
        for parent in (one, short)
    ]
    kwargs = {
        "parents": rows,
        "recipe": services.SplitRecipe("aliquot", 1, world.cryovial.pk, "0.25"),
        "box_id": None,
        "occurred_at": ago(100),
        "reason": "Shared synthetic recipe",
    }
    with pytest.raises(PermissionDenied):
        services.split_specimens(actor=people["viewer"], **kwargs)
    with pytest.raises(ValidationError, match=short.accession):
        services.split_specimens(actor=tech, **kwargs)
    assert Derivation.objects.count() == 0 and fresh(one).quantity_on_hand == Decimal("2")


def test_one_derivative_recipe_keeps_processing_method(client, people, world):
    tech = people["technician"]
    parent = register(tech, world)
    method = catalogue(people["manager"], "processing_method", code="EXTRACT", name="Extraction")
    client.force_login(tech)
    recipe = {
        "kind": "derivative",
        "specimen_type": str(world.serum.pk),
        "unit": str(world.ul.pk),
        "consumed": "0.9500",
        "procedure": "SYN-42",
    }
    missing = review(client, world, parent, **recipe)
    assert missing.status_code == 422 and missing.context["form"]["processing_method"].errors
    page = review(
        client, world, parent, processing_method=f"{method.pk}:{method.revision}", **recipe
    )
    assert page.status_code == 200
    assert post(client, page).status_code == 302
    children = Specimen.objects.filter(parent=parent)
    assert children.count() == 2
    for child in children:
        assert child.processing_method == method and child.procedure_reference == "SYN-42"
        assert child.specimen_type == world.serum and child.unit == world.ul
    assert parent.ledger.get(kind="derive").supplied_text == "0.9500"


def test_batch_limits_and_viewer_are_enforced(client, people, world):
    tech = people["technician"]
    parents = [register(tech, world) for _ in range(5)]
    client.force_login(people["viewer"])
    assert open_split(client, *parents).status_code == 403
    assert client.post(reverse(ROUTE), {}).status_code == 403
    assert (
        f'formaction="{reverse(ROUTE)}"' not in client.get(reverse("specimens:specimen-list")).text
    )
    client.force_login(tech)
    assert "Select from 1 to 50" in open_split(client, *([parents[0]] * 51)).text
    page = review(client, world, *parents, count="41")
    assert page.status_code == 422 and "at most 200 children" in page.text
    assert Derivation.objects.count() == 0


def test_changed_recipe_requires_review_again(client, people, world):
    client.force_login(people["technician"])
    parent = register(people["technician"], world)
    page = review(client, world, parent)
    changed = post(client, page, count="3")
    assert changed.status_code == 422 and "Review splits again" in changed.text
    assert Derivation.objects.count() == 0
    page = post(client, changed)
    assert page.context["total"] == 3 and page.context["reviewed"]
    assert post(client, page).status_code == 302


def test_review_accepts_integer_shaped_decimal_and_refuses_altered_management_count(
    client, people, world
):
    tech = people["technician"]
    client.force_login(tech)
    parent = register(tech, world)
    page = review(client, world, parent, count="2.0", box=str(world.box.pk))
    assert page.context["reviewed"]
    refused = post(
        client, page, **{"positions-INITIAL_FORMS": "1", "positions-1-position_label": ""}
    )
    assert refused.status_code == 422 and "The position rows changed" in refused.text
    assert post(client, page).status_code == 302


def test_deselecting_every_parent_shows_the_field_error(client, people, world):
    tech = people["technician"]
    client.force_login(tech)
    parent = register(tech, world)
    page = review(client, world, parent, parents=[])
    assert page.status_code == 422
    assert 'id="split_parents_error"><li>Include at least one parent.' in page.text
    assert Derivation.objects.count() == 0
