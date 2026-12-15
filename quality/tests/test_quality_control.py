"""Quality control tests and results (product.md § 8.4): exact values, units and listed values
kept as recorded, corrections and withdrawal by version, no inheritance, authorization and
audit. All data is synthetic."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from quality import qc_services as services
from quality.models import QualityResult, QualityResultVersion, QualityTest
from specimens import record_links
from specimens.models import Specimen
from specimens.tests.conftest import ago, child, codes, derive, register

pytestmark = pytest.mark.django_db


def numeric(people, code="DNA-CONC", unit="ng/µL", places=2, **extra):
    values = {"code": code, "name": "DNA concentration", "kind": "numeric", "unit": unit}
    values.update(decimal_places=places, **extra)
    return services.save_test(actor=people["manager"], values=values)


def ratio(people):
    return services.save_test(
        actor=people["manager"],
        values={
            "code": "A260-A280",
            "name": "A260/A280 ratio",
            "kind": "numeric",
            "no_unit": True,
            "decimal_places": 2,
        },
    )


def choice(people):
    return services.save_test(
        actor=people["manager"],
        values={
            "code": "HEMOLYSIS",
            "name": "Hemolysis grade",
            "kind": "choice",
            "choices": "None visible\nSlight\nMarked",
        },
    )


def record(people, specimen, test, actor="technician", **values):
    data = {"measured_at": ago(60), "performed_by": people["technician"], **values}
    return services.record_result(
        actor=people[actor], specimen_id=specimen.pk, test_id=test.pk, values=data
    )


def edit(people, test, reason="Catalogue correction", **changes):
    test.refresh_from_db()
    values = {name: getattr(test, name) for name in services.TEST_FIELDS}
    values.update(changes)
    return services.save_test(
        actor=people["manager"],
        test_id=test.pk,
        expected_revision=test.revision,
        values=values,
        reason=reason,
    )


def correction(result, **changes):
    current = result.current
    values = {
        "value": current.value_text,
        "choice": current.value_text,
        "measured_at": current.measured_at,
        "method": current.method,
        "performed_by": current.performed_by,
        "external_lab": current.external_lab,
        "external_reference": current.external_reference,
        "note": current.note,
    }
    values.update(changes)
    return values


def correct(people, result, actor="manager", reason="Transcription error", **changes):
    result.refresh_from_db()
    return services.correct_result(
        actor=people[actor],
        result_id=result.pk,
        expected_revision=result.revision,
        values=correction(result, **changes),
        reason=reason,
    )


def message(exc):
    return " ".join(exc.value.messages)


# --- values ----------------------------------------------------------------------------------


def test_a_numeric_result_keeps_the_exact_decimal_its_text_and_unit(people, world):
    test = numeric(people)
    specimen = register(people["technician"], world)
    result = record(people, specimen, test, value="052.40", method="Spectrophotometer SP-01")
    version = QualityResultVersion.objects.get(result=result)
    assert version.value == Decimal("52.40") and isinstance(version.value, Decimal)
    assert version.value_text == "052.40" and version.unit == "ng/µL"
    assert version.display == "052.40 ng/µL"
    assert (version.action, version.version, version.reason) == ("recorded", 1, "")
    assert result.current_id == version.pk and result.revision == 1
    # A ratio says it has no unit.
    purity = record(people, specimen, ratio(people), value="1.86")
    assert purity.current.unit == "" and purity.current.display == "1.86"


@pytest.mark.parametrize("entered", ["1e3", "1,5", "NaN", "Infinity", "12.", ".5", "1 000", "abc"])
def test_values_are_plain_decimal_numbers(people, world, entered):
    test = numeric(people)
    specimen = register(people["technician"], world)
    with pytest.raises(ValidationError) as exc:
        record(people, specimen, test, value=entered)
    assert "value" in exc.value.error_dict
    assert not QualityResult.objects.exists()


def test_more_decimal_places_than_the_test_declares_are_refused_never_rounded(people, world):
    test = numeric(people, places=1)
    specimen = register(people["technician"], world)
    with pytest.raises(ValidationError) as exc:
        record(people, specimen, test, value="48.25")
    assert "at most 1 decimal place." in message(exc) and "never rounded" in message(exc)
    assert record(people, specimen, test, value="48.2").current.value == Decimal("48.2")
    whole = numeric(people, code="COUNT", unit="cells", places=0)
    with pytest.raises(ValidationError):
        record(people, specimen, whole, value="12.0")


def test_a_choice_result_records_one_listed_value(people, world):
    test = choice(people)
    specimen = register(people["technician"], world)
    with pytest.raises(ValidationError) as exc:
        record(people, specimen, test, choice="Severe")
    assert "choice" in exc.value.error_dict
    result = record(people, specimen, test, choice="Slight")
    assert result.current.value is None and result.current.value_text == "Slight"
    assert result.current.unit == ""


def test_who_performed_it_is_a_staff_member_or_an_external_laboratory(people, world):
    test = numeric(people)
    specimen = register(people["technician"], world)
    for values in (
        {"performed_by": None},
        {"external_lab": "Example Core (synthetic)"},  # and the staff member
        {"performed_by": None, "external_reference": "EXT-1"},
        {"performed_by": people["nobody"]},  # an account without a staff role
    ):
        with pytest.raises(ValidationError):
            record(people, specimen, test, value="1.0", **values)
    result = record(
        people,
        specimen,
        test,
        value="1.0",
        performed_by=None,
        external_lab="Example Core (synthetic)",
        external_reference="EXT-1",
    )
    assert result.current.performer == "Example Core (synthetic)"


def test_measurement_time_is_not_in_the_future_or_before_collection(people, world):
    test = numeric(people)
    specimen = register(people["technician"], world)
    with pytest.raises(ValidationError) as exc:
        record(people, specimen, test, value="1.0", measured_at=timezone.now() + timedelta(hours=1))
    assert "measured_at" in exc.value.error_dict
    with pytest.raises(ValidationError) as exc:
        record(people, specimen, test, value="1.0", measured_at=ago(400))  # collected ago(300)
    assert "measured_at" in exc.value.error_dict


def test_results_are_recorded_on_specimens_in_the_repository_with_an_active_test(people, world):
    test = numeric(people)
    specimen = register(people["technician"], world)
    # The projection only: the refusal reads the status (disposal itself is tested elsewhere).
    before = {"quantity_on_hand": Decimal("2"), "custodian": people["technician"]}
    for status, custodian in (
        (Specimen.Status.DISPOSED, people["technician"]),
        (Specimen.Status.DISTRIBUTED, None),
    ):
        Specimen.objects.filter(pk=specimen.pk).update(
            status=status, quantity_on_hand=0, custodian=custodian
        )
        with pytest.raises(ValidationError) as exc:
            record(people, specimen, test, value="1.0")
        assert "in the repository" in message(exc)
    Specimen.objects.filter(pk=specimen.pk).update(status=Specimen.Status.AVAILABLE, **before)
    edit(people, test, is_active=False, reason="Method retired")
    with pytest.raises(ValidationError):
        record(people, specimen, test, value="1.0")
    assert not QualityResult.objects.exists()


# --- catalogue -------------------------------------------------------------------------------


def test_a_test_states_its_unit_or_no_unit_and_its_shape(people):
    m = people["manager"]
    base = {"code": "X1", "name": "Example", "kind": "numeric", "decimal_places": 1}
    for values in (
        base,  # neither a unit nor No unit
        {**base, "unit": "mg", "no_unit": True},
        {**base, "unit": "mg", "decimal_places": 7},
        {**base, "unit": "mg", "decimal_places": None},
        {**base, "unit": "mg", "choices": ["A"]},
        {"code": "X2", "name": "Example", "kind": "choice", "choices": ""},
        {"code": "X3", "name": "Example", "kind": "choice", "choices": "A\na"},
        {"code": "X4", "name": "Example", "kind": "choice", "choices": "A", "unit": "mg"},
        {"code": "bad code", "name": "Example", "kind": "numeric", "unit": "mg"},
    ):
        with pytest.raises(ValidationError):
            services.save_test(actor=m, values=values)
    assert not QualityTest.objects.exists()
    test = services.save_test(actor=m, values={**base, "code": "x1", "unit": " mg "})
    assert (test.code, test.unit, test.no_unit, test.decimal_places) == ("X1", "mg", False, 1)


def test_test_changes_are_audited_by_revision_and_refuse_stale_or_empty_edits(people):
    test = numeric(people)
    created = AuditEvent.objects.get(action="quality.qc_test_created", object_id=str(test.pk))
    assert created.actor == people["manager"] and created.after["unit"] == "ng/µL"
    edit(people, test, name="DNA concentration (fluorometric)")
    changed = AuditEvent.objects.get(action="quality.qc_test_changed", object_id=str(test.pk))
    assert changed.before["name"] == "DNA concentration"
    assert changed.reason == "Catalogue correction"
    with pytest.raises(ValidationError) as exc:
        services.save_test(
            actor=people["manager"],
            test_id=test.pk,
            expected_revision=1,
            values={**{n: getattr(test, n) for n in services.TEST_FIELDS}, "name": "Other"},
            reason="Late edit",
        )
    assert exc.value.code == "stale_revision"
    with pytest.raises(ValidationError) as exc:
        edit(people, test)
    assert exc.value.code == "invalid_transition"
    with pytest.raises(ValidationError):
        edit(people, test, name="Again", reason="  ")
    with pytest.raises(DatabaseError), transaction.atomic():
        QualityTest.objects.filter(pk=test.pk).delete()


def test_a_test_in_use_keeps_its_code_and_result_type(people, world):
    test = numeric(people)
    edit(people, test, code="DNA-C")  # not used yet
    record(people, register(people["technician"], world), test, value="1.0")
    for changes in (
        {"code": "DNA-X"},
        {"kind": "choice", "unit": "", "decimal_places": None, "choices": ["A"]},
    ):
        with pytest.raises(ValidationError) as exc:
            edit(people, test, **changes)
        assert codes(exc.value) == {"invalid_transition"}


# --- kept as recorded ------------------------------------------------------------------------


def test_a_result_keeps_its_unit_and_listed_value_after_a_catalogue_correction(people, world):
    specimen = register(people["technician"], world)
    test = numeric(people, unit="ng/uL")
    hemolysis = choice(people)
    concentration = record(people, specimen, test, value="48.20")
    grade = record(people, specimen, hemolysis, choice="Slight")
    edit(people, test, unit="ng/µL", decimal_places=1)
    edit(people, hemolysis, choices=["None visible", "Mild", "Marked"])
    concentration.refresh_from_db()
    grade.refresh_from_db()
    assert concentration.current.display == "48.20 ng/uL"
    assert grade.current.value_text == "Slight"
    # A correction keeps the recorded unit; a value no longer listed may be kept.
    correct(people, concentration, value="48.3")
    correct(people, grade, note="Re-read under better light")
    concentration.refresh_from_db()
    grade.refresh_from_db()
    assert concentration.current.display == "48.3 ng/uL"
    assert grade.current.value_text == "Slight"
    with pytest.raises(ValidationError):
        correct(people, grade, choice="Moderate")  # never listed


# --- corrections and withdrawal --------------------------------------------------------------


def test_a_correction_adds_a_version_with_a_reason_and_keeps_the_earlier_one(people, world):
    specimen = register(people["technician"], world)
    result = record(people, specimen, numeric(people), value="482.0")
    correct(people, result, value="48.2", reason="Decimal point misplaced")
    result.refresh_from_db()
    versions = list(result.versions.order_by("version"))
    assert [(v.version, v.action, v.value_text) for v in versions] == [
        (1, "recorded", "482.0"),
        (2, "corrected", "48.2"),
    ]
    assert versions[1].reason == "Decimal point misplaced"
    assert versions[1].actor == people["manager"]
    assert result.revision == 2 and result.current_id == versions[1].pk
    event = AuditEvent.objects.get(action="quality.qc_result_corrected")
    assert event.before["value_text"] == "482.0" and event.after["value_text"] == "48.2"
    # The earlier version cannot be rewritten or removed.
    with pytest.raises(DatabaseError), transaction.atomic():
        QualityResultVersion.objects.filter(pk=versions[0].pk).update(value_text="1.0")
    with pytest.raises(DatabaseError), transaction.atomic():
        QualityResultVersion.objects.filter(pk=versions[0].pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        QualityResult.objects.filter(pk=result.pk).delete()


def test_corrections_need_a_change_a_reason_and_the_current_revision(people, world):
    result = record(people, register(people["technician"], world), numeric(people), value="1.0")
    with pytest.raises(ValidationError) as exc:
        correct(people, result)
    assert exc.value.code == "invalid_transition"
    with pytest.raises(ValidationError):
        correct(people, result, value="1.1", reason=" ")
    correct(people, result, value="1.1")
    with pytest.raises(ValidationError) as exc:
        services.correct_result(
            actor=people["manager"],
            result_id=result.pk,
            expected_revision=1,
            values=correction(result, value="1.2"),
            reason="Opened before the last correction",
        )
    assert exc.value.code == "stale_revision"


def test_only_admins_and_managers_correct_or_withdraw(people, world):
    result = record(people, register(people["technician"], world), numeric(people), value="1.0")
    for name in ("technician", "viewer", "nobody"):
        with pytest.raises(PermissionDenied):
            correct(people, result, actor=name, value="1.1")
        with pytest.raises(PermissionDenied):
            services.withdraw_result(
                actor=people[name], result_id=result.pk, expected_revision=1, reason="No"
            )
    correct(people, result, actor="admin", value="1.1")
    assert QualityResultVersion.objects.filter(result=result).count() == 2


def test_withdrawal_keeps_the_versions_and_ends_corrections(people, world):
    specimen = register(people["technician"], world)
    test = numeric(people)
    result = record(people, specimen, test, value="9.0")
    services.withdraw_result(
        actor=people["manager"],
        result_id=result.pk,
        expected_revision=1,
        reason="Recorded on the wrong tube",
    )
    result.refresh_from_db()
    assert result.is_withdrawn and result.revision == 2
    withdrawn = result.current
    assert (withdrawn.action, withdrawn.value_text, withdrawn.reason) == (
        "withdrawn",
        "9.0",
        "Recorded on the wrong tube",
    )
    assert AuditEvent.objects.filter(action="quality.qc_result_withdrawn").count() == 1
    with pytest.raises(ValidationError) as exc:
        correct(people, result, value="9.1")
    assert exc.value.code == "invalid_transition"
    with pytest.raises(ValidationError):
        services.withdraw_result(
            actor=people["manager"], result_id=result.pk, expected_revision=2, reason="Again"
        )
    data = services.specimen_results(actor=people["viewer"], specimen=specimen)
    assert data["latest"] == [] and data["count"] == 1 and len(data["versions"]) == 2


# --- the specimen record ---------------------------------------------------------------------


def test_the_latest_result_per_test_is_by_measurement_and_never_withdrawn(people, world):
    specimen = register(people["technician"], world)
    test = numeric(people)
    early = record(people, specimen, test, value="1.0", measured_at=ago(120))
    late = record(people, specimen, test, value="2.0", measured_at=ago(30))
    backfilled = record(people, specimen, test, value="0.5", measured_at=ago(200))
    data = services.specimen_results(actor=people["viewer"], specimen=specimen)
    assert [r.pk for r in data["latest"]] == [late.pk]
    assert {row["result"].pk for row in data["versions"]} == {early.pk, late.pk, backfilled.pk}
    services.withdraw_result(
        actor=people["manager"], result_id=late.pk, expected_revision=1, reason="Wrong tube"
    )
    data = services.specimen_results(actor=people["viewer"], specimen=specimen)
    assert [r.pk for r in data["latest"]] == [early.pk]


def test_aliquots_and_derivatives_do_not_inherit_a_result(people, world):
    t = people["technician"]
    parent = register(t, world)
    record(people, parent, numeric(people), value="5.0", measured_at=ago(240))
    kids = derive(
        t, parent, [child(world, "0.5"), child(world, "0.5")], "1.0", occurred_at=ago(220)
    )
    kid = Specimen.objects.get(pk=kids[0].pk)
    assert services.specimen_results(actor=people["viewer"], specimen=kid)["latest"] == []
    found = record_links.latest_qc_results(people["viewer"], [parent.pk, kid.pk])
    assert set(found) == {parent.pk}
    assert found[parent.pk][0]["display"] == "5.0 ng/µL"


def test_the_batched_reader_is_for_readers_only_and_has_a_constant_query_count(people, world):
    t = people["technician"]
    test, purity = numeric(people), ratio(people)
    specimens = [register(t, world) for _ in range(2)]
    for specimen in specimens:
        record(people, specimen, test, value="1.0")
    assert record_links.latest_qc_results(people["nobody"], [s.pk for s in specimens]) == {}
    with CaptureQueriesContext(connection) as few:
        record_links.latest_qc_results(people["viewer"], [s.pk for s in specimens])
    specimens += [register(t, world) for _ in range(3)]
    for specimen in specimens:
        record(people, specimen, purity, value="1.80")
    with CaptureQueriesContext(connection) as many:
        found = record_links.latest_qc_results(people["viewer"], [s.pk for s in specimens])
    assert len(many) == len(few)
    assert [row["test_code"] for row in found[specimens[0].pk]] == ["A260-A280", "DNA-CONC"]


# --- pages and authorization -----------------------------------------------------------------


def login(client, people, name):
    client.force_login(people[name])
    return client


def test_viewers_read_results_on_the_record_without_actions(client, people, world):
    specimen = register(people["technician"], world)
    result = record(people, specimen, numeric(people), value="48.2")
    page = login(client, people, "viewer").get(
        reverse("specimens:specimen-detail", args=[specimen.pk])
    )
    body = page.content.decode()
    assert page.status_code == 200 and "Quality control results" in body
    assert "48.2 ng/µL" in body
    assert reverse("quality:result-create", args=[specimen.pk]) not in body
    assert reverse("quality:result-correct", args=[result.pk]) not in body
    # The manager sees the actions.
    body = (
        login(client, people, "manager")
        .get(reverse("specimens:specimen-detail", args=[specimen.pk]))
        .content.decode()
    )
    assert reverse("quality:result-correct", args=[result.pk]) in body
    assert reverse("quality:result-withdraw", args=[result.pk]) in body


def test_viewers_cannot_record_results_on_the_server(client, people, world):
    specimen = register(people["technician"], world)
    test = numeric(people)
    url = reverse("quality:result-create", args=[specimen.pk])
    login(client, people, "viewer")
    assert client.get(url).status_code == 403
    response = client.post(
        url, {"test": test.pk, "value": "1.0", "measured_at": "2026-12-01T10:00"}
    )
    assert response.status_code == 403
    assert not QualityResult.objects.exists()
    client.logout()
    assert client.get(url).status_code == 302  # sign-in first


def test_a_technician_records_a_result_through_the_form(client, people, world):
    specimen = register(people["technician"], world)
    test = numeric(people, places=1)
    login(client, people, "technician")
    url = reverse("quality:result-create", args=[specimen.pk])
    page = client.get(url, {"test": test.pk}).content.decode()
    assert 'name="choice"' not in page
    assert '<span class="input-group-text" id="id_value_unit">ng/µL</span>' in page
    measured = timezone.localtime(ago(30)).strftime("%Y-%m-%dT%H:%M:%S")
    data = {
        "test": test.pk,
        "value": "52.4",
        "measured_at": measured,
        "method": "Spectrophotometer SP-01",
        "performed_by": people["technician"].pk,
    }
    rejected = client.post(url, {**data, "value": "52.45"})
    assert rejected.status_code == 200 and "at most 1 decimal place" in rejected.content.decode()
    response = client.post(url, data)
    assert response.status_code == 302
    assert response["Location"] == reverse("specimens:specimen-detail", args=[specimen.pk])
    result = QualityResult.objects.get()
    assert result.recorded_by == people["technician"]
    assert (result.current.value, result.current.value_text) == (Decimal("52.4"), "52.4")
    event = AuditEvent.objects.get(action="quality.qc_result_recorded")
    assert event.object_id == str(result.pk) and event.after["specimen"] == specimen.accession


def test_technicians_cannot_define_tests_or_correct_results(client, people, world):
    test = numeric(people)
    result = record(people, register(people["technician"], world), test, value="1.0")
    login(client, people, "technician")
    for url in (
        reverse("quality:qc-test-create"),
        reverse("quality:qc-test-edit", args=[test.pk]),
        reverse("quality:qc-test-history", args=[test.pk]),
        reverse("quality:result-correct", args=[result.pk]),
        reverse("quality:result-withdraw", args=[result.pk]),
    ):
        assert client.get(url).status_code == 403
        assert client.post(url, {"reason": "No", "revision": 1}).status_code == 403
    assert client.get(reverse("quality:qc-test-list")).status_code == 200
    assert QualityResultVersion.objects.count() == 1 and QualityTest.objects.count() == 1


def test_the_catalogue_lists_tests_for_every_role_and_edits_for_managers(client, people):
    test = numeric(people)
    body = login(client, people, "viewer").get(reverse("quality:qc-test-list")).content.decode()
    assert "DNA-CONC" in body and reverse("quality:qc-test-edit", args=[test.pk]) not in body
    assert login(client, people, "nobody").get(reverse("quality:qc-test-list")).status_code == 403
    login(client, people, "manager")
    response = client.post(
        reverse("quality:qc-test-create"),
        {"code": "hemolysis", "name": "Hemolysis grade", "kind": "choice", "choices": "A\nB"},
    )
    assert response.status_code == 302
    assert QualityTest.objects.get(code="HEMOLYSIS").choices == ["A", "B"]
    url = reverse("quality:qc-test-edit", args=[test.pk])
    response = client.post(
        url,
        {
            "code": "DNA-CONC",
            "name": "DNA concentration",
            "kind": "numeric",
            "unit": "ng/µL",
            "decimal_places": "1",
            "is_active": "on",
            "reason": "Entered with one place",
            "revision": "1",
        },
    )
    assert response.status_code == 302
    test.refresh_from_db()
    assert test.decimal_places == 1 and test.revision == 2
    history = client.get(reverse("quality:qc-test-history", args=[test.pk])).content.decode()
    assert "Entered with one place" in history


def test_a_manager_corrects_and_withdraws_through_the_forms(client, people, world):
    specimen = register(people["technician"], world)
    result = record(people, specimen, numeric(people, places=1), value="482.0")
    login(client, people, "manager")
    url = reverse("quality:result-correct", args=[result.pk])
    form = client.get(url).content.decode()
    assert 'value="482.0"' in form and 'name="test"' not in form
    current = result.current
    data = {
        "value": "48.2",
        "measured_at": timezone.localtime(current.measured_at).strftime("%Y-%m-%dT%H:%M:%S"),
        "performed_by": people["technician"].pk,
        "reason": "Decimal point misplaced",
        "revision": "1",
    }
    assert client.post(url, data).status_code == 302
    stale = client.post(url, {**data, "value": "48.3"})
    assert stale.status_code == 200 and "changed since you opened it" in stale.content.decode()
    body = client.get(reverse("specimens:specimen-detail", args=[specimen.pk])).content.decode()
    assert "48.2 ng/µL" in body and "482.0 ng/µL" in body  # the earlier version in history
    assert "Decimal point misplaced" in body
    withdraw = reverse("quality:result-withdraw", args=[result.pk])
    assert client.post(withdraw, {"reason": "Wrong tube", "revision": "2"}).status_code == 302
    result.refresh_from_db()
    assert result.is_withdrawn
    blocked = client.get(url).content.decode()
    assert "This result is withdrawn" in blocked
