"""Optional, coded details and independent specimen snapshots. All data is synthetic."""

import csv
import io
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import services
from specimens.models import Specimen
from specimens.seed import seed_detail_catalogues

from .conftest import ago, child, fresh, occ_rev, register
from .test_views_actions import _derive_data, correction_data, stamp

pytestmark = pytest.mark.django_db


@pytest.fixture
def entries(people):
    return seed_detail_catalogues(actor=people["manager"])


def details(entries):
    return {
        "collection_method_id": entries["VENOUS"],
        "additive_id": entries["EDTA"],
        "processing_method_id": entries["SYN-A"],
        "procedure_reference": "SYN-REFERENCE v1",
        "visit_label": "Baseline",
    }


def test_register_split_and_correct_without_rewriting_other_specimens(
    client, people, world, entries
):
    tech = people["technician"]
    client.force_login(tech)
    page = client.post(
        reverse("specimens:specimen-create"),
        {
            "specimen_type": world.plasma.pk,
            "container_type": world.cryovial.pk,
            "quantity": "3",
            "unit": world.ml.pk,
            "collected_at": stamp(ago(180)),
            "processing_started_at": stamp(ago(100)),
            "occurred_at": stamp(ago(60)),
            "baseline_unknown": "on",
            "custodian": tech.pk,
            "reason": "Synthetic example",
            **{
                k.removesuffix("_id"): f"{v}:1" if k.endswith("_id") else v
                for k, v in details(entries).items()
            },
        },
    )
    assert page.status_code == 302, page.context["form"].errors
    parent = Specimen.objects.get()
    record = client.get(page.url)
    assert record.context["collection_interval"] == "1 h 20 min"
    for text in ("VENOUS", "EDTA", "SYN-A", "SYN-REFERENCE v1", "Baseline"):
        assert text in record.text
    registered = AuditEvent.objects.get(
        action="specimens.specimen_registered", object_id=str(parent.pk)
    )
    assert registered.after["additive"] == "EDTA"
    assert registered.after["visit_label"] == "Baseline"

    split_url = reverse("specimens:derive", args=[parent.pk])
    for kind, procedure, method in (
        ("aliquot", "", ""),
        ("derivative", "SYN-REFERENCE v2", entries["SYN-B"]),
    ):
        data = _derive_data(
            client.get(split_url),
            world,
            [{}, {}],
            kind=kind,
            procedure=procedure,
            processing_method=f"{method}:1" if method else "",
            occurred_at=stamp(ago(20 if kind == "aliquot" else 10)),
        )
        response = client.post(split_url, data)
        assert response.status_code == 302, response.context["form"].errors
        assert parent.derivations.get(kind=kind).procedure == procedure
        children = Specimen.objects.filter(parent=parent, derivation_kind=kind)
        assert children.count() == 2
        for item in children:
            expected = {
                **details(entries),
                "processing_method_id": method or entries["SYN-A"],
                "procedure_reference": procedure or parent.procedure_reference,
            }
            assert {k: getattr(item, k) for k in expected} == expected

    url = reverse("specimens:correct", args=[parent.pk])
    assert client.post(url).status_code == 403
    client.force_login(people["manager"])
    data = correction_data(client.get(url))
    response = client.post(
        url,
        {
            **data,
            "additive": f"{entries['CITRATE']}:1",
            "visit_label": "Month 6",
            "procedure_reference": "",
            "reason": "Checked against synthetic record",
        },
    )
    assert response.status_code == 302
    fresh(parent)
    assert parent.additive.code == "CITRATE" and parent.procedure_reference == ""
    assert parent.collection_method_id == entries["VENOUS"]
    correction = parent.corrections.get()
    assert correction.before == {
        "additive": "EDTA",
        "visit_label": "Baseline",
        "procedure_reference": "SYN-REFERENCE v1",
    }
    audit = AuditEvent.objects.get(action="specimens.specimen_corrected", object_id=str(parent.pk))
    assert audit.before == correction.before and audit.after["additive"] == "CITRATE"
    assert (
        Specimen.objects.filter(
            parent=parent, additive__code="EDTA", visit_label="Baseline"
        ).count()
        == 4
    )
    first, second = Specimen.objects.filter(parent=parent, derivation_kind="derivative")
    url = reverse("specimens:correct", args=[first.pk])
    assert (
        client.post(
            url,
            {
                **correction_data(client.get(url)),
                "procedure_reference": "SYN-REFERENCE v3",
                "reason": "Synthetic amendment for one child",
            },
        ).status_code
        == 302
    )
    assert fresh(first).procedure_reference == "SYN-REFERENCE v3"
    assert fresh(second).procedure_reference == "SYN-REFERENCE v2"
    assert parent.derivations.get(kind="derivative").procedure == "SYN-REFERENCE v2"


