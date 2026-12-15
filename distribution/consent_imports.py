"""CSV representation of first consent decisions. The single-entry service owns the writes."""

from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Prefetch

from accounts.roles import require_role
from specimens.models import Participant

from . import services
from .models import (
    Consent,
    ConsentAnswer,
    ConsentForm,
    ConsentRecord,
    ConsentScopeCategory,
    Study,
)

COLUMNS = (
    "participant_code",
    "study_code",
    "form_code",
    "form_version",
    "decision",
    "consented_on",
    "expires_on",
    "signer",
    "documentation",
    "source_reference",
    "restrictions",
)
SCOPE = "scope_"


def template(actor):
    require_role(actor, *services.MANAGE_ROLES)
    codes = (
        ConsentScopeCategory.objects.filter(forms__is_active=True)
        .order_by("code")
        .values_list("code", flat=True)
        .distinct()
    )
    return ",".join((*COLUMNS, *(SCOPE + code for code in codes))) + "\r\n"


def check_header(header):
    if len(header) != len(set(header)):
        raise ValidationError({"file": "Use each consent column only once."})
    if missing := [name for name in COLUMNS if name not in header]:
        raise ValidationError({"file": f"Missing consent columns: {', '.join(missing)}."})
    if any(
        name not in COLUMNS
        and not (name.startswith(SCOPE) and 0 < len(name) - len(SCOPE) <= 40 and name.isprintable())
        for name in header
    ):
        raise ValidationError({"file": "Use only the consent headers and scope_CODE columns."})


def _date(text):
    if not text:
        return None
    try:
        day = date.fromisoformat(text)
        if day.isoformat() == text:
            return day
    except ValueError:
        pass
    raise ValueError("Enter a date as YYYY-MM-DD.")


def _answers(form, decision, supplied, fail):
    """Tie each diagnostic to its CSV column. Blank columns can belong to a different form."""
    categories = {c.code: c for c in form.categories.all()}
    given = {}
    for code, value in supplied.items():
        if not value:
            continue
        column = SCOPE + code
        if code not in categories:
            fail(column, "This form version does not ask this category. Leave it blank.")
        elif decision == ConsentRecord.Decision.REFUSED:
            fail(column, "Leave all category answers blank for a refusal.")
        elif value not in ConsentAnswer.Answer.values:
            fail(column, "Use permitted or refused.")
        else:
            given[str(categories[code].pk)] = value
    if decision == ConsentRecord.Decision.CONSENTED:
        for code in categories:
            if not supplied.get(code):
                fail(SCOPE + code, "Answer this category with permitted or refused.")
    return given


def _catalogues(rows, *, committing=False):
    participants = Participant.objects.in_bulk({r["code"] for r in rows}, field_name="code")
    studies = Study.objects.in_bulk({r["study_code"] for r in rows}, field_name="code")
    versions = ConsentForm.objects.filter(study__in=studies.values())
    categories = ConsentScopeCategory.objects.all()
    if committing:
        # Both catalogues can change outside the storage gate. Lock the forms
        # first, then their categories, before comparing or recording any answers.
        categories = categories.order_by("pk").select_for_update(of=("self",))
        versions = (
            versions.filter(pk__in={row["form_id"] for row in rows})
            .order_by("pk")
            .select_for_update(of=("self",))
        )
    forms = {
        (form.study_id, form.code, form.version): form
        for form in versions.prefetch_related(Prefetch("categories", queryset=categories))
    }
    return participants, studies, forms


def _existing(participants, studies):
    return set(
        Consent.objects.filter(
            study__in=studies.values(),
            participant__in=participants.values(),
        ).values_list("participant_id", "study_id")
    )


