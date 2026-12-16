"""The quality control results register and its CSV (product.md § 8.4 "Where it shows"):
filters by test, specimen type, measurement date and a numeric range that applies only within a
selected numeric test and recorded unit; CSV columns and audit; every staff role reads and
exports, nobody else. All data is synthetic."""

import csv
import io
import re
from datetime import UTC, datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from quality import qc_exports
from quality import qc_services as services
from quality.qc_exports import HEADINGS
from quality.qc_lists import ResultFilterForm
from specimens.tests.conftest import ago, register

from .test_quality_control import choice, edit, numeric, record

pytestmark = pytest.mark.django_db
LIST = "quality:result-list"
EXPORT = "quality:result-export"


@pytest.fixture(autouse=True)
def without_page_help(monkeypatch):
    monkeypatch.setattr("core.context_processors.documentation_for_request", lambda request: {})


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def results(people, world):
    """DNA-CONC (ng/µL, 1 place) on three plasma tubes, one of them re-entered in µg/mL after a
    catalogue correction of the unit; a ratio without unit; a hemolysis grade on serum."""
    conc = numeric(people, places=1)
    ratio = numeric(people, code="A260-A280", unit="", no_unit=True, places=2)
    grade = choice(people)
    low, mid, high, other = (register(people["technician"], world) for _ in range(4))
    serum = register(people["technician"], world, specimen_type_id=world.serum.pk)
    made = {
        "low": record(people, low, conc, value="10.0"),
        "mid": record(people, mid, conc, value="48.2"),
        "high": record(people, high, conc, value="50.0"),
        "ratio": record(people, mid, ratio, value="48.20"),
        "grade": record(people, serum, grade, choice="Slight"),
    }
    edit(people, conc, unit="µg/mL")
    made["other_unit"] = record(people, other, conc, value="48.3")
    return made


def login(client, people, name):
    client.force_login(people[name])
    return client


def listed(client, **params):
    response = client.get(reverse(LIST), params)
    assert response.status_code == 200
    return response


def shown(response):
    return {r.pk for r in response.context["page_obj"]}


def test_the_range_applies_only_within_a_selected_numeric_test_and_unit(
    client, people, world, results
):
    login(client, people, "viewer")
    conc = results["low"].test
    in_ng = {"test": conc.pk, "unit": "u:ng/µL"}
    response = listed(client, **in_ng, value_min="10.0", value_max="48.2")
    # Both ends included, exact decimals; the same number in another unit or another test
    # (48.20 without unit, 48.3 µg/mL) is not in the range.
    assert shown(response) == {results["low"].pk, results["mid"].pk}
    assert shown(listed(client, **in_ng, value_min="48.21")) == {results["high"].pk}
    in_ug = {"test": conc.pk, "unit": "u:µg/mL"}
    assert shown(listed(client, **in_ug, value_min="48")) == {results["other_unit"].pk}
    ratio = results["ratio"].test
    assert shown(listed(client, test=ratio.pk, unit="none", value_max="48.2")) == {
        results["ratio"].pk
    }

    refused = {
        "no test": {"value_min": "10"},
        "no unit": {"test": conc.pk, "value_max": "50"},
        "a choice test": {"test": results["grade"].test.pk, "unit": "none", "value_min": "1"},
        "reversed": {**in_ng, "value_min": "50", "value_max": "10"},
        "not a number": {**in_ng, "value_min": "1e3"},
        "too many places": {**in_ng, "value_min": "1.1234567"},
    }
    for case, params in refused.items():
        response = listed(client, **params)
        assert response.context["filter_form"].errors, case
        assert not shown(response), case
        assert response.context["export_url"] is None, case


def test_the_unit_choices_are_the_recorded_units_and_no_unit(people, world, results):
    choices = dict(ResultFilterForm().fields["unit"].choices)
    assert choices == {
        "": "Any unit",
        "u:ng/µL": "ng/µL",
        "u:µg/mL": "µg/mL",
        "none": "No unit",
    }


