"""Synthetic repository-defined specimen descriptors (13.1)."""

import csv
import io
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import exports, queries, services
from specimens.models import Specimen, SpecimenField
from specimens.services import CorrectionValues, FieldInput

from .conftest import ago, ask_disposal, catalogue, child, decide, derive, execute, register
from .test_views_actions import correction_data, stamp

pytestmark = pytest.mark.django_db


def define(actor, code, field_type, **values):
    return catalogue(
        actor,
        "specimen_field",
        code=code,
        name=f"Synthetic {code}",
        field_type=field_type,
        **values,
    )


def change(actor, definition, **values):
    return services.save_specimen_catalogue(
        actor=actor,
        kind="specimen_field",
        object_id=definition.pk,
        expected_revision=definition.revision,
        values=values,
        reason="Synthetic change",
    )


def supplied(definition, value, previous=None):
    return FieldInput(definition.pk, definition.revision, value, previous)


def test_catalogue_registration_and_correction(client, people, world):
    manager, tech = people["manager"], people["technician"]
    client.force_login(manager)
    form = {
        "code": "fill",
        "name": "Tube fill level",
        "field_type": "choice",
        "specimen_types": [world.plasma.pk],
        "options": "FULL Full\nLOW Low",
        "help_text": "Check against the mark.",
    }
    url = reverse("specimens:specimen-field-create")
    assert client.post(url, {**form, "options": "LOW Low\nlow Other"}).status_code == 422
    assert client.post(url, form).status_code == 302
    fill = SpecimenField.objects.get()
    assert fill.type_codes == "PLASMA"
    assert "Tube fill level" in client.get(reverse("specimens:specimen-field-list")).text
    number = define(manager, "ICE", "number", unit="min", decimal_places=0)
    client.force_login(tech)
    assert client.post(url, form).status_code == 403
    data = {
        "specimen_type": world.plasma.pk,
        "container_type": world.cryovial.pk,
        "quantity": "3",
        "unit": world.ml.pk,
        "collected_at": stamp(ago(120)),
        "occurred_at": stamp(ago(60)),
        "baseline_unknown": "on",
        "custodian": tech.pk,
        "reason": "Synthetic receipt",
        supplied(fill, "").field: "FULL",
    }
    page = client.post(reverse("specimens:specimen-create"), data)
    assert page.status_code == 302, page.context["form"].errors
    specimen = Specimen.objects.get()
    first = specimen.field_values.get()
    assert first.actor == tech and first.value == "FULL"
    assert "Not recorded" in client.get(page.url).text
    record = reverse("specimens:record-fields", args=[specimen.pk])
    assert f'href="{record}"' in client.get(page.url).text
    add = {"expected_revision": specimen.revision, supplied(number, "").field: "0"}
    assert client.post(record, add).status_code == 302
    assert client.post(record, add).status_code == 422
    assert "0 min" in client.get(page.url).text
    correct = reverse("specimens:correct", args=[specimen.pk])
    assert client.get(correct).status_code == 403
    client.force_login(manager)
    data = {**correction_data(client.get(correct)), supplied(fill, "", first.pk).field: "LOW"}
    assert client.post(correct, data).status_code == 422
    data["reason"] = "Checked synthetic mark"
    saved = client.post(correct, data)
    assert saved.status_code == 302, saved.context["form"].errors
    assert client.post(correct, data).status_code == 422
    assert first.replacement.value == "LOW" and first.replacement.actor == manager
    assert first.replacement.reason == data["reason"]
    specimen.refresh_from_db()
    assert specimen.revision == add["expected_revision"]
    event = AuditEvent.objects.get(action="specimens.specimen_corrected")
    assert event.before["Field FILL"] == "Full (FULL)"
    assert event.after["Field FILL"] == "Low (LOW)"
    define(manager, "LOT", "text")  # A gap remains, but only operating roles can fill it.
    client.force_login(people["viewer"])
    assert client.post(record, add).status_code == 403
    history = client.get(page.url).text
    assert all(s in history for s in ("Full (FULL)", "Low (LOW)", data["reason"]))
    assert f'href="{record}"' not in history
    assert client.get(reverse("specimens:specimen-field-edit", args=[fill.pk])).status_code == 403