def validate_rows(actor, header, records):
    require_role(actor, *services.MANAGE_ROLES)
    rows, errors = [], []
    scope_codes = {name[len(SCOPE) :] for name in header if name.startswith(SCOPE)}
    known = set(
        ConsentScopeCategory.objects.filter(code__in=scope_codes).values_list("code", flat=True)
    )
    for line, cells in records:
        if len(cells) != len(header):
            errors.append(
                {
                    "line": line,
                    "column": "row",
                    "message": f"Expected {len(header)} cells, got {len(cells)}.",
                }
            )
            rows.append({"line": line, "code": "", "study_code": ""})
            continue
        data = {key: value.strip() for key, value in zip(header, cells, strict=True)}
        rows.append(
            {
                "line": line,
                "code": data["participant_code"].upper(),
                "study_code": data["study_code"].upper(),
                "form_code": data["form_code"].upper(),
                "form_version": data["form_version"],
                **{key: data[key] for key in services.RECORD_FIELDS if key != "form"},
                "scope": {
                    key[len(SCOPE) :]: value
                    for key, value in data.items()
                    if key.startswith(SCOPE) and value
                },
            }
        )

    participants, studies, forms = _catalogues(rows)
    existing = _existing(participants, studies)
    form_codes = {(study, code) for study, code, version in forms}
    seen = {}
    unknown = sorted(scope_codes - known)
    for code in unknown:
        errors.append(
            {
                "line": rows[0]["line"],
                "column": SCOPE + code,
                "message": "Unknown scope category. Check the column heading.",
            }
        )
    for row in rows:
        if "scope" not in row:
            continue
        line = row["line"]
        start_errors = len(errors)

        def fail(column, message, line=line):
            errors.append({"line": line, "column": column, "message": message})

        participant = participants.get(row["code"])
        study = studies.get(row["study_code"])
        if not participant:
            fail("participant_code", "Use an existing participant code.")
        if not study:
            fail("study_code", "Use an existing study code.")
        if study and participant:
            pair = (participant.pk, study.pk)
            if pair in existing:
                fail(
                    "participant_code",
                    "This participant already has a consent record in the study.",
                )
            if pair in seen:
                fail(
                    "participant_code",
                    f"Repeated participant and study. First on row {seen[pair]}.",
                )
            else:
                seen[pair] = line
        form = None
        if study:
            form = forms.get((study.pk, row["form_code"], row["form_version"]))
            if (study.pk, row["form_code"]) not in form_codes:
                fail("form_code", "Use a consent form belonging to this study.")
            elif form is None or not form.is_active:
                fail("form_version", "Use an active version of this study’s consent form.")
        for code in row["scope"].keys() - known:
            if row is not rows[0]:
                fail(SCOPE + code, "Unknown scope category. Check the column heading.")
        if form and form.is_active:
            row["answers"] = _answers(
                form,
                row["decision"],
                {k: v for k, v in row["scope"].items() if k in known},
                fail,
            )
            values = row.copy()
            for name in ("consented_on", "expires_on"):
                try:
                    values[name] = _date(row[name])
                except ValueError as exc:
                    fail(name, str(exc))
            if all(not isinstance(values[key], str) for key in ("consented_on", "expires_on")):
                try:
                    services._decision_values(form, values)
                except ValidationError as exc:
                    for name, issues in exc.message_dict.items():
                        fail(name, " ".join(issues))
        if len(errors) == start_errors and not unknown:
            row.update(
                participant_id=str(participant.pk),
                study_id=str(study.pk),
                form_id=str(form.pk),
                form_revision=form.revision,
                category_revisions={str(c.pk): c.revision for c in form.categories.all()},
            )
        else:
            # Keep only known catalogue codes alongside the row diagnostics.
            row.clear()
            row["line"] = line
            if participant:
                row["code"] = participant.code
            if study:
                row["study_code"] = study.code
    return rows, errors


def records_to_create(actor, rows):
    """Called under the storage gate. Never rebind an old code to a different record."""
    require_role(actor, *services.MANAGE_ROLES)
    participants, studies, forms = _catalogues(rows, committing=True)
    existing = _existing(participants, studies)
    for row in rows:
        participant = participants.get(row["code"])
        study = studies.get(row["study_code"])
        form = study and forms.get((study.pk, row["form_code"], row["form_version"]))
        if participant is None or str(participant.pk) != row["participant_id"]:
            changed = "participant_code"
        elif study is None or str(study.pk) != row["study_id"]:
            changed = "study_code"
        elif (
            not form
            or not form.is_active
            or str(form.pk) != row["form_id"]
            or (form.revision != row["form_revision"])
        ):
            changed = "form_version"
        elif {str(c.pk): c.revision for c in form.categories.all()} != row.get(
            "category_revisions"
        ):
            changed = "scope categories"
        elif {
            c.code: row["answers"].get(str(c.pk))
            for c in form.categories.all()
            if str(c.pk) in row["answers"]
        } != row["scope"]:
            changed = "scope"
        elif (participant.pk, study.pk) in existing:
            raise ValidationError(
                f"Row {row['line']} · participant_code already has a consent for this study.",
                code="stale_revision",
            )
        else:
            try:
                data = services._decision_values(
                    form,
                    {
                        **row,
                        "consented_on": _date(row["consented_on"]),
                        "expires_on": _date(row["expires_on"]),
                    },
                )
                choices = services._answers(form, data["decision"], row["answers"])
            except ValidationError as exc:
                field = next(iter(getattr(exc, "error_dict", {})), "participant_code")
                raise ValidationError(
                    f"Row {row['line']} · {field} · {exc.messages[0]}", code="invalid_import"
                ) from exc
            yield participant, study, data, choices
            continue
        raise ValidationError(
            f"Row {row['line']} · {changed} changed. Validate the file again.",
            code="stale_revision",
        )
