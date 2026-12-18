"""Location labels use the same stock as specimen labels and only the immutable code."""

from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import labels, queries
from specimens.models import OutputRecord
from storage import services as storage
from storage.models import Box, LayoutNode

from .conftest import catalogue, register
from .test_identifiers import add, end
from .test_outputs import weasyprint_or_skip

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fast_password_hashing(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def urls(kind, *ids):
    return [
        reverse("specimens:location-label-" + suffix, args=[kind], query=[("id", pk) for pk in ids])
        for suffix in ("preview", "pdf")
    ]


def add_node(actor, world, code, slot=3):
    return storage.create_node(
        actor=actor,
        unit_id=world.unit.pk,
        parent_id=None,
        code=code,
        name="Synthetic rack",
        kind="rack",
        slot=slot,
        child_slots=0,
        box_slots=1,
    )


def test_print_is_available_on_each_record_and_both_registers(people, world, client):
    client.force_login(people["viewer"])
    for kind, item in (("unit", world.unit), ("node", world.shelf1), ("box", world.box)):
        page = client.get(reverse(f"storage:{kind}-detail", args=[item.pk]))
        preview, pdf = urls(kind, item.pk)
        assert preview in page.text
        result = client.get(preview)
        assert result.status_code == 200 and pdf in result.text
        assert f"Barcode for {item.code}" in result.text and "<svg" in result.text
        if kind != "unit":
            register_page = client.get(reverse(f"storage:{kind}-list"))
            assert f'value="{item.pk}"' in register_page.text
            assert urls(kind)[0] in register_page.text
    assert not OutputRecord.objects.filter(kind="labels").exists()


@pytest.mark.parametrize("symbology", ["code128", "datamatrix"])
def test_pdf_and_audit_preserve_order_and_stock(people, world, client, symbology):
    weasyprint_or_skip()
    actor = people["viewer"]
    client.force_login(actor)
    preview, _ = urls("box", world.box2.pk, world.box.pk)
    response = client.get(f"{preview}&symbology={symbology}")
    assert [row["code"] for row in response.context["items"]] == [world.box2.code, world.box.code]
    response = client.get(response.context["pdf_url"])
    assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert response["Cache-Control"] == "no-store"
    output = OutputRecord.objects.get(kind="labels")
    event = AuditEvent.objects.get(action="specimens.location_labels_printed")
    assert output.count == 2 and output.actor == event.actor == actor
    assert event.object_id == str(output.pk) and event.after == {"count": 2, **output.details}
    assert output.details == {
        "codes": [world.box2.code, world.box.code],
        "location_kind": "box",
        "symbology": symbology,
        "stock": labels.default_stock().code,
        "stock_version": labels.default_stock().version,
        "width_mm": "50.8",
        "height_mm": "25.4",
        "template_version": labels.TEMPLATE_VERSION,
    }


def test_overlong_and_too_wide_codes_block_the_whole_print(people, world, client):
    actor = people["manager"]
    long = add_node(actor, world, "SYN" + "X" * 30)
    wide = add_node(actor, world, "SYN" + "Y" * 19, 4)
    client.force_login(actor)
    preview, pdf = urls("node", world.shelf1.pk, long.pk, wide.pk)
    for response in (client.get(preview), client.get(pdf, follow=True)):
        assert response.status_code == 200
        assert not response.context["pdf_url"]
        assert long.code + " needs " in response.text and wide.code + " needs " in response.text
        assert "mm of stock width" in response.text and "32 characters" in response.text
    with pytest.raises(ValidationError, match=long.code):
        labels.render_location_labels(
            actor=actor,
            kind="node",
            ids=[long.pk],
            stock=labels.LabelStock("wide", 1, Decimal(200), Decimal(30)),
        )
    with pytest.raises(ValidationError, match="stock width"):
        labels.location_barcode(
            "1" * 32, labels.LabelStock("tight", 1, Decimal("63"), Decimal("25"))
        )
    assert not OutputRecord.objects.filter(kind="labels").exists()


def test_limits_and_authorization(people, world, client):
    user = people["nobody"]
    client.force_login(user)
    for path in [
        *urls("box", world.box.pk),
        reverse("specimens:lookup", query={"q": world.box.code}),
    ]:
        assert client.get(path).status_code == 403
    with pytest.raises(PermissionDenied):
        labels.render_location_labels(actor=user, kind="box", ids=[world.box.pk])
    with pytest.raises(PermissionDenied):
        queries.lookup_locations(actor=user, text=world.box.code)
    client.force_login(people["manager"])
    for ids in ([], [world.box.pk] * 201, ["broken"], [world.unit.pk]):
        preview, pdf = urls("box", *ids)
        assert client.get(preview).context["error"]
        assert client.get(pdf).status_code == 302
    assert client.get(urls("other", world.box.pk)[0]).status_code == 404
    assert not OutputRecord.objects.filter(kind="labels").exists()
    with pytest.raises(ValidationError, match="200"):
        labels.render_location_labels(actor=people["admin"], kind="box", ids=[world.box.pk] * 201)


def test_lookup_respects_specimen_precedence_and_lists_location_collisions(people, world, client):
    specimen = register(people["technician"], world)
    manager = people["manager"]
    client.force_login(people["viewer"])

    def find(code):
        return client.get(reverse("specimens:lookup"), {"q": "  " + code.lower() + " "})

    for kind, item in (("unit", world.unit), ("node", world.shelf1), ("box", world.box)):
        assert find(item.code).url == reverse(
            f"storage:{kind}-detail", args=[item.pk], fragment="box-grid" if kind == "box" else None
        )
    add_node(manager, world, specimen.accession)
    assert find(specimen.accession).url == reverse("specimens:specimen-detail", args=[specimen.pk])
    rack = add_node(manager, world, world.box.code, 4)
    matches = client.get(find(world.box.code).url)
    assert matches.status_code == 200
    assert reverse("storage:node-detail", args=[rack.pk]) in matches.text
    assert reverse("storage:box-detail", args=[world.box.pk], fragment="box-grid") in matches.text
    assert len(matches.context["matches"]) == 2

    # The same scan can match a specimen ID, another specimen's identifier and a location.
    tech = people["technician"]
    other = register(tech, world)
    kind = catalogue(
        manager, "identifier_kind", code="DEMO", name="Synthetic code", unique_values=False
    )
    first = add(tech, other, kind, specimen.accession)
    scan = reverse("specimens:lookup")

    def exact(code):
        return client.get(scan, {"q": f" {code} "}).url

    assert exact(specimen.accession) == reverse("specimens:specimen-detail", args=[specimen.pk])
    end(manager, first)
    identifier = add(tech, other, kind, world.unit.code)
    assert exact(world.unit.code) == reverse("specimens:specimen-detail", args=[other.pk])
    shared = add(tech, specimen, kind, world.unit.code)
    assert exact(world.unit.code) == reverse(
        "specimens:specimen-list", query={"identifier": world.unit.code}
    )
    end(manager, identifier)
    end(manager, shared)
    assert exact(world.unit.code) == reverse("storage:unit-detail", args=[world.unit.pk])


def test_registers_offer_the_full_batch_and_preserve_the_selection_order(people, world, client):
    actor = people["manager"]
    client.force_login(people["viewer"])
    nodes = LayoutNode.objects.bulk_create(
        [
            LayoutNode(
                code=f"DEMO-{i:03}",
                name="Synthetic rack",
                kind="rack",
                unit=world.unit,
                created_by=actor,
                slot=i + 2,
                box_slots=1,
                path=f"DEMO-{i:03}",
            )
            for i in range(200)
        ]
    )
    Box.objects.bulk_create(
        [
            Box(
                code=f"DEMO-{i:03}",
                name="Synthetic box",
                node=node,
                slot=1,
                container_type=world.box.container_type,
                created_by=actor,
            )
            for i, node in enumerate(nodes)
        ]
    )
    for kind in ("node", "box"):
        endpoint = reverse(f"storage:{kind}-list")
        assert 'value="200"' in client.get(endpoint).text
        rows = client.get(endpoint, {"q": "DEMO-", "per_page": 200, "sort": "-code"})
        selected = list(rows.context["page_obj"])
        assert len(selected) == 200 and len({row.pk for row in selected}) == 200
        assert client.get(endpoint).context["page_obj"].paginator.per_page == 200
        preview = client.get(urls(kind, *(row.pk for row in selected))[0])
        assert [row["code"] for row in preview.context["items"]] == [row.code for row in selected]
        assert preview.context["pdf_url"]
    assert client.get(reverse("storage:unit-list"), {"per_page": 200}).status_code == 400


def test_short_stock_identifies_the_code_and_both_dimensions_before_download(
    settings, people, world, client
):
    settings.SPECIMEN_LABEL_STOCK = {"width_mm": "50.8", "height_mm": "12.7"}
    client.force_login(people["technician"])
    preview, pdf = urls("box", world.box.pk)
    for page in (client.get(preview), client.get(pdf, follow=True)):
        assert not page.context["pdf_url"]
        assert f"{world.box.code} needs" in page.text and "20.30 mm of height" in page.text
    assert not OutputRecord.objects.exists()


def test_data_matrix_fit_error_preserves_selection_and_blocks_entire_download(
    people, world, client, settings
):
    settings.SPECIMEN_LABEL_STOCK = {"width_mm": "22"}
    user = people["technician"]
    long = add_node(people["manager"], world, "SYN-" + "X" * 20)
    client.force_login(user)
    preview, pdf = urls("node", world.shelf1.pk, long.pk)
    preview += "&symbology=datamatrix"
    response = client.get(f"{pdf}&symbology=datamatrix", follow=True)
    assert response.redirect_chain == [(preview, 302)]
    assert not response.context["pdf_url"]
    assert response.context["items"][0]["matrix"]
    assert f"{long.code} needs" in response.context["items"][1]["problem"]
    assert "mm of height" in response.context["items"][1]["problem"]
    assert not OutputRecord.objects.exists()
