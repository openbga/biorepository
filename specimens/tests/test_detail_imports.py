"""Collection and processing columns across validation, registration and export."""

import csv
import io

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from specimens import importing, services
from specimens.models import ImportCommit, Specimen
from specimens.seed import seed_detail_catalogues

from .test_identifier_intake import commit, validate
from .test_views_actions import correction_data

pytestmark = pytest.mark.django_db
COLUMNS = (
    "collection_method",
    "additive",
    "processing_method",
    "procedure_reference",
    "visit_label",
)


@pytest.fixture
def entries(people):
    return seed_detail_catalogues(actor=people["manager"])


def edit(people, entries, **values):
    services.save_specimen_catalogue(
        actor=people["manager"],
        kind="additive",
        object_id=entries["EDTA"],
        expected_revision=1,
        values=values,
        reason="Synthetic catalogue change",
    )


def test_details_round_trip_through_single_line_correction_controls(client, people, world, entries):
    tech = people["technician"]
    invalid = validate(
        tech,
        ("VENOUS", "EDTA", "SYN-A", "SYN-PROC\r\nV2", "Month\n6"),
        ("VENOUS", "EDTA", "SYN-B", "REF\r2", "Visit 2"),
        columns=COLUMNS,
    )
    assert [(e["line"], e["row_key"], e["column"]) for e in invalid.errors] == [
        (2, "SYN-1", "procedure_reference"),
        (2, "SYN-1", "visit_label"),
        (5, "SYN-2", "procedure_reference"),
    ]
    assert all("one line" in e["message"] for e in invalid.errors)
    with pytest.raises(ValidationError):
        commit(tech, invalid)
    assert not Specimen.objects.exists()

    details = ("VENOUS", "EDTA", "SYN-A", "SYN-PROC, V2", "Month  6")
    result = commit(tech, validate(tech, details, columns=COLUMNS))
    specimen = Specimen.objects.get(pk=result.specimen_ids[0])
    client.force_login(people["manager"])
    url = reverse("specimens:correct", args=[specimen.pk])
    page = client.get(url)
    data = correction_data(page)
    form = page.context["form"]
    for field in COLUMNS:
        data[field] = form[field].value()
    data.update(additive=f"{entries['CITRATE']}:1", reason="Synthetic additive correction")
    assert client.post(url, data).status_code == 302
    specimen.refresh_from_db()
    assert (specimen.procedure_reference, specimen.visit_label) == details[-2:]
    assert specimen.corrections.get().after == {"additive": "CITRATE"}


def test_unknown_inactive_and_long_values_identify_the_row_and_column(people, world, entries):
    edit(people, entries, is_active=False)
    tech = people["technician"]
    batch = validate(
        tech,
        ("VENOUS", "CITRATE", "SYN-B", "SYN-1", "Baseline"),
        ("UNKNOWN", "EDTA", "MISSING", "a" * 161, "b" * 41),
        columns=COLUMNS,
    )
    assert {(e["line"], e["row_key"], e["column"]) for e in batch.errors} == {
        (3, "SYN-2", name) for name in COLUMNS
    }
    assert "inactive" in next(e["message"] for e in batch.errors if e["column"] == "additive")
    with pytest.raises(ValidationError):
        commit(tech, batch)
    assert not Specimen.objects.exists()


@pytest.mark.parametrize("change", [{"code": "OTHER-CODE"}, {"is_active": False}])
def test_renamed_or_retired_after_validation_blocks_every_row(people, world, entries, change):
    tech = people["technician"]
    batch = validate(tech, ("CITRATE",), ("EDTA",), columns=("additive",))
    assert not batch.errors
    edit(people, entries, **change)
    if "code" in change:
        services.save_specimen_catalogue(
            actor=people["manager"],
            kind="additive",
            object_id=None,
            expected_revision=None,
            values={"code": "EDTA", "name": "Replacement entry"},
            reason="Synthetic replacement",
        )
    with pytest.raises(ValidationError, match=r"File line 3 \(SYN-2\): additive: EDTA"):
        commit(tech, batch)
    assert not ImportCommit.objects.exists() and not Specimen.objects.exists()


def test_optional_columns_register_preview_filters_and_csv(client, people, world, entries):
    tech = people["technician"]
    client.force_login(tech)
    expected = ("VENOUS", "EDTA", "SYN-A", "=SYN-REF, v1", "Baseline")
    batch = validate(
        tech,
        ("venous", "edta", "SYN-A", " =SYN-REF, v1 ", " Baseline "),
        ("VENOUS", "CITRATE", "SYN-B", "SYN-2", "Month 6"),
        ("OTHER", "", "SYN-B", "", "Baseline 2"),
        ("", "", "", "", ""),
        columns=COLUMNS,
    )
    assert batch.schema_version == importing.SCHEMA_VERSION and not batch.errors
    preview = client.get(reverse("specimens:import-detail", args=[batch.pk]))
    assert all(value in preview.text for value in expected)
    result = commit(tech, batch)
    first = Specimen.objects.get(pk=result.specimen_ids[0])
    assert first.procedure_reference == "=SYN-REF, v1"
    assert first.additive_id == entries["EDTA"]
    blank = Specimen.objects.get(pk=result.specimen_ids[3])
    assert blank.collection_method is None and not blank.visit_label
    # Retired entries remain available when filtering historical records.
    edit(people, entries, is_active=False)
    client.force_login(people["viewer"])
    url = reverse("specimens:specimen-list")
    filters = {
        "collection_method": entries["VENOUS"],
        "additive": entries["EDTA"],
        "processing_method": entries["SYN-A"],
        "visit_label": "BASELINE",
    }
    for name, count in (
        ("collection_method", 2),
        ("additive", 1),
        ("processing_method", 1),
        ("visit_label", 1),
    ):
        response = client.get(url, {name: filters[name]})
        assert response.context["page_obj"].paginator.count == count
    page = client.get(url, filters)
    assert list(page.context["page_obj"]) == [first]
    assert all(f'data-vr-col="{column}"' in page.text for column in COLUMNS)
    exported = client.get(page.context["export_url"])
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(rows) == 1 and rows[0]["accession"] == first.accession
    assert tuple(rows[0][col] for col in COLUMNS) == (*expected[:3], "'" + expected[3], expected[4])
    for invalid in (
        {"additive": "unknown"},
        {"visit_label": "x" * 41},
        {"additive": [entries["EDTA"], ""]},
    ):
        page = client.get(url, invalid)
        assert not page.context["export_url"] and not list(page.context["page_obj"])
        assert client.get(reverse("specimens:export"), invalid).status_code == 302


def test_older_previews_keep_their_meaning(people, world, monkeypatch):
    tech = people["technician"]
    with monkeypatch.context() as old:
        old.setattr(importing, "SCHEMA_VERSION", 4)
        batch = validate(tech, (), columns=())
    assert batch.schema_version == 4
    result = commit(tech, batch)
    old_row = Specimen.objects.get(pk=result.specimen_ids[0])
    assert not old_row.procedure_reference and old_row.additive_id is None
