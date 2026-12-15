"""Quality control tests and results (product.md § 8.4): define tests, record results on
specimens, correct or withdraw them by version.

Records, not judgments: there are no acceptance criteria, pass or fail flags or gates, and
nothing here changes a specimen, its custody or its storage. Values are exact decimals parsed
from the entered text, which is kept beside them; nothing is converted to a binary float or
rounded. A result keeps the unit (numeric tests) or the listed value (choice tests) it was
recorded with, so a later correction of the test in the catalogue leaves it unchanged; a
correction of the result keeps its recorded unit too. A result belongs to the specimen measured:
aliquots and derivatives never inherit it.

Roles (the existing ones, product.md milestone 8): admin and manager define tests and correct or
withdraw results; admin, manager and technician record results; every staff role reads.
Each change locks its row, checks the revision the form was opened with, and writes its version
and the attributed audit event in one transaction.
"""

import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES, require_role
from core.audit import record_event
from specimens.models import Specimen
from storage import services as storage

from .models import (
    QC_CODE_PATTERN,
    QC_MAX_CHOICES,
    QC_MAX_PLACES,
    QC_UNIT_LENGTH,
    QC_VALUE_DIGITS,
    QC_VALUE_TEXT_LENGTH,
    QualityResult,
    QualityResultVersion,
    QualityTest,
)
from .services import text

READ_ROLES = storage.READ_ROLES
OPERATE_ROLES = storage.OPERATE_ROLES
MANAGE_ROLES = storage.MANAGE_ROLES
INITIAL_REASON = "Initial definition"
CHOICE_LENGTH = 80
METHOD_LENGTH = QualityResultVersion._meta.get_field("method").max_length
LAB_LENGTH = QualityResultVersion._meta.get_field("external_lab").max_length
REFERENCE_LENGTH = QualityResultVersion._meta.get_field("external_reference").max_length
# A plain decimal number as typed: optional sign, digits, optional fraction. No exponent,
# thousands separator, NaN or infinity.
NUMBER = re.compile(r"\A[+-]?[0-9]+(?:\.[0-9]+)?\Z")
INTEGER_DIGITS = QC_VALUE_DIGITS - QC_MAX_PLACES
# The stored scale: audit states write every value in this one form.
STORED_PLACES = Decimal(1).scaleb(-QC_MAX_PLACES)
TEST_FIELDS = ("code", "name", "kind", "unit", "no_unit", "decimal_places", "choices", "is_active")
# Fields of a test that cannot change once a result uses it.
FROZEN_IN_USE = ("code", "kind")
VERSION_FIELDS = (
    "value_text",
    "unit",
    "measured_at",
    "method",
    "performed_by_id",
    "external_lab",
    "external_reference",
    "note",
)


def _error(message, code="invalid", field=None):
    error = ValidationError(message, code=code)
    return ValidationError({field: error}) if field else error


# --- the catalogue ---------------------------------------------------------------------------


def tests(*, actor):
    require_role(actor, *READ_ROLES)
    return QualityTest.objects.select_related("created_by")


def recordable_tests(*, actor):
    """Active tests a result can be recorded against."""
    require_role(actor, *OPERATE_ROLES)
    return QualityTest.objects.filter(is_active=True).order_by("code")


def test_in_use(test):
    return test is not None and test.pk is not None and test.results.exists()


def _clean_choices(raw):
    values = raw.splitlines() if isinstance(raw, str) else list(raw or [])
    cleaned, seen = [], set()
    for value in values:
        value = str(value).strip()
        if not value:
            continue
        if len(value) > CHOICE_LENGTH:
            raise _error(f"Keep each value to {CHOICE_LENGTH} characters.", field="choices")
        if value.casefold() in seen:
            raise _error(f"“{value}” is listed twice.", field="choices")
        seen.add(value.casefold())
        cleaned.append(value)
    if len(cleaned) > QC_MAX_CHOICES:
        raise _error(f"List at most {QC_MAX_CHOICES} values.", field="choices")
    return cleaned


