"""Legacy inventory registration preserves its lineage and as-imported quantities."""

import csv
import io
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import importing
from specimens.models import Derivation, ImportCommit, OutputRecord, Specimen, ThawEvent
from specimens.seed import seed_detail_catalogues
from storage.models import Occupancy

from .conftest import check_out, stored
from .test_import_export import commit

pytestmark = pytest.mark.django_db

PRIMARY = {
    "row_key": "ROOT",
    "specimen_type": "PLASMA",
    "container_type": "CRYOVIAL-2ML",
    "unit": "mL",
    "quantity": "1.000001",
    "collected_at": "2026-01-01T09:00:00.123456Z",
    "processing_started_at": "2026-01-01T10:00:00Z",
    "processing_completed_at": "2026-01-01T11:00:00Z",
    "participant_code": "P-000123",
    "collection_code": "DEMO",
    "baseline_thaws": "2",
}
ALIQUOT = {
    "row_key": "CHILD",
    "specimen_type": "PLASMA",
    "container_type": "CRYOVIAL-2ML",
    "unit": "mL",
    "quantity": "1.000002",
    "parent_row_key": "ROOT",
    "derivation": "aliquot",
}
DERIVATIVE = {
    **ALIQUOT,
    "row_key": "EXTRACT",
    "parent_row_key": "CHILD",
    "derivation": "derivative",
}


def validate(actor, *rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, (*importing.COLUMNS, *importing.DETAIL_COLUMNS, *importing.LINEAGE_COLUMNS)
    )
    writer.writeheader()
    writer.writerows(rows)
    return importing.validate_import(
        actor=actor, csv_bytes=buffer.getvalue().encode(), filename="synthetic-inventory.csv"
    )


def test_import_rows_show_swapped_parents_that_leave_totals_unchanged(client, people, world):
    actor = people["technician"]
    colleague = people["technician2"]
    parent_a = dict(PRIMARY, row_key="=SOURCE-A")
    parent_b = dict(PRIMARY, row_key="'=SOURCE-A")
    child_a = dict(ALIQUOT, row_key="SOURCE-A1", box_code=world.box.code, position_label="A1")
    child_b = dict(
        ALIQUOT,
        row_key="SOURCE-B1",
        box_code=world.box.code,
        position_label="A2",
        quantity="0.000003",
    )
    expected_parents = (("=SOURCE-A", "'=SOURCE-A"), ("'=SOURCE-A", "=SOURCE-A"))
    batches = [
        validate(
            actor,
            dict(child_a, parent_row_key=first),
            parent_a,
            dict(child_b, parent_row_key=second),
            parent_b,
        )
        for first, second in expected_parents
    ]
    assert all(batch.is_valid for batch in batches)
    totals = [importing.reconciliation_rows(batch) for batch in batches]
    assert totals[0] == totals[1]

    client.force_login(colleague)
    header = [
        "file_line",
        "row_key",
        "parent_row_key",
        "derivation",
        "specimen_type",
        "container_type",
        "quantity",
        "unit",
        "collection_code",
        "box_code",
        "position_label",
    ]
    for batch, parents in zip(batches, expected_parents, strict=True):
        detail_url = reverse("specimens:import-detail", args=[batch.pk])
        rows_url = reverse("specimens:import-rows", args=[batch.pk])
        assert rows_url in client.get(detail_url).text
        response = client.get(rows_url)
        assert response.status_code == 200
        assert response["Content-Disposition"] == 'attachment; filename="specimen-import-rows.csv"'
        assert response["Cache-Control"] == "no-store"
        first, second = (f"'{key}" for key in parents)
        assert list(csv.reader(io.StringIO(response.text))) == [
            header,
            [
                "2",
                "SOURCE-A1",
                first,
                "aliquot",
                "PLASMA",
                "CRYOVIAL-2ML",
                "1.000002",
                "mL",
                "DEMO",
                world.box.code,
                "A1",
            ],
            [
                "3",
                "'=SOURCE-A",
                "",
                "primary",
                "PLASMA",
                "CRYOVIAL-2ML",
                "1.000001",
                "mL",
                "DEMO",
                "",
                "",
            ],
            [
                "4",
                "SOURCE-B1",
                second,
                "aliquot",
                "PLASMA",
                "CRYOVIAL-2ML",
                "0.000003",
                "mL",
                "DEMO",
                world.box.code,
                "A2",
            ],
            [
                "5",
                "''=SOURCE-A",
                "",
                "primary",
                "PLASMA",
                "CRYOVIAL-2ML",
                "1.000001",
                "mL",
                "DEMO",
                "",
                "",
            ],
        ]
        details = {"list": "import rows", "batch": str(batch.pk)}
        record = OutputRecord.objects.get(kind="export", details=details)
        assert (record.actor, record.count) == (colleague, 4)
        event = AuditEvent.objects.get(action="specimens.export", object_id=str(record.pk))
        assert event.after == {"count": 4, **details}
        assert client.post(rows_url).status_code == 405
        for role in ("viewer", "nobody"):
            client.force_login(people[role])
            assert client.get(rows_url).status_code == 403
        client.force_login(colleague)

    assert OutputRecord.objects.count() == 2
    assert not Specimen.objects.exists()
    assert not Occupancy.objects.exists()
    assert not ImportCommit.objects.exists()