def test_used_codes_retirement_and_catalogue_export(client, people, world):
    manager, tech = people["manager"], people["technician"]
    fill = define(
        manager,
        "FILL",
        "choice",
        options={"LOW": "Low", "FULL": "Full"},
        specimen_types=[world.plasma.pk],
        inherit=True,
    )
    original = supplied(fill, "LOW")
    tube = register(tech, world, field_values=[original])
    for changes in ({"code": "OTHER"}, {"options": {"FULL": "Full"}}):
        with pytest.raises(ValidationError):
            change(manager, fill, **changes)
    client.force_login(manager)
    edit = reverse("specimens:specimen-field-edit", args=[fill.pk])
    data = {
        "expected_revision": 1,
        "name": fill.name,
        "options": "FULL Full",
        "retired_options": "LOW Low",
        "specimen_types": [world.plasma.pk],
        "is_active": "on",
        "inherit": "on",
        "reason": "Revised synthetic list",
    }
    saved = client.post(edit, data)
    assert saved.status_code == 302, saved.context["form"].errors
    fill.refresh_from_db()
    assert fill.revision == 2
    audit = AuditEvent.objects.get(action="specimens.specimen_field_changed")
    assert audit.before["options"]["LOW"] == audit.after["retired_options"]["LOW"] == "Low"
    content = exports.export_catalogue(actor=people["viewer"], kind="specimen_field", filters={})
    (row,) = csv.DictReader(io.StringIO(content.decode()))
    assert (row["specimen_types"], row["retired_options"], row["inherit"]) == (
        "PLASMA",
        "LOW Low",
        "yes",
    )
    for item in (original, supplied(fill, "LOW")):
        with pytest.raises(ValidationError):
            register(tech, world, field_values=[item])
    record = reverse("specimens:specimen-detail", args=[tube.pk])
    assert "Retired option" in client.get(record).text
    (aliquot,) = derive(tech, tube, [child(world, "1")], "1")
    assert not aliquot.field_values.exists()
    fill = change(manager, fill, is_active=False)
    assert "Low (LOW)" in client.get(record).text
    with pytest.raises(ValidationError):
        register(tech, world, field_values=[supplied(fill, "FULL")])


def test_typed_values_scope_atomicity_and_roles(people, world):
    manager, tech = people["manager"], people["technician"]
    lot = define(manager, "LOT", "text")
    flag = define(manager, "MIX", "boolean")
    amount = define(
        manager, "TIME", "number", unit="min", decimal_places=6, specimen_types=[world.plasma.pk]
    )
    for places in (-1, 7, None):
        with pytest.raises(ValidationError):
            define(manager, "BAD", "number", unit="min", decimal_places=places)
    with pytest.raises(PermissionDenied):
        define(tech, "BAD", "text")
    for field, value in (
        (lot, "x" * 201),
        (flag, "true"),
        (amount, "1.0000001"),
        (amount, "NaN"),
        (amount, 1.2),
        (amount, "1000000000000"),
    ):
        with pytest.raises(ValidationError):
            register(
                tech,
                world,
                field_values=[
                    supplied(lot if field != lot else flag, "SYN" if field != lot else "no"),
                    supplied(field, value),
                ],
            )
    with pytest.raises(ValidationError):
        register(tech, world, specimen_type_id=world.serum.pk, field_values=[supplied(amount, "5")])
    assert not Specimen.objects.exists()
    assert not AuditEvent.objects.filter(action="specimens.field_recorded").exists()
    tube = register(
        tech,
        world,
        field_values=[
            supplied(lot, "  SYN-1  "),
            supplied(flag, "no"),
            supplied(amount, "-0.000001"),
        ],
    )
    assert tube.field_values.get(definition=amount).number == Decimal("-0.000001")
    assert tube.field_values.get(definition=lot).value == "SYN-1"
    assert tube.field_values.get(definition=flag).display == "No"
    with pytest.raises(ValidationError):
        change(manager, amount, unit="s")
    with pytest.raises(PermissionDenied):
        services.record_specimen_fields(
            actor=people["viewer"],
            specimen_id=tube.pk,
            expected_revision=tube.revision,
            field_values=[supplied(flag, "yes")],
        )
    with pytest.raises(PermissionDenied):
        queries.specimen_fields(actor=people["nobody"], specimen=tube)