def _test_values(values):
    code = str(values.get("code") or "").strip().upper()
    if not code:
        raise _error("Enter a code.", "required", "code")
    if len(code) > 40 or not re.match(QC_CODE_PATTERN, code):
        raise _error(
            "Use up to 40 capital letters, digits, '.', '_' or '-', starting with a letter or "
            "digit.",
            field="code",
        )
    name = str(values.get("name") or "").strip()
    if not name:
        raise _error("Enter a name.", "required", "name")
    if len(name) > 160:
        raise _error("Use at most 160 characters.", field="name")
    kind = values.get("kind")
    if kind not in QualityTest.Kind.values:
        raise _error("Choose how the result is entered.", "required", "kind")
    data = {
        "code": code,
        "name": name,
        "kind": kind,
        "unit": "",
        "no_unit": False,
        "decimal_places": None,
        "choices": [],
        "is_active": bool(values.get("is_active", True)),
    }
    if kind == QualityTest.Kind.NUMERIC:
        unit = str(values.get("unit") or "").strip()
        no_unit = bool(values.get("no_unit"))
        if no_unit and unit:
            raise _error("Clear the unit, or clear No unit.", field="unit")
        if not no_unit and not unit:
            raise _error(
                "Enter the unit, or tick No unit for a ratio or index.", "required", "unit"
            )
        if len(unit) > QC_UNIT_LENGTH:
            raise _error(f"Use at most {QC_UNIT_LENGTH} characters.", field="unit")
        places = values.get("decimal_places")
        if places is None or places == "":
            raise _error("Enter the decimal places staff enter.", "required", "decimal_places")
        try:
            places = int(places)
        except TypeError, ValueError:
            places = -1
        if not 0 <= places <= QC_MAX_PLACES:
            raise _error(f"Enter a whole number from 0 to {QC_MAX_PLACES}.", field="decimal_places")
        if values.get("choices") and _clean_choices(values.get("choices")):
            raise _error("A numeric test has no listed values. Clear them.", field="choices")
        data.update(unit=unit, no_unit=no_unit, decimal_places=places)
    else:
        if str(values.get("unit") or "").strip() or values.get("no_unit"):
            raise _error("A test with listed values has no unit. Clear it.", field="unit")
        if values.get("decimal_places") not in (None, ""):
            raise _error(
                "A test with listed values has no decimal places. Clear them.",
                field="decimal_places",
            )
        choices = _clean_choices(values.get("choices"))
        if not choices:
            raise _error("List the values staff choose from, one per line.", "required", "choices")
        data["choices"] = choices
    return data


def _test_state(test):
    return {
        "code": test.code,
        "name": test.name,
        "kind": test.kind,
        "unit": test.unit,
        "no_unit": test.no_unit,
        "decimal_places": test.decimal_places,
        "choices": list(test.choices),
        "is_active": test.is_active,
        "revision": test.revision,
    }


def _save_test_row(test):
    try:
        with transaction.atomic():
            test.save()
    except IntegrityError as exc:
        if QualityTest.objects.filter(code=test.code).exclude(pk=test.pk).exists():
            raise _error("Another test already uses this code.", field="code") from exc
        raise


@transaction.atomic
def save_test(*, actor, test_id=None, expected_revision=None, values, reason=""):
    """Create (test_id None) or change a quality control test; admin and manager only."""
    require_role(actor, *MANAGE_ROLES)
    test = QualityTest.objects.select_for_update().get(pk=test_id) if test_id else None
    data = _test_values(values or {})
    if test is None:
        reason = text(reason, required=False) or INITIAL_REASON
        test = QualityTest(created_by=actor, **data)
        _save_test_row(test)
        record_event(
            actor=actor,
            action="quality.control_test_created",
            obj=test,
            after=_test_state(test),
            reason=reason,
        )
        return test
    if expected_revision is None or int(expected_revision) != test.revision:
        raise _error(
            "This test changed since you opened it. Reload it and try again.", "stale_revision"
        )
    reason = text(reason)
    changed = {key: value for key, value in data.items() if getattr(test, key) != value}
    if not changed:
        raise _error("Nothing to save: no value changed.", "invalid_transition")
    frozen = [name for name in FROZEN_IN_USE if name in changed]
    if frozen and test_in_use(test):
        label = {"code": "code", "kind": "result type"}[frozen[0]]
        raise _error(
            f"Results use this test, so its {label} cannot change. Define a new test instead.",
            "invalid_transition",
            frozen[0],
        )
    before = _test_state(test)
    for key, value in changed.items():
        setattr(test, key, value)
    test.revision += 1
    _save_test_row(test)
    record_event(
        actor=actor,
        action="quality.control_test_changed",
        obj=test,
        before=before,
        after=_test_state(test),
        reason=reason,
    )
    return test


