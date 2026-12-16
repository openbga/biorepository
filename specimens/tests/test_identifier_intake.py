"""Synthetic alternate identifiers at registration, split and bulk intake (9.1)."""

import csv
import io

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse

from core.models import AuditEvent
from specimens import importing, services
from specimens.models import ImportCommit, Specimen, SpecimenIdentifier
from storage.models import Occupancy

from .conftest import ago, catalogue, codes, register
from .test_concurrency import HoldFirst, race
from .test_views_actions import _derive_data, stamp

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fast_password_hashing(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def barcode(people):
    return catalogue(people["manager"], "identifier_kind", code="BAR", name="Container barcode")


@pytest.fixture
def sender(people):
    return catalogue(
        people["manager"], "identifier_kind", code="SEND", name="Sender", unique_values=False
    )


def supplied(kind, value):
    return services.IdentifierInput(kind.pk, kind.revision, value)


def validate(actor, *rows, columns=("identifier_BAR", "identifier_SEND")):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow([*importing.COLUMNS, *columns])
    for n, cells in enumerate(rows, start=1):
        writer.writerow(
            [
                f"SYN-{n}",
                "PLASMA",
                "CRYOVIAL-2ML",
                "1.25",
                "mL",
                "2026-01-01T12:00:00Z",
                "",
                "",
                "",
                "",
                "",
                "",
                "0",
                *cells,
            ]
        )
    return importing.validate_import(actor=actor, csv_bytes=text.getvalue().encode())


def commit(actor, batch):
    return importing.commit_import(
        actor=actor, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Synthetic intake"
    )


def test_registration_retains_multiple_values_and_refuses_stale_or_duplicate_scans(
    client, people, world, barcode, sender
):
    tech = people["technician"]
    client.force_login(tech)
    url = reverse("specimens:specimen-create")
    first = supplied(barcode, "  SYN  a  ")
    second = supplied(sender, " Site-888 ")
    data = {
        "specimen_type": world.plasma.pk,
        "container_type": world.cryovial.pk,
        "quantity": "1.5",
        "unit": world.ml.pk,
        "collected_at": stamp(ago(60)),
        "occurred_at": stamp(ago(30)),
        "baseline_unknown": "on",
        "custodian": tech.pk,
        "reason": "Synthetic intake",
        first.field: first.value,
        second.field: second.value,
    }
    page = client.get(url)
    assert first.field in page.context["form"].fields
    assert "maxlength" not in str(page.context["form"][first.field])
    assert client.post(url, data).status_code == 302
    specimen = Specimen.objects.get()
    assert set(specimen.identifiers.values_list("kind__code", "value")) == {
        ("BAR", "SYN  a"),
        ("SEND", "Site-888"),
    }
    assert AuditEvent.objects.filter(action="specimens.identifier_added", actor=tech).count() == 2
    retry = client.post(url, data)
    assert specimen.accession in str(retry.context["form"].errors[first.field])
    assert retry.context["form"][second.field].value() == second.value
    services.save_specimen_catalogue(
        actor=people["manager"],
        kind="identifier_kind",
        object_id=sender.pk,
        expected_revision=sender.revision,
        values={"is_active": False},
        reason="Retired",
    )
    stale = client.post(url, {**data, first.field: "SYN-B"})
    assert "kind changed" in str(stale.context["form"].errors[second.field])
    assert stale.context["form"][second.field].value() == second.value
    assert Specimen.objects.count() == Occupancy.objects.count() == 1
    assert SpecimenIdentifier.objects.count() == 2


def test_import_uses_exact_values_and_reports_line_and_column(people, world, barcode, sender):
    tech = people["technician"]
    owner = register(tech, world, identifiers=(supplied(barcode, "SYN-1"),))
    batch = validate(
        tech,
        (" SYN-1 ", "SYN-A"),
        ("SYN-2", "SYN-A"),
        (" SYN-2 ", "SYN-A"),
        ("X" * 81, ""),
        ("SYN\nX", ""),
    )
    errors = {(e["line"], e["column"]): e["message"] for e in batch.errors}
    assert set(errors) == {(n, "identifier_BAR") for n in (2, 4, 5, 6)}
    assert owner.accession in errors[2, "identifier_BAR"]
    assert "line 3" in errors[4, "identifier_BAR"]
    assert "80 characters" in errors[5, "identifier_BAR"]
    assert "printable" in errors[6, "identifier_BAR"]
    with pytest.raises(ValidationError):
        commit(tech, batch)
    assert Specimen.objects.count() == 1
    bad = validate(tech, ("SYN",), columns=("identifier_MISSING",))
    assert [(e["line"], e["column"]) for e in bad.errors] == [(2, "identifier_MISSING")]
    repeated = validate(tech, ("A", "B"), columns=("identifier_BAR", "identifier_BAR"))
    assert "twice" in repeated.errors[0]["message"]


def test_import_template_preview_and_replay_with_repeated_sender(
    client, people, world, barcode, sender
):
    tech = people["technician"]
    client.force_login(tech)
    template = client.get(reverse("specimens:import-template"))
    header, sample = csv.reader(io.StringIO(template.content.decode("utf-8-sig")))
    assert header == [
        *importing.COLUMNS,
        *importing.DETAIL_COLUMNS,
        "parent_row_key",
        "derivation",
        "identifier_BAR",
        "identifier_SEND",
    ]
    assert len(sample) == len(header)
    batch = validate(tech, (" SYN-A ", "SYN  P"), ("syn-a", "SYN  P"), ("", ""))
    assert not batch.errors
    preview = client.get(reverse("specimens:import-detail", args=[batch.pk]))
    assert "SYN  P" in preview.content.decode()
    committed = commit(tech, batch)
    assert commit(tech, batch) == committed
    assert len(committed.specimen_ids) == 3
    assert {
        str(pk): value
        for pk, value in SpecimenIdentifier.objects.filter(kind=barcode).values_list(
            "specimen_id", "value"
        )
    } == {committed.specimen_ids[0]: "SYN-A", committed.specimen_ids[1]: "syn-a"}
    assert SpecimenIdentifier.objects.filter(kind=sender, value="SYN  P").count() == 2
    assert AuditEvent.objects.filter(action="specimens.identifier_added", actor=tech).count() == 4
    assert validate(tech, ("SYN-X",), columns=("identifier_BAR",)).is_valid
    assert validate(tech, (), columns=()).is_valid


def test_changed_kind_refuses_commit_on_its_row_and_preserves_earlier_validation(
    people, world, barcode, sender
):
    tech = people["technician"]
    batch = validate(tech, ("SYN-A", ""), ("SYN-B", "Site-1"))
    assert batch.is_valid
    services.save_specimen_catalogue(
        actor=people["manager"],
        kind="identifier_kind",
        object_id=sender.pk,
        expected_revision=sender.revision,
        values={"code": "NEW"},
        reason="Correct code",
    )
    with pytest.raises(ValidationError) as error:
        commit(tech, batch)
    assert "File line 3 (SYN-2): identifier_SEND" in str(error.value)
    assert not Specimen.objects.exists() and not SpecimenIdentifier.objects.exists()
    assert not AuditEvent.objects.filter(action="specimens.identifier_added").exists()
    batch.refresh_from_db()
    assert batch.normalized_rows[1]["identifiers"][1]["code"] == "SEND"


@pytest.mark.parametrize("kind", ["aliquot", "derivative"])
def test_split_uses_only_the_child_identifiers(client, people, world, barcode, sender, kind):
    tech = people["technician"]
    parent = register(tech, world, identifiers=(supplied(sender, "SYN-PARENT"),))
    client.force_login(tech)
    url = reverse("specimens:derive", args=[parent.pk])
    page = client.get(url)
    key = f"{barcode.pk}:{barcode.revision}"
    rows = [{"identifier_kind": key, "identifier_value": " SYN-X "}, {}]
    data = _derive_data(page, world, rows, kind=kind)
    added = client.post(url, {**data, "add_row": "1"})
    first = added.context["formset"].forms[0]
    assert (
        first["identifier_kind"].value() == key and first["identifier_value"].value() == " SYN-X "
    )
    for field in ("identifier_kind", "identifier_value"):
        error = client.post(url, {**data, f"children-0-{field}": ""})
        assert field in error.context["formset"].forms[0].errors
    stale = client.post(url, {**data, "children-0-identifier_kind": f"{barcode.pk}:999"})
    child = stale.context["formset"].forms[0]
    assert "kind changed" in str(child.errors["identifier_kind"])
    assert str(barcode.pk) not in str(child.errors["identifier_kind"])
    assert child["identifier_value"].value() == " SYN-X "
    duplicate = client.post(
        url, {**data, "children-1-identifier_kind": key, "children-1-identifier_value": "SYN-X"}
    )
    assert "already on" in str(duplicate.context["formset"].forms[1].non_field_errors())
    assert Specimen.objects.count() == 1 and SpecimenIdentifier.objects.count() == 1
    parent.refresh_from_db()
    assert parent.quantity_on_hand == 2
    assert client.post(url, data).status_code == 302
    first, second = Specimen.objects.filter(parent=parent).order_by("accession")
    assert first.identifiers.get().value == "SYN-X"
    assert not second.identifiers.exists()
    assert parent.identifiers.get().value == "SYN-PARENT"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("import_first", [False, True])
def test_concurrent_import_and_registration_claim_one_barcode(
    people, world, barcode, sender, monkeypatch, import_first
):
    tech = people["technician"]
    batch = validate(tech, ("SYN-B", ""), ("SYN-A", ""))
    assert batch.is_valid

    def register_one():
        return register(people["manager"], world, identifiers=(supplied(barcode, "SYN-A"),))

    def register_file():
        return commit(tech, batch)

    calls = (register_file, register_one) if import_first else (register_one, register_file)
    first, second = race(HoldFirst(monkeypatch), *calls)
    if import_first:
        assert isinstance(first, ImportCommit) and codes(second) == {"unique"}
        assert Specimen.objects.count() == 2
    else:
        assert isinstance(first, Specimen) and codes(second) == {"invalid_import"}
        assert "File line 3 (SYN-2): identifier_BAR" in str(second)
        assert Specimen.objects.count() == 1
        assert not ImportCommit.objects.exists()
    assert SpecimenIdentifier.objects.filter(kind=barcode, value="SYN-A").count() == 1


def test_worker_explains_newer_split_requirements_and_rolls_back(
    client, people, world, monkeypatch
):
    """An older process can serve both requests while the next migration is already live."""
    tech = people["technician"]
    parent = register(tech, world)
    client.force_login(tech)
    url = reverse("specimens:derive", args=[parent.pk])
    data = _derive_data(client.get(url), world, [{}, {}])

    def reject(**kwargs):
        with connection.cursor() as cursor:
            cursor.execute(
                "DO $$ BEGIN RAISE EXCEPTION 'Synthetic newer split check' "
                "USING ERRCODE = '23514', CONSTRAINT = 'specimens_split_details'; END $$"
            )

    monkeypatch.setattr(services.DerivationChild.objects, "create", reject)
    response = client.post(url, data)
    assert response.status_code == 422
    assert "Reopen the split on the current version" in response.text
    parent.refresh_from_db()
    assert parent.quantity_on_hand == 2 and not parent.derivations.exists()
    assert Specimen.objects.count() == 1