def test_only_aliquots_copy_selected_values_once(people, world):
    manager, tech = people["manager"], people["technician"]
    lot = define(manager, "LOT", "text", inherit=True)
    flag = define(manager, "MIX", "boolean")
    parent = register(tech, world, field_values=[supplied(lot, "SYN-A"), supplied(flag, "yes")])
    version = parent.field_values.get(definition=lot)
    correction = CorrectionValues(field_values=[supplied(lot, "SYN-B", version.pk)])

    def correct():
        services.correct_specimen(
            actor=manager,
            specimen_id=parent.pk,
            expected_revision=parent.revision,
            values=correction,
            reason="Read synthetic lot",
        )

    correct()
    with pytest.raises(ValidationError):
        correct()
    (aliquot,) = derive(tech, parent, [child(world, "1")], "1")
    (derivative,) = derive(
        tech,
        parent,
        [child(world, "1", specimen_type_id=world.serum.pk)],
        "1",
        kind="derivative",
        occurred_at=ago(150),
    )
    assert aliquot.field_values.get().value == "SYN-B"
    assert not derivative.field_values.exists()
    parent.refresh_from_db()
    correction = CorrectionValues(field_values=[supplied(lot, "SYN-C", version.replacement.pk)])
    correct()
    assert aliquot.field_values.get().value == "SYN-B"


def test_renamed_option_snapshot_and_split_rollback(client, people, world, monkeypatch):
    manager, tech = people["manager"], people["technician"]
    fill = define(manager, "FILL", "choice", options={"LOW": "Low"}, inherit=True)
    tube = register(tech, world, field_values=[supplied(fill, "LOW")])
    change(manager, fill, options={"LOW": "Below mark"})
    client.force_login(manager)
    assert "Low (LOW)" in client.get(reverse("specimens:correct", args=[tube.pk])).text
    with monkeypatch.context() as patch:
        patch.setattr(services, "_write_field", lambda *args, **kwargs: None)
        with pytest.raises(ValidationError, match="Reopen the split"):
            derive(tech, tube, [child(world, "1")], "1")
    tube.refresh_from_db()
    assert tube.quantity_on_hand == 2 and not tube.derivations.exists()
    (aliquot,) = derive(tech, tube, [child(world, "1")], "1")
    entry = aliquot.field_values.get()
    assert entry.display == "Low (LOW)" and entry.definition_revision == 1


def test_disposal_approval_survives_entry_and_annotation_reserves_code(people, world):
    manager, tech = people["manager"], people["technician"]
    fill = define(manager, "FILL", "choice", options={"FULL": "Full", "LOW": "Low"})
    tube = register(tech, world)
    request = ask_disposal(tech, tube)
    decide(people["approver"], request)
    tube.refresh_from_db()
    services.record_specimen_fields(
        actor=tech,
        specimen_id=tube.pk,
        expected_revision=tube.revision,
        field_values=[supplied(fill, "FULL")],
    )
    execute(tech, request)
    tube.refresh_from_db()
    entry = tube.field_values.get()
    annotation = services.correct_specimen(
        actor=manager,
        specimen_id=tube.pk,
        expected_revision=tube.revision,
        values=CorrectionValues(field_values=[supplied(fill, "LOW", entry.pk)]),
        reason="Checked mark",
    )
    assert annotation.annotation and tube.field_values.get().value == "FULL"
    with pytest.raises(ValidationError, match="changed"):
        services.correct_specimen(
            actor=manager,
            specimen_id=tube.pk,
            expected_revision=tube.revision,
            values=CorrectionValues(field_values=[supplied(fill, "LOW", entry.pk)]),
            reason="Checked mark",
        )
    with pytest.raises(ValidationError, match="Retired options"):
        change(manager, fill, options={"FULL": "Full"})
    change(manager, fill, options={"FULL": "Full"}, retired_options={"LOW": "Low"})


def test_editor_open_during_first_use_cannot_partially_save(client, people, world):
    manager = people["manager"]
    with pytest.raises(ValidationError, match="active option"):
        define(manager, "FILL", "choice", retired_options={"LOW": "Low"})
    field = define(manager, "ICE", "number", unit="min", decimal_places=0)
    client.force_login(manager)
    url = reverse("specimens:specimen-field-edit", args=[field.pk])
    form = client.get(url).context["form"]
    assert not form.fields["unit"].disabled
    register(people["technician"], world, field_values=[supplied(field, "5")])
    response = client.post(
        url,
        {
            "expected_revision": 1,
            "code": "ICE",
            "field_type": "number",
            "unit": "s",
            "decimal_places": 0,
            "name": "Seconds",
            "is_active": "on",
            "reason": "Synthetic change",
        },
    )
    assert response.status_code == 422 and "unit" in response.context["form"].errors
    field.refresh_from_db()
    assert field.name != "Seconds" and field.unit == "min"