# --- results ---------------------------------------------------------------------------------


def places_in(entered):
    """The decimal places a value has as typed ("48.25" has 2)."""
    return len(str(entered or "").partition(".")[2])


def parse_value(raw, *, places, field="value", keep=None):
    """(Decimal, text) for a numeric result as typed: exact, never rounded or via a float.
    `keep` is a value recorded earlier: entered unchanged it is accepted with its own decimal
    places, even if the test now declares fewer."""
    entered = raw.strip() if isinstance(raw, str) else ""
    if keep is not None and entered == keep:
        places = max(places, places_in(keep))
    if not entered:
        raise _error("Enter the value.", "required", field)
    if len(entered) > QC_VALUE_TEXT_LENGTH or not NUMBER.match(entered):
        raise _error(
            "Enter a number such as 12.5 or -0.75, with a point for decimals and no "
            "thousands separator or exponent.",
            field=field,
        )
    whole, _, fraction = entered.lstrip("+-").partition(".")
    if len(fraction) > places:
        allowed = (
            "no decimal places"
            if places == 0
            else f"at most {places} decimal place{'s' if places != 1 else ''}"
        )
        raise _error(
            f"This test is entered with {allowed}. Enter the value as reported; it is never "
            "rounded.",
            field=field,
        )
    if len(whole.lstrip("0")) > INTEGER_DIGITS:
        raise _error(f"Use at most {INTEGER_DIGITS} digits before the point.", field=field)
    return Decimal(entered), entered


def performers():
    """Active staff accounts who may be named as having performed a measurement."""
    return (
        User.objects.filter(is_active=True, groups__name__in=ROLES)
        .distinct()
        .order_by("first_name", "last_name", "username")
    )


def _version_values(values, *, test, specimen, unit, keep_value=None, keep_performer=None):
    """Validated version fields from a form's values; `unit` is the unit to record. `keep_value`
    is the value a correction may keep as recorded: a listed value no longer offered, or a
    number with more decimal places than the test now declares."""
    data = {"unit": unit if test.is_numeric else "", "value": None}
    if test.is_numeric:
        data["value"], data["value_text"] = parse_value(
            values.get("value"), places=test.decimal_places, keep=keep_value
        )
    else:
        choice = str(values.get("choice") or "").strip()
        listed = list(test.choices) + ([keep_value] if keep_value else [])
        if not choice:
            raise _error("Choose the result.", "required", "choice")
        if choice not in listed:
            raise _error("Choose one of the values listed for this test.", field="choice")
        data["value_text"] = choice
    measured_at = values.get("measured_at")
    if measured_at is None:
        raise _error("Enter when it was measured.", "required", "measured_at")
    if timezone.is_naive(measured_at):
        measured_at = timezone.make_aware(measured_at)
    if measured_at > timezone.now():
        raise _error("The measurement cannot be in the future.", field="measured_at")
    if measured_at < specimen.collected_at:
        raise _error(
            "The measurement cannot be before the specimen was collected.", field="measured_at"
        )
    data["measured_at"] = measured_at
    data["method"] = text(values.get("method"), "method", required=False)
    if len(data["method"]) > METHOD_LENGTH:
        raise _error(f"Use at most {METHOD_LENGTH} characters.", field="method")
    performer = values.get("performed_by")
    lab = text(values.get("external_lab"), "external_lab", required=False)
    reference = text(values.get("external_reference"), "external_reference", required=False)
    if len(lab) > LAB_LENGTH:
        raise _error(f"Use at most {LAB_LENGTH} characters.", field="external_lab")
    if len(reference) > REFERENCE_LENGTH:
        raise _error(f"Use at most {REFERENCE_LENGTH} characters.", field="external_reference")
    if performer and lab:
        raise _error(
            "Name the staff member or the external laboratory, not both.", field="external_lab"
        )
    if reference and not lab:
        raise _error(
            "A laboratory reference needs the external laboratory.", field="external_reference"
        )
    if not performer and not lab:
        raise _error(
            "Name who performed it, or the external laboratory.", "required", "performed_by"
        )
    performer_id = getattr(performer, "pk", performer) if performer else None
    if performer_id is not None and performer_id != keep_performer:
        if not performers().filter(pk=performer_id).exists():
            raise _error("Choose an active staff member.", field="performed_by")
    data["performed_by_id"] = performer_id
    data["external_lab"] = lab
    data["external_reference"] = reference
    data["note"] = text(values.get("note"), "note", required=False)
    return data