def test_inactive_entries_limits_and_missing_times(client, people, world, entries):
    tech = people["technician"]
    parent = register(
        tech, world, processing_started_at=None, processing_completed_at=None, **details(entries)
    )
    client.force_login(people["viewer"])
    page = client.get(reverse("specimens:specimen-detail", args=[parent.pk]))
    assert not page.context["collection_interval"]
    assert client.get(reverse("specimens:correct", args=[parent.pk])).status_code == 403
    for field, limit in (("visit_label", 40), ("procedure_reference", 160)):
        with pytest.raises(ValidationError, match=str(limit)):
            register(tech, world, **{field: "X" * (limit + 1)})
        with pytest.raises(ValidationError, match="one line"):
            register(tech, world, **{field: "SYN\r\nNEXT"})
    for kind in ("collection_method", "additive", "processing_method"):
        entry = getattr(parent, kind)
        kwargs = dict(
            kind=kind,
            object_id=entry.pk,
            expected_revision=entry.revision,
            reason="Synthetic correction",
        )
        with pytest.raises(PermissionDenied):
            services.save_specimen_catalogue(actor=tech, values={"is_active": False}, **kwargs)
        with pytest.raises(ValidationError, match="already used"):
            services.save_specimen_catalogue(
                actor=people["manager"], values={"code": "SYN-NEW"}, **kwargs
            )
        services.save_specimen_catalogue(
            actor=people["admin"], values={"is_active": False}, **kwargs
        )
        with pytest.raises(ValidationError, match="inactive"):
            register(tech, world, **{f"{kind}_id": entry.pk})
    assert Specimen.objects.count() == 1
    split = dict(
        actor=tech,
        parent_id=parent.pk,
        expected_revision=parent.revision,
        expected_occupancy_revision=occ_rev(parent),
        consumed=Decimal("1"),
        children=(child(world, "1"),),
        procedure="",
        occurred_at=ago(10),
        reason="Synthetic split",
    )
    with pytest.raises(ValidationError, match="inactive"):
        services.derive_specimens(kind="derivative", processing_method_id=entries["SYN-A"], **split)
    with pytest.raises(ValidationError, match="Aliquots"):
        services.derive_specimens(kind="aliquot", processing_method_id=entries["SYN-B"], **split)
    with pytest.raises(ValidationError, match="one line"):
        services.derive_specimens(kind="derivative", **{**split, "procedure": "SYN\nNEXT"})
    made = services.derive_specimens(kind="derivative", **split)[0]
    assert made.procedure_reference == parent.procedure_reference
    assert made.processing_method is None
    assert made.collection_method == parent.collection_method


