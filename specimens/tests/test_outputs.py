"""Labels, CSV import and exports: outputs."""

import csv
import io
import os
from datetime import UTC, datetime

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from specimens import exports, importing, labels
from specimens.models import CustodyEvent, ImportCommit, OutputRecord, Specimen
from storage.models import Occupancy

from .conftest import register

pytestmark = pytest.mark.django_db


def weasyprint_or_skip():
    try:
        import weasyprint  # noqa: F401
    except OSError as exc:
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            raise
        pytest.skip(f"WeasyPrint native libraries unavailable: {str(exc)[:80]}")


def test_label_pdf_has_one_page_per_label_and_is_audited(people, world):
    weasyprint_or_skip()
    specimen = register(people["technician"], world)
    pdf = labels.render_labels(actor=people["viewer"], specimen_ids=(specimen.pk, specimen.pk))
    assert pdf.startswith(b"%PDF")
    record = OutputRecord.objects.get(kind="labels")
    assert record.count == 2 and record.details["accessions"] == [specimen.accession] * 2
    assert AuditEvent.objects.filter(action="specimens.labels_printed").count() == 1


def test_label_barcode_must_fit_the_stock(people, world):
    specimen = register(people["technician"], world)
    narrow = labels.LabelStock("TINY", 1, labels.Decimal("20"), labels.Decimal("10"))
    with pytest.raises(ValidationError):
        labels.barcode_svg(specimen.accession, narrow)


CSV_HEADER = ",".join(importing.COLUMNS)


def csv_bytes(*rows):
    return ("\n".join([CSV_HEADER, *rows]) + "\n").encode()


def test_import_validates_then_commits_all_rows_once(people, world):
    tech = people["technician"]
    good = csv_bytes(
        "R1,PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,BOX-001,C3,",
        "R2,plasma,CRYOVIAL-2ML,0.25,mL,2026-01-01T09:00:00Z,,,,,,,2",
    )
    batch = importing.validate_import(actor=tech, csv_bytes=good)
    assert batch.errors == [] and batch.row_count == 2
    assert not Specimen.objects.exists()  # validation registers nothing
    commit = importing.commit_import(
        actor=tech, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Shipment 7"
    )
    assert len(commit.specimen_ids) == 2
    again = importing.commit_import(
        actor=tech, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Shipment 7"
    )
    assert again.pk == commit.pk and ImportCommit.objects.count() == 1
    assert Specimen.objects.filter(occupancy__position__label="C3").count() == 1


def test_import_reports_row_errors_and_unknown_columns(people, world):
    bad = csv_bytes(
        "R1,PLASMA,CRYOVIAL-2ML,1.1234567,mL,2026-01-01T09:00:00Z,,,P-999999,,BOX-001,,",
        "R1,NOPE,CRYOVIAL-2ML,1,ML,2999-01-01T09:00:00Z,,,,,,,x",
    )
    batch = importing.validate_import(actor=people["technician"], csv_bytes=bad)
    columns = {(e["line"], e["column"]) for e in batch.errors}
    assert {(2, "quantity"), (2, "participant_code"), (2, "position_label")} <= columns
    assert {
        (3, "row_key"),
        (3, "specimen_type"),
        (3, "unit"),
        (3, "collected_at"),
        (3, "baseline_thaws"),
    } <= columns
    with pytest.raises(ValidationError):
        importing.commit_import(
            actor=people["technician"], batch_id=batch.pk, expected_sha256=batch.sha256, reason="x"
        )
    header = importing.validate_import(
        actor=people["technician"], csv_bytes=b"row_key,donor_name\nR1,x\n"
    )
    assert "Unknown columns: donor_name" in header.errors[0]["message"]


def test_export_escapes_formula_cells_and_records_the_selection(people, world):
    register(people["technician"], world)
    data = exports.export_specimens(actor=people["viewer"], filters={"status": "available"})
    lines = data.decode().splitlines()
    assert lines[0].startswith("accession,status") and len(lines) == 2
    assert exports.safe_cell("=1+1") == "'=1+1" and exports.safe_cell("-2") == "'-2"
    assert OutputRecord.objects.get(kind="export").count == 1


def test_specimen_export_separates_registration_from_system_recording(people, world):
    tech = people["technician"]
    occurred = datetime.fromisoformat("2025-11-02T01:30:05.012344-04:00")
    specimen = register(
        tech,
        world,
        collected_at=occurred,
        processing_started_at=None,
        processing_completed_at=None,
        occurred_at=occurred,
    )
    # An existing record can have a system timestamp without a registration custody event.
    legacy = Specimen.objects.create(
        accession="VP-000123",
        occupancy=Occupancy.objects.create(created_by=tech, last_occurred_at=occurred),
        specimen_type=world.plasma,
        container_type=world.cryovial,
        unit=world.ml,
        quantity_on_hand=1,
        collected_at=occurred,
        registered_by=tech,
        custodian=tech,
    )

    legacy.custody.create(
        kind=CustodyEvent.Kind.TRANSFER,
        occurred_at=occurred,
        actor=tech,
        from_custodian=people["manager"],
        to_custodian=tech,
        reason="Synthetic custody handover",
    )

    data = exports.export_specimens(actor=people["viewer"], filters={})
    reader = csv.DictReader(io.StringIO(data.decode()))
    assert reader.fieldnames[17:19] == ["location", "registration_occurred_at_utc"]
    assert reader.fieldnames[19:] == [
        "collection_method",
        "additive",
        "processing_method",
        "procedure_reference",
        "visit_label",
        "visit_study_code",
        "visit_code",
    ]
    rows = {row["accession"]: row for row in reader}
    assert (
        rows[specimen.accession]["registration_occurred_at_utc"]
        == "2025-11-02T05:30:05.012344+00:00"
    )
    assert rows[legacy.accession]["registration_occurred_at_utc"] == ""
    for item in (specimen, legacy):
        assert (
            rows[item.accession]["registered_at_utc"]
            == item.registered_at.astimezone(UTC).isoformat()
        )
