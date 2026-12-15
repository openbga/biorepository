"""Location labels use the same stock as specimen labels and only the immutable code."""

from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import labels, queries
from specimens.models import OutputRecord
from storage import services as storage

from .conftest import register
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


def test_pdf_and_audit_preserve_order_and_stock(people, world, client):
    weasyprint_or_skip()
    actor = people["viewer"]
    client.force_login(actor)
    _, pdf = urls("box", world.box2.pk, world.box.pk)
    response = client.get(pdf)
    assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert response["Cache-Control"] == "no-store"
    output = OutputRecord.objects.get(kind="labels")
    event = AuditEvent.objects.get(action="specimens.location_labels_printed")
    assert output.count == 2 and output.actor == event.actor == actor
    assert event.object_id == str(output.pk) and event.after == {"count": 2, **output.details}
    assert output.details == {
        "codes": [world.box2.code, world.box.code],
        "location_kind": "box",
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
    page = client.get(urls("box", *([world.box.pk] * 200))[0])
    assert len(page.context["items"]) == 200 and page.context["pdf_url"]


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