def test_filters_by_test_specimen_type_status_measurement_date_and_search(
    client, people, world, results
):
    login(client, people, "technician")
    everything = {r.pk for r in results.values()}
    assert shown(listed(client)) == everything
    assert shown(listed(client, specimen_type=world.serum.pk)) == {results["grade"].pk}
    assert shown(listed(client, test=results["ratio"].test.pk)) == {results["ratio"].pk}

    withdrawn = results["high"]
    services.withdraw_result(
        actor=people["manager"], result_id=withdrawn.pk, expected_revision=1, reason="Wrong tube"
    )
    assert shown(listed(client, status="withdrawn")) == {withdrawn.pk}
    assert shown(listed(client, status="in_effect")) == everything - {withdrawn.pk}

    # Measured on local dates, both ends included.
    days = 24 * 60
    stored_earlier = register(
        people["technician"],
        world,
        collected_at=ago(4 * days),
        processing_started_at=ago(4 * days - 10),
        processing_completed_at=ago(4 * days - 20),
    )
    early = services.record_result(
        actor=people["technician"],
        specimen_id=stored_earlier.pk,
        test_id=results["low"].test.pk,
        values={"value": "12.0", "measured_at": ago(2 * days), "performed_by": people["admin"]},
    )
    day = timezone.localdate(ago(2 * days)).isoformat()
    assert shown(listed(client, measured_from=day, measured_to=day)) == {early.pk}
    next_day = (timezone.localdate() - timedelta(days=1)).isoformat()
    assert early.pk not in shown(listed(client, measured_from=next_day))
    assert early.pk in shown(listed(client, measured_to=day))
    response = listed(client, measured_from=next_day, measured_to=day)
    assert "measured_to" in response.context["filter_form"].errors

    accession = results["grade"].specimen.accession
    assert shown(listed(client, q=accession)) == {results["grade"].pk}
    assert shown(listed(client, q="a260")) == {results["ratio"].pk}


def test_the_csv_has_the_register_columns_for_the_filtered_results_and_is_audited(
    client, people, world, results
):
    login(client, people, "viewer")
    conc = results["low"].test
    params = {"test": conc.pk, "unit": "u:ng/µL", "value_min": "48", "sort": "specimen"}
    page = listed(client, **params)
    export_url = page.context["export_url"]
    assert export_url and export_url.startswith(reverse(EXPORT))
    response = client.get(export_url)
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert "quality-control-results.csv" in response["Content-Disposition"]
    table = list(csv.reader(io.StringIO(response.content.decode("utf-8"))))
    assert (
        tuple(table[0])
        == HEADINGS
        == (
            "Specimen",
            "Specimen type",
            "Test code",
            "Test",
            "Result",
            "Unit",
            "Measured",
            "Method or instrument",
            "Performed by",
            "External laboratory",
            "Laboratory reference",
            "Note",
            "Status",
            "Version",
            "Recorded",
            "Recorded by",
        )
    )
    rows = [dict(zip(table[0], row, strict=True)) for row in table[1:]]
    mid, high = results["mid"], results["high"]
    assert [row["Specimen"] for row in rows] == sorted(
        [mid.specimen.accession, high.specimen.accession]
    )
    row = next(row for row in rows if row["Specimen"] == mid.specimen.accession)
    assert row["Specimen type"] == world.plasma.name
    assert (row["Test code"], row["Result"], row["Unit"]) == ("DNA-CONC", "48.2", "ng/µL")
    assert row["Status"] == "Recorded" and row["Version"] == "1"
    assert row["Performed by"] and not row["External laboratory"]
    assert datetime.fromisoformat(row["Measured"]) == mid.current.measured_at
    # Written in repository time, with its offset.
    assert row["Measured"] == timezone.localtime(mid.current.measured_at).isoformat()
    assert row["Recorded"] == timezone.localtime(mid.recorded_at).isoformat()
    event = AuditEvent.objects.get(action="quality.control_results_exported")
    assert event.actor == people["viewer"] and event.after["rows"] == 2
    assert event.after["filters"]["unit"] == "u:ng/µL" and event.after["sort"] == "specimen"