@pytest.mark.parametrize("state", ["invalid", "expired", "committed"])
def test_import_rows_require_a_batch_ready_to_commit(client, people, world, monkeypatch, state):
    actor = people["technician"]
    batch = validate(actor, ALIQUOT) if state == "invalid" else validate(actor, PRIMARY)
    if state == "committed":
        commit(actor, batch)
    elif state == "expired":
        monkeypatch.setattr(timezone, "now", lambda: batch.expires_at + timedelta(seconds=1))
    client.force_login(actor)
    path = reverse("specimens:import-rows", args=[batch.pk])
    assert path not in client.get(reverse("specimens:import-detail", args=[batch.pk])).text
    assert client.get(path).status_code == 400
    assert not OutputRecord.objects.exists()


def test_import_receipt_maps_source_rows_to_assigned_ids_after_checkout(client, people, world):
    actor = people["technician"]
    colleague = people["technician2"]
    batch = validate(
        actor,
        dict(
            ALIQUOT,
            row_key="=SYNTHETIC",
            parent_row_key="'=SYNTHETIC",
            box_code=world.box.code,
            position_label="A1",
        ),
        dict(PRIMARY, row_key="'=SYNTHETIC"),
    )
    page_url = reverse("specimens:import-detail", args=[batch.pk])
    receipt_url = reverse("specimens:import-receipt", args=[batch.pk])
    client.force_login(colleague)
    assert receipt_url not in client.get(page_url).text
    assert client.get(receipt_url).status_code == 400
    assert not OutputRecord.objects.exists()

    commit(actor, batch)
    parent = Specimen.objects.get(parent__isnull=True)
    child = Specimen.objects.get(parent=parent)
    page = client.get(page_url)
    assert receipt_url in page.text
    assert [(s.accession, row["line"], row["row_key"]) for s, row in page.context["created"]] == [
        (child.accession, 2, "=SYNTHETIC"),
        (parent.accession, 3, "'=SYNTHETIC"),
    ]
    response = client.get(receipt_url)
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="specimen-import-receipt.csv"'
    assert response["Cache-Control"] == "no-store"
    assert list(csv.reader(io.StringIO(response.text))) == [
        ["file_line", "row_key", "accession"],
        ["2", "'=SYNTHETIC", child.accession],
        ["3", "''=SYNTHETIC", parent.accession],
    ]
    details = {"list": "import receipt", "batch": str(batch.pk)}
    record = OutputRecord.objects.get(kind="export", details=details)
    assert (record.actor, record.count) == (colleague, 2)
    event = AuditEvent.objects.get(action="specimens.export", object_id=str(record.pk))
    assert (event.actor, event.after) == (colleague, {"count": 2, **details})
    assert client.post(receipt_url).status_code == 405

    check_out(colleague, child, colleague, occurred_at=timezone.now())
    assert client.get(receipt_url).content == response.content
    for role in ("viewer", "nobody"):
        client.force_login(people[role])
        assert client.get(receipt_url).status_code == 403
    assert OutputRecord.objects.filter(kind="export", details=details).count() == 2