def _version_state(version):
    return {
        "version": version.version,
        "action": version.action,
        # One form for the stored and the parsed value: 48.2 and 48.200000 are the same number.
        "value": (
            # `+ 0` drops the sign of a zero entered as -0.0, as PostgreSQL returns it.
            format(version.value.quantize(STORED_PLACES) + 0, "f")
            if version.value is not None
            else None
        ),
        "value_text": version.value_text,
        "unit": version.unit,
        "measured_at": version.measured_at.isoformat(),
        "method": version.method,
        "performed_by": version.performer if version.performed_by_id else "",
        "external_lab": version.external_lab,
        "external_reference": version.external_reference,
        "note": version.note,
    }


def _add_version(result, *, actor, action, data, reason=""):
    version = QualityResultVersion.objects.create(
        result=result,
        version=result.revision,
        action=action,
        actor=actor,
        reason=reason,
        **data,
    )
    result.current = version
    result.save(update_fields=["current", "revision"])
    return version


@transaction.atomic
def record_result(*, actor, specimen_id, test_id, values):
    """Record one result on one specimen; an operating role. Returns the result."""
    require_role(actor, *OPERATE_ROLES)
    test = QualityTest.objects.select_for_update().filter(pk=test_id).first()
    if test is None or not test.is_active:
        raise _error("Choose an active test.", "required", "test")
    specimen = Specimen.objects.select_for_update(of=("self",)).get(pk=specimen_id)
    if specimen.status in (Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED):
        raise _error(
            "Results are recorded while the specimen is in the repository. This one is "
            f"{specimen.get_status_display().lower()}.",
            "invalid_transition",
        )
    data = _version_values(values, test=test, specimen=specimen, unit=test.unit)
    result = QualityResult.objects.create(specimen=specimen, test=test, recorded_by=actor)
    version = _add_version(result, actor=actor, action="recorded", data=data)
    record_event(
        actor=actor,
        action="quality.control_result_recorded",
        obj=result,
        after={
            "specimen": specimen.accession,
            "test": test.code,
            **_version_state(version),
        },
    )
    return result


def _locked_result(result_id, expected_revision):
    result = (
        QualityResult.objects.select_for_update(of=("self",))
        .select_related("current", "specimen", "test")
        .get(pk=result_id)
    )
    if expected_revision is None or int(expected_revision) != result.revision:
        raise _error(
            "This result changed since you opened it. Reload the specimen and try again.",
            "stale_revision",
        )
    if result.is_withdrawn:
        raise _error("This result is withdrawn. Record a new result instead.", "invalid_transition")
    return result