def test_the_csv_writes_choices_and_values_without_unit_as_recorded(client, people, results):
    login(client, people, "manager")
    response = client.get(reverse(EXPORT), {"sort": "test"})
    table = list(csv.DictReader(io.StringIO(response.content.decode("utf-8"))))
    by_code = {row["Test code"]: row for row in table}
    assert (by_code["A260-A280"]["Result"], by_code["A260-A280"]["Unit"]) == ("48.20", "No unit")
    assert (by_code["HEMOLYSIS"]["Result"], by_code["HEMOLYSIS"]["Unit"]) == ("Slight", "")


def test_the_csv_refuses_unknown_or_invalid_filters(client, people, results):
    login(client, people, "viewer")
    assert client.get(reverse(EXPORT), {"colour": "blue"}).status_code == 400
    response = client.get(reverse(EXPORT), {"value_min": "10"})
    assert response.status_code == 302 and response.url.startswith(reverse(LIST))
    assert not AuditEvent.objects.filter(action="quality.control_results_exported").exists()


def test_every_staff_role_reads_and_exports_and_nobody_else(client, people, results):
    for role in ("viewer", "technician", "manager", "admin"):
        login(client, people, role)
        body = listed(client).content.decode()
        assert "Quality control results" in body
        assert results["mid"].specimen.accession in body
        assert client.get(reverse(EXPORT)).status_code == 200
    # The register has no actions: results change only from the specimen record.
    assert reverse("quality:result-correct", args=[results["mid"].pk]) not in body
    login(client, people, "nobody")
    assert client.get(reverse(LIST)).status_code == 403
    assert client.get(reverse(EXPORT)).status_code == 403
    client.logout()
    assert client.get(reverse(LIST)).status_code == 302
    assert client.get(reverse(EXPORT)).status_code == 302
    with pytest.raises(Exception, match="role|permission|Permission"):
        services.result_register(actor=people["nobody"])


def test_viewers_are_refused_every_result_change_on_the_server(client, people, world, results):
    result = results["mid"]
    login(client, people, "viewer")
    for name, args in (
        ("quality:result-create", [result.specimen.pk]),
        ("quality:result-correct", [result.pk]),
        ("quality:result-withdraw", [result.pk]),
    ):
        address = reverse(name, args=args)
        assert client.get(address).status_code == 403
        assert client.post(address, {"reason": "Viewer attempt", "revision": 1}).status_code == 403
    result.refresh_from_db()
    assert result.revision == 1


def export(client, **params):
    response = client.get(reverse(EXPORT), params)
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8"))))


def test_the_csv_writes_signed_numbers_as_numbers_and_guards_text(client, people, world):
    """A numeric result's text passed the number pattern when entered, so a sign is written as
    entered; a listed value and every free-text cell keep the spreadsheet formula guard."""
    signed = numeric(people, code="DELTA-CT", unit="", no_unit=True, places=2)
    marks = services.save_test(
        actor=people["manager"],
        values={
            "code": "MARKS",
            "name": "Label marks",
            "kind": "choice",
            "choices": "=SUM(A1)\n+2 grade\n-1 grade\n@grade",
        },
    )
    tubes = [register(people["technician"], world) for _ in range(6)]
    delta = record(people, tubes[0], signed, value="-0.75", note="=HYPERLINK(1)")
    record(people, tubes[1], signed, value="+1.5")
    for tube, value in zip(tubes[2:], ("=SUM(A1)", "+2 grade", "-1 grade", "@grade"), strict=True):
        record(people, tube, marks, choice=value)
    login(client, people, "viewer")
    by_test = {}
    for row in export(client, sort="specimen"):
        by_test.setdefault(row["Test code"], []).append(row)
    assert [row["Result"] for row in by_test["DELTA-CT"]] == ["-0.75", "+1.5"]
    assert by_test["DELTA-CT"][0]["Note"] == "'=HYPERLINK(1)"
    assert [row["Result"] for row in by_test["MARKS"]] == [
        "'=SUM(A1)",
        "'+2 grade",
        "'-1 grade",
        "'@grade",
    ]

    # An inconsistent stored text must stay guarded even with a numeric value.
    # Exercise the CSV writer in memory, without changing the recorded version.
    delta.current.value_text = "+1+2"
    assert qc_exports._row(delta)[qc_exports.RESULT] == "'+1+2"


