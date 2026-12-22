"""Repository-defined fields from the source CSV to the filtered specimen export."""

import csv
import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import exports, importing, services
from specimens.models import OutputRecord, Specimen

from .test_identifier_intake import commit, validate
from .test_import_lineage import ALIQUOT, DERIVATIVE, PRIMARY
from .test_specimen_fields import change, define, supplied

pytestmark = pytest.mark.django_db


def test_field_columns_and_values_checked_before_and_during_commit(people, world):
    manager, tech = people["manager"], people["technician"]
    fill = define(manager, "FILL", "choice", options={"LOW": "Low"}, retired_options={"OLD": "Old"})
    define(manager, "ICE", "number", decimal_places=0, unit="min")
    define(manager, "LOT", "text", specimen_types=[world.serum.pk])
    define(manager, "MIX", "boolean")
    invalid = validate(
        tech,
        ("OLD", "0.1", "SYN", "true", "", ""),
        columns=("field_FILL", "field_ICE", "field_LOT", "field_MIX", "field_fill", "field_BAD"),
    )
    assert [(e["line"], e["row_key"], e["column"]) for e in invalid.errors] == [
        (2, "SYN-1", f"field_{code}") for code in ("FILL", "ICE", "LOT", "MIX", "fill", "BAD")
    ]
    with pytest.raises(ValidationError):
        commit(tech, invalid)
    ready = validate(tech, ("", "0"), ("LOW", "1"), columns=("field_FILL", "field_ICE"))
    assert ready.is_valid
    with pytest.raises(PermissionDenied):
        commit(people["viewer"], ready)
    change(manager, fill, is_active=False)
    with pytest.raises(ValidationError, match=r"File line 3 \(SYN-2\): field_FILL"):
        commit(tech, ready)
    assert not Specimen.objects.exists()
    assert not AuditEvent.objects.filter(action="specimens.field_recorded").exists()
    assert validate(tech, ("LOW",), columns=("field_FILL",)).errors[0]["column"] == "field_FILL"


def test_aliquot_inheritance_in_file_order_and_conflicting_values(people, world):
    manager, tech = people["manager"], people["technician"]
    define(manager, "ICE", "number", decimal_places=0, unit="min", inherit=True)
    define(manager, "LOT", "text")

    def batch(override):
        source = io.StringIO()
        writer = csv.DictWriter(
            source, (*importing.COLUMNS, *importing.LINEAGE_COLUMNS, "field_ICE", "field_LOT")
        )
        writer.writeheader()
        writer.writerows(
            [
                dict(ALIQUOT, row_key="GRAND", parent_row_key="CHILD"),
                DERIVATIVE,
                dict(ALIQUOT, field_ICE=override, field_LOT="SYN-CHILD"),
                dict(PRIMARY, field_ICE="5", field_LOT="SYN-PARENT"),
            ]
        )
        return importing.validate_import(actor=tech, csv_bytes=source.getvalue().encode())

    invalid = batch("6")
    assert [(e["line"], e["column"]) for e in invalid.errors] == [
        (2, "parent_row_key"),
        (3, "parent_row_key"),
        (4, "field_ICE"),
    ]
    ready = batch("")
    assert ready.is_valid
    result = commit(tech, ready)
    assert commit(tech, ready) == result
    assert [
        sorted(Specimen.objects.get(pk=pk).field_values.values_list("value", flat=True))
        for pk in result.specimen_ids
    ] == [["5"], [], ["5", "SYN-CHILD"], ["5", "SYN-PARENT"]]
    assert AuditEvent.objects.filter(action="specimens.field_recorded", actor=tech).count() == 5


def test_current_field_values_filter_display_and_export_together(client, people, world):
    manager, tech = people["manager"], people["technician"]
    define(manager, "MIX", "boolean")
    define(manager, "ICE", "number", unit="min", decimal_places=6)
    define(manager, "LOT.A", "text")
    fill = define(manager, "FILL", "choice", options={"LOW": "Low", "FULL": "Full"})
    columns = ("field_FILL", "field_ICE", "field_LOT.A", "field_MIX")
    client.force_login(tech)
    header, example = csv.reader(
        io.StringIO(client.get(reverse("specimens:import-template")).content.decode())
    )
    assert tuple(header[-4:]) == columns and len(header) == len(example)
    batch = validate(
        tech,
        ("LOW", "-0.000001", "=SYN-Lot", "no"),
        ("FULL", "0", "syn-lot", "no"),
        ("FULL", "999999999999.123400", "SYN-B", "yes"),
        ("", "", "", ""),
        columns=columns,
    )
    assert batch.is_valid
    page = client.get(reverse("specimens:import-detail", args=[batch.pk]))
    assert "Low (LOW)" in page.text and "-0.000001 min" in page.text
    result = commit(tech, batch)
    second = Specimen.objects.get(pk=result.specimen_ids[1])
    services.correct_specimen(
        actor=manager,
        specimen_id=second.pk,
        expected_revision=second.revision,
        values=services.CorrectionValues(
            field_values=[supplied(fill, "LOW", second.field_values.get(definition=fill).pk)]
        ),
        reason="Checked synthetic mark",
    )
    change(manager, fill, options={"FULL": "Full"}, retired_options={"LOW": "Low"})
    client.force_login(people["viewer"])
    url = reverse("specimens:specimen-list")

    def matches(count, **filters):
        page = client.get(url, filters)
        assert page.context["page_obj"].paginator.count == count
        assert page.context["more_open"]
        data = client.get(page.context["export_url"])
        rows = list(csv.DictReader(io.StringIO(data.content.decode())))
        assert len(rows) == count
        assert [r["accession"] for r in rows] == [s.accession for s in page.context["page_obj"]]
        return rows

    rows = matches(2, type=world.plasma.pk, field_FILL="LOW", field_max_ICE="0", sort="accession")
    assert tuple(rows[0])[-4:] == columns
    assert tuple(rows[0][c] for c in columns) == ("LOW", "-0.000001", "'=SYN-Lot", "no")
    assert rows[1]["field_FILL"] == "LOW"
    assert OutputRecord.objects.get().details["filters"]["field_max_ICE"] == "0"
    assert matches(1, field_FILL="FULL")[0]["field_ICE"] == "999999999999.123400"
    matches(2, **{"field_text_LOT.A": "n-Lo"})
    matches(2, field_MIX="no")
    matches(1, field_min_ICE="0", field_max_ICE="0")
    matches(0, field_min_ICE="0.1", field_MIX="no")
    for invalid in (
        {"field_UNKNOWN": "value"},
        {"field_FILL": "BAD"},
        {"field_MIX": ["yes", ""]},
        {"field_min_ICE": "NaN"},
        {"field_min_ICE": "5", "field_max_ICE": "4"},
    ):
        page = client.get(url, invalid)
        assert page.context["filter_form"].errors
        assert not page.context["export_url"] and not list(page.context["page_obj"])
        assert client.get(reverse("specimens:export"), invalid).status_code == 302
    with pytest.raises(PermissionDenied):
        exports.export_specimens(actor=people["nobody"], filters={"field_FILL": "LOW"})