@transaction.atomic
def correct_result(*, actor, result_id, expected_revision, values, reason):
    """Add a corrected version with a reason; admin and manager only. The test and specimen stay;
    the unit stays as recorded; a listed value no longer offered, or a number with more decimal
    places than the test now declares, may be kept as recorded."""
    require_role(actor, *MANAGE_ROLES)
    result = _locked_result(result_id, expected_revision)
    reason = text(reason)
    previous = result.current
    test = QualityTest.objects.get(pk=result.test_id)
    data = _version_values(
        values,
        test=test,
        specimen=result.specimen,
        unit=previous.unit,
        keep_value=previous.value_text,
        keep_performer=previous.performed_by_id,
    )
    if all(getattr(previous, name) == data[name] for name in VERSION_FIELDS):
        raise _error("Nothing to save: no value changed.", "invalid_transition")
    before = _version_state(previous)
    result.revision += 1
    version = _add_version(result, actor=actor, action="corrected", data=data, reason=reason)
    record_event(
        actor=actor,
        action="quality.control_result_corrected",
        obj=result,
        before=before,
        after=_version_state(version),
        reason=reason,
    )
    return result


@transaction.atomic
def withdraw_result(*, actor, result_id, expected_revision, reason):
    """Withdraw a result with a reason; admin and manager only. Its versions stay."""
    require_role(actor, *MANAGE_ROLES)
    result = _locked_result(result_id, expected_revision)
    reason = text(reason)
    previous = result.current
    data = {name: getattr(previous, name) for name in ("value", *VERSION_FIELDS)}
    before = _version_state(previous)
    result.revision += 1
    version = _add_version(result, actor=actor, action="withdrawn", data=data, reason=reason)
    record_event(
        actor=actor,
        action="quality.control_result_withdrawn",
        obj=result,
        before=before,
        after=_version_state(version),
        reason=reason,
    )
    return result


# --- reads -----------------------------------------------------------------------------------


def get_result(*, actor, result_id):
    require_role(actor, *READ_ROLES)
    return QualityResult.objects.select_related(
        "specimen", "test", "current__performed_by", "current__actor"
    ).get(pk=result_id)


def result_register(*, actor):
    """Every result, for the register and its CSV; every staff role reads."""
    require_role(actor, *READ_ROLES)
    return QualityResult.objects.select_related(
        "specimen__specimen_type", "test", "current__performed_by", "recorded_by"
    )


def _latest_first(result):
    current = result.current
    return (current.measured_at, current.recorded_at, str(result.pk))


def specimen_results(*, actor, specimen):
    """The specimen's results for its record: the latest effective result per test (by
    measurement time) and every version of every result, newest first. Withdrawn results are
    never the latest. Only the specimen's own results: a parent's are not inherited."""
    require_role(actor, *READ_ROLES)
    results = list(
        QualityResult.objects.filter(specimen=specimen)
        .select_related("test", "current__performed_by", "current__actor")
        .prefetch_related(
            Prefetch(
                "versions",
                queryset=QualityResultVersion.objects.select_related("performed_by", "actor"),
            )
        )
    )
    latest = {}
    for result in sorted(results, key=_latest_first, reverse=True):
        if not result.is_withdrawn:
            latest.setdefault(result.test_id, result)
    latest_rows = sorted(latest.values(), key=lambda r: (r.test.code, r.pk))
    latest_ids = {r.pk for r in latest_rows}
    versions = []
    for result in results:
        for version in result.versions.all():
            versions.append(
                {
                    "result": result,
                    "version": version,
                    "is_current": version.pk == result.current_id,
                    "is_latest": result.pk in latest_ids,
                    "count": result.revision,
                }
            )
    versions.sort(
        key=lambda row: (row["version"].recorded_at, row["version"].version), reverse=True
    )
    return {"latest": latest_rows, "versions": versions, "count": len(results)}


def latest_results(specimen_ids):
    """{specimen id: [latest effective result per test]} for many specimens in two queries.
    No role check: the caller authorizes the read (the specimens record_links seam does)."""
    found = {}
    rows = (
        QualityResult.objects.filter(specimen_id__in=list(specimen_ids))
        .select_related("test", "current")
        .exclude(current__action=QualityResultVersion.Action.WITHDRAWN)
    )
    for result in sorted(rows, key=_latest_first, reverse=True):
        per_test = found.setdefault(result.specimen_id, {})
        per_test.setdefault(result.test_id, result)
    return {
        specimen_id: sorted(per_test.values(), key=lambda r: r.test.code)
        for specimen_id, per_test in found.items()
    }