def test_sorting_by_result_puts_listed_values_last_in_both_directions(client, people, results):
    login(client, people, "viewer")
    grade = results["grade"].pk
    upward = [r.pk for r in listed(client, sort="value").context["page_obj"]]
    downward = [r.pk for r in listed(client, sort="-value").context["page_obj"]]
    assert upward[0] == results["low"].pk and upward[-1] == grade
    assert downward[0] == results["high"].pk and downward[-1] == grade
    assert export(client, sort="-value")[-1]["Test code"] == "HEMOLYSIS"


def test_the_csv_follows_the_register_sort_order(client, people, results):
    login(client, people, "viewer")
    conc = results["low"].test
    rows = export(client, test=conc.pk, unit="u:ng/µL", sort="-specimen")
    accessions = [results[name].specimen.accession for name in ("low", "mid", "high")]
    assert [row["Specimen"] for row in rows] == sorted(accessions, reverse=True)


def test_the_value_range_shows_the_selected_unit_beside_its_fields(client, people, results):
    login(client, people, "viewer")
    conc = results["low"].test
    html = listed(client, test=conc.pk, unit="u:ng/µL").content.decode()
    for name in ("value_min", "value_max"):
        assert re.search(rf'class="input-group-text" id="[^"]*{name}_unit">ng/µL</span>', html)
    assert 'unit="ng/µL"' not in html


def test_measured_dates_are_repository_dates(client, people, world, results):
    """A measurement at 23:30 repository time is on that date, though it is the next day in UTC."""
    day = timezone.localdate() - timedelta(days=2)
    late = timezone.make_aware(datetime.combine(day, time(23, 30)))
    assert late.astimezone(UTC).date() != day
    tube = register(
        people["technician"],
        world,
        collected_at=late - timedelta(days=1),
        processing_started_at=late - timedelta(hours=20),
        processing_completed_at=late - timedelta(hours=19),
    )
    result = record(people, tube, results["low"].test, value="12.0", measured_at=late)
    login(client, people, "viewer")
    on_day = {"measured_from": day.isoformat(), "measured_to": day.isoformat()}
    assert result.pk in shown(listed(client, **on_day))
    next_day = (day + timedelta(days=1)).isoformat()
    assert result.pk not in shown(listed(client, measured_from=next_day, measured_to=next_day))


def test_search_finds_the_external_laboratory_and_its_reference(client, people, world, results):
    tube = register(people["technician"], world)
    sent = record(
        people,
        tube,
        results["low"].test,
        value="20.0",
        performed_by=None,
        external_lab="Example Assay Laboratory (synthetic)",
        external_reference="EXT-SYN-0007",
    )
    login(client, people, "viewer")
    assert shown(listed(client, q="assay lab")) == {sent.pk}
    assert shown(listed(client, q="syn-0007")) == {sent.pk}


def test_the_unit_choices_come_from_numeric_results_only(people, world):
    """A listed value has no unit: it does not add No unit to the choices."""
    conc = numeric(people, places=1)
    grade = choice(people)
    record(people, register(people["technician"], world), conc, value="10.0")
    record(people, register(people["technician"], world), grade, choice="Slight")
    assert dict(ResultFilterForm().fields["unit"].choices) == {"": "Any unit", "u:ng/µL": "ng/µL"}