@pytest.mark.parametrize("kind", ["collection_method", "additive", "processing_method"])
def test_catalogue_roles_history_and_csv(client, people, kind):
    route = kind.replace("_", "-")
    create = reverse(f"specimens:{route}-create")
    data = {"code": "SYN-DETAIL", "name": "Synthetic entry"}
    client.force_login(people["technician"])
    assert client.post(create, data).status_code == 403
    client.force_login(people["manager"])
    assert client.post(create, data).status_code == 302
    entry = services.CATALOGUES[kind].objects.get(code=data["code"])
    edit = reverse(f"specimens:{route}-edit", args=[entry.pk])
    data.update(name="Updated detail", expected_revision=1, reason="SYN-REVISION", is_active="on")
    assert client.post(edit, data).status_code == 302
    history = reverse("specimens:catalogue-history", args=[kind, entry.pk])
    assert "SYN-REVISION" in client.get(history).text
    client.force_login(people["viewer"])
    assert client.post(edit, data).status_code == 403
    assert client.get(history).status_code == 403
    assert "Updated detail" in client.get(reverse(f"specimens:{route}-list")).text
    export = client.get(reverse("specimens:catalogue-export", args=[kind]))
    rows = list(csv.reader(io.StringIO(export.content.decode())))
    assert rows == [["code", "name", "is_active"], ["SYN-DETAIL", "Updated detail", "yes"]]


def test_a_correction_cannot_make_a_code_reusable(people, world, entries):
    parent = register(people["technician"], world, additive_id=entries["EDTA"])
    manager = people["manager"]
    services.correct_specimen(
        actor=manager,
        specimen_id=parent.pk,
        expected_revision=parent.revision,
        values=services.CorrectionValues(fields=frozenset({"additive"}), additive_id=None),
        reason="No additive recorded on synthetic source",
    )
    assert fresh(parent).additive_id is None
    assert parent.corrections.get().before["additive"] == "EDTA"
    with pytest.raises(ValidationError, match="already used"):
        services.save_specimen_catalogue(
            actor=manager,
            kind="additive",
            object_id=entries["EDTA"],
            expected_revision=1,
            values={"code": "OTHER-CODE"},
            reason="Synthetic change",
        )


def test_entry_revision_checked_on_submit_and_under_lock(client, people, world, entries):
    tech = people["technician"]
    client.force_login(tech)
    parent = register(tech, world)
    url = reverse("specimens:derive", args=[parent.pk])
    key = f"{entries['SYN-A']}:1"
    page = client.get(url)
    assert key in page.text
    data = _derive_data(page, world, [{}, {}], kind="derivative", processing_method=key)
    services.save_specimen_catalogue(
        actor=people["manager"],
        kind="processing_method",
        object_id=entries["SYN-A"],
        expected_revision=1,
        values={"code": "SYN-C"},
        reason="Synthetic rename",
    )
    for action in ({}, {"add_row": "1"}, {"remove_row": "0"}):
        response = client.post(url, {**data, **action})
        assert response.status_code == 409
        assert "choice changed" in response.text
        assert 'name="processing_method"' not in response.text
    with pytest.raises(ValidationError, match="changed"):
        register(
            tech,
            world,
            processing_method_id=entries["SYN-A"],
            detail_revisions={"processing_method": 1},
        )
    assert Specimen.objects.count() == 1
    assert not parent.derivations.exists()


def test_split_without_the_new_fields_rolls_back_the_entire_debit(
    people, world, entries, monkeypatch
):
    tech = people["technician"]
    parent = register(tech, world, **details(entries))
    create = services._create_specimen

    def previous_writer(**kwargs):
        for field in (
            "collection_method",
            "additive",
            "processing_method",
            "procedure_reference",
            "visit_label",
        ):
            kwargs.pop(field)
        return create(**kwargs)

    monkeypatch.setattr(services, "_create_specimen", previous_writer)
    with pytest.raises(ValidationError, match="Reopen the split on the current version"):
        services.derive_specimens(
            actor=tech,
            parent_id=parent.pk,
            expected_revision=parent.revision,
            expected_occupancy_revision=occ_rev(parent),
            consumed=Decimal("1"),
            children=(child(world, "1"),),
            procedure="SYN-OVERRIDE",
            occurred_at=ago(10),
            kind="aliquot",
            reason="Synthetic previous version",
        )
    assert Specimen.objects.count() == 1
    assert fresh(parent).quantity_on_hand == Decimal("2")
    assert not parent.derivations.exists()