def test_import_receipt_labels_legacy_record_numbers(client, people, world, monkeypatch):
    actor = people["technician"]
    monkeypatch.setattr(importing, "SCHEMA_VERSION", 1)
    batch = validate(actor, PRIMARY)
    commit(actor, batch)

    client.force_login(actor)
    response = client.get(reverse("specimens:import-receipt", args=[batch.pk]))
    assert response.status_code == 200
    assert list(csv.reader(io.StringIO(response.text))) == [
        ["csv_record", "row_key", "accession"],
        ["2", "ROOT", Specimen.objects.get().accession],
    ]


def test_import_lineage_totals_and_history(client, people, world):
    details = seed_detail_catalogues(actor=people["manager"])
    actor = people["technician"]
    batch = validate(
        actor,
        dict(
            DERIVATIVE, specimen_type="SERUM", processing_method="SYN-B", procedure_reference="V2"
        ),
        dict(ALIQUOT, box_code=world.box.code, position_label="A1"),
        dict(
            PRIMARY,
            collection_method="VENOUS",
            additive="EDTA",
            processing_method="SYN-A",
            visit_label="Baseline",
            procedure_reference="V1",
        ),
        dict(PRIMARY, row_key="SINGLE", collection_code="", quantity="0.000003"),
    )
    assert not batch.errors
    assert not Specimen.objects.exists()
    assert not Occupancy.objects.exists()

    client.force_login(actor)
    detail_url = reverse("specimens:import-detail", args=[batch.pk])
    totals_url = reverse("specimens:import-totals", args=[batch.pk])
    page = client.get(detail_url)
    assert "Inventory totals" in page.text and "Parent row key" in page.text
    download = client.get(totals_url)
    assert download.status_code == 200
    assert OutputRecord.objects.filter(details__batch=str(batch.pk)).exists()
    assert list(csv.reader(io.StringIO(download.content.decode()))) == [
        ["Group", "Code or kind", "Unit", "Count", "Amount"],
        ["Families", "", "", "1", ""],
        ["Box", "", "", "3", ""],
        ["Box", world.box.code, "", "1", ""],
        ["Collection", "", "", "1", ""],
        ["Collection", "DEMO", "", "3", ""],
        ["Lineage", "Aliquot", "", "1", ""],
        ["Lineage", "Derivative", "", "1", ""],
        ["Lineage", "Primary", "", "2", ""],
        ["Specimen type", "PLASMA", "", "3", ""],
        ["Specimen type", "SERUM", "", "1", ""],
        ["Amount by type and unit", "PLASMA", "mL", "", "2.000006"],
        ["Amount by type and unit", "SERUM", "mL", "", "1.000002"],
    ]

    result = commit(actor, batch)
    assert commit(actor, batch).pk == result.pk
    extract, child, root, single = (Specimen.objects.get(pk=pk) for pk in result.specimen_ids)
    assert (extract.parent, child.parent, single.parent) == (child, root, None)
    for specimen, expected_quantity, method, procedure in (
        (root, "1.000001", "SYN-A", "V1"),
        (child, "1.000002", "SYN-A", "V1"),
        (extract, "1.000002", "SYN-B", "V2"),
    ):
        assert specimen.quantity_on_hand == Decimal(expected_quantity)
        assert specimen.ledger.get().delta == Decimal(expected_quantity)
        assert specimen.thaws.get(kind=ThawEvent.Kind.BASELINE).count == 2
        assert specimen.participant_id == root.participant_id
        assert specimen.collection_id == root.collection_id
        assert specimen.collected_at == root.collected_at
        assert specimen.processing_started_at == root.processing_started_at
        assert specimen.processing_completed_at == root.processing_completed_at
        assert specimen.collection_method_id == details["VENOUS"]
        assert specimen.additive_id == details["EDTA"]
        assert specimen.processing_method_id == details[method]
        assert specimen.visit_label == "Baseline"
        assert specimen.procedure_reference == procedure
    assert set(batch.derivations.values_list("consumed", flat=True)) == {Decimal(0)}
    assert batch.derivations.count() == 2
    assert child.origin.derivation.procedure == ""
    assert extract.origin.derivation.procedure == "V2"
    assert AuditEvent.objects.filter(action="specimens.lineage_imported").count() == 2
    parent_page = client.get(reverse("specimens:specimen-detail", args=[root.pk]))
    assert "Aliquots imported" in parent_page.text
    assert "synthetic-inventory.csv" in parent_page.text
    assert client.get(totals_url).content == download.content
    assert "Registered specimens" in client.get(detail_url).text
    for role in ("viewer", "nobody"):
        client.force_login(people[role])
        assert client.get(totals_url).status_code == 403


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([ALIQUOT], {("CHILD", "parent_row_key")}),
        ([dict(ALIQUOT, parent_row_key="CHILD")], {("CHILD", "parent_row_key")}),
        (
            [dict(ALIQUOT, parent_row_key="EXTRACT"), DERIVATIVE],
            {("CHILD", "parent_row_key"), ("EXTRACT", "parent_row_key")},
        ),
        (
            [ALIQUOT, PRIMARY, PRIMARY],
            {("CHILD", "parent_row_key"), ("ROOT", "row_key")},
        ),
        (
            [dict(ALIQUOT, specimen_type="SERUM", unit="uL"), PRIMARY],
            {("CHILD", "specimen_type"), ("CHILD", "unit")},
        ),
        (
            [
                dict(ALIQUOT, participant_code="P-000123", collected_at=PRIMARY["collected_at"]),
                PRIMARY,
            ],
            {("CHILD", "participant_code"), ("CHILD", "collected_at")},
        ),
        (
            [DERIVATIVE, ALIQUOT, dict(PRIMARY, collected_at="")],
            {("ROOT", "collected_at"), ("CHILD", "parent_row_key"), ("EXTRACT", "parent_row_key")},
        ),
        (
            [dict(ALIQUOT, derivation=""), dict(PRIMARY, derivation="aliquot")],
            {("CHILD", "derivation"), ("CHILD", "parent_row_key"), ("ROOT", "derivation")},
        ),
    ],
)
def test_invalid_lineage_names_rows_and_columns(people, world, rows, expected):
    actor = people["technician"]
    batch = validate(actor, *rows)
    assert {(error["row_key"], error["column"]) for error in batch.errors} == expected
    assert importing.reconciliation_rows(batch) == []
    with pytest.raises(ValidationError):
        commit(actor, batch)
    assert not Specimen.objects.exists()


def test_claim_after_validation_rolls_back_parent_and_child_history(people, world):
    actor = people["technician"]
    position = world.position("A1")
    batch = validate(
        actor, dict(ALIQUOT, box_code=position.box.code, position_label=position.label), PRIMARY
    )
    assert not batch.errors
    stored(actor, world, position=position.label)
    with pytest.raises(ValidationError, match=r"File line 2 \(CHILD\)"):
        commit(actor, batch)
    assert Specimen.objects.count() == 1
    assert not Derivation.objects.exists()
    assert not ImportCommit.objects.exists()
    assert not AuditEvent.objects.filter(action="specimens.lineage_imported").exists()


def test_only_imported_derivations_can_have_zero_consumption(people, world):
    actor = people["technician"]
    batch = validate(actor, ALIQUOT, PRIMARY)
    commit(actor, batch)
    original = batch.derivations.get()
    fields = {
        "parent": original.parent,
        "kind": original.kind,
        "unit": original.unit,
        "actor": actor,
        "occurred_at": original.occurred_at,
        "reason": "Synthetic test",
    }
    for source, amount in ((None, 0), (batch, 1)):
        with pytest.raises(IntegrityError), transaction.atomic():
            Derivation.objects.create(**fields, imported_from=source, consumed=amount)
