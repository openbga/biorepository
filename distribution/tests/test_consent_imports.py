"""Initial decisions from a synthetic cohort file, including single-entry races."""

import csv
import io
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from distribution import consent_imports, queries, services
from distribution import participant_imports as files
from distribution.models import (
    Consent,
    ConsentRecord,
    ImportedConsent,
    ParticipantImport,
    ParticipantImportCommit,
)
from specimens.tests.test_concurrency import race

from .helpers import (
    approved_request,
    category,
    collection,
    consent_for,
    fast_password_hashing,  # noqa: F401
    gate,
    make_form,
    make_specimen,
    make_study,
    participant,
)
from .test_concurrency import HoldFirst

pytestmark = pytest.mark.django_db
COLUMNS = (
    *consent_imports.COLUMNS,
    "scope_COMMERCIAL",
    "scope_GENERAL",
    "scope_GENETIC",
    "scope_RECONTACT",
)
REASON = "Transcribed first decisions from the synthetic register"


def decision(code="SYN-A", **changes):
    return {
        "participant_code": code,
        "study_code": "DEMO-STUDY",
        "form_code": "DEMO-BROAD",
        "form_version": "1",
        "decision": "consented",
        "consented_on": "2026-01-01",
        "expires_on": "",
        "signer": "participant",
        "documentation": "signed",
        "source_reference": "Synthetic binder A",
        "restrictions": "Synthetic, read before distribution",
        "scope_COMMERCIAL": "refused",
        "scope_GENERAL": "permitted",
        "scope_GENETIC": "permitted",
        "scope_RECONTACT": "refused",
        **changes,
    }


def refusal(code):
    return decision(
        code, decision="refused", **{key: "" for key in COLUMNS if key.startswith("scope_")}
    )


def csv_file(*rows, columns=COLUMNS):
    target = io.StringIO()
    writer = csv.DictWriter(target, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    return target.getvalue().encode()


def preview(actor, *rows, columns=COLUMNS):
    return files.validate_file(
        actor=actor,
        content=csv_file(*rows, columns=columns),
        filename="synthetic-consent.csv",
        kind="consent",
    )


def commit(actor, batch):
    return files.commit_file(
        actor=actor, batch_id=batch.pk, expected_sha256=batch.sha256, reason=REASON
    )


def test_consent_diagnostics_name_each_invalid_row_and_column(people, dist):
    actor = people["manager"]
    cases = [
        ("participant_code", {"participant_code": "SYN-MISSING"}),
        ("study_code", {"study_code": "NOT-A-STUDY"}),
        ("form_code", {"form_code": "OTHER"}),
        ("form_version", {"form_version": "404"}),
        ("decision", {"decision": "maybe"}),
        ("consented_on", {"consented_on": (timezone.localdate() + timedelta(days=1)).isoformat()}),
        ("consented_on", {"consented_on": "2026-02-30"}),
        ("expires_on", {"expires_on": "2025-01-01"}),
        ("signer", {"signer": "other"}),
        ("documentation", {"documentation": "unknown"}),
        ("source_reference", {"source_reference": "X" * 81}),
        ("restrictions", {"restrictions": "X" * 2001}),
        ("scope_GENERAL", {"scope_GENERAL": ""}),
        ("scope_GENETIC", {"scope_GENETIC": "yes"}),
        ("scope_GENERAL", {"decision": "refused"}),
        ("participant_code", {"participant_code": dist.consent.participant.code}),
    ]
    rows = [
        decision(participant(people, f"SYN-{i}").code, **changes)
        for i, (_, changes) in enumerate(cases)
    ]
    batch = preview(actor, *rows)
    assert batch.rows[0] == {"line": 2, "study_code": dist.study.code}
    assert "study_code" not in batch.rows[1]
    assert all("restrictions" not in row and "source_reference" not in row for row in batch.rows)
    found = {(e["line"], e["column"]) for e in batch.errors}
    assert {(line, field) for line, (field, _) in enumerate(cases, start=2)} <= found
    with pytest.raises(ValidationError, match="Correct the errors"):
        commit(actor, batch)
    assert not ParticipantImportCommit.objects.exists()
    assert ConsentRecord.objects.count() == 1


def test_bad_headers_and_unknown_categories_do_not_create_decisions(people, dist):
    actor = people["manager"]
    participant(people, "SYN-A")
    for columns in (COLUMNS[:-5], (*COLUMNS, "name"), (*COLUMNS, "scope_GENERAL")):
        with pytest.raises(ValidationError):
            preview(actor, {}, columns=columns)
    batch = preview(actor, decision(scope_MISSING="permitted"), columns=(*COLUMNS, "scope_MISSING"))
    assert [(e["line"], e["column"]) for e in batch.errors] == [(2, "scope_MISSING")]
    batch = preview(actor, decision(), decision("syn-a"))
    assert "First on row 2" in batch.errors[0]["message"]
    with pytest.raises(ValidationError):
        files.validate_file(actor=actor, kind="unknown", filename="synthetic.csv", content=b"")
    assert not ImportedConsent.objects.exists()


def test_review_and_commit_retain_file_row_reason_and_scope(people, dist, client):
    manager = people["manager"]
    client.force_login(manager)
    participant(people, "SYN-A")
    participant(people, "SYN-B")
    template = client.get(reverse("distribution:participant-file-template"), {"kind": "consent"})
    assert template.content.decode().strip().split(",") == list(COLUMNS)
    content = csv_file(decision(restrictions="Synthetic\nrestriction"), refusal("SYN-B"))
    url = reverse("distribution:participant-file-upload")
    response = client.post(
        url, {"kind": "consent", "file": SimpleUploadedFile("synthetic.csv", content)}
    )
    assert response.status_code == 302
    batch = ParticipantImport.objects.get()
    assert batch.kind == "consent" and not batch.errors
    assert "permitted" in client.get(response.url).text
    assert not Consent.objects.filter(participant__code__startswith="SYN-").exists()
    actor = people["manager2"]
    client.force_login(actor)
    assert (
        client.post(response.url, {"expected_sha256": batch.sha256, "reason": REASON}).status_code
        == 302
    )
    links = list(
        ImportedConsent.objects.order_by("row").select_related("record__consent__participant")
    )
    assert [(link.row, link.record.consent.participant.code) for link in links] == [
        (2, "SYN-A"),
        (4, "SYN-B"),
    ]
    accepted, denied = (link.record for link in links)
    assert accepted.answers.count() == 4 and not denied.answers.exists()
    assert (
        accepted.restrictions == "Synthetic\nrestriction"
        and accepted.source_reference == "Synthetic binder A"
    )
    assert denied.decision == "refused"
    detail = client.get(response.url)
    for record in (accepted, denied):
        assert record.recorded_by == actor and record.reason == REASON
        assert record.import_source.commit.batch.filename == "synthetic.csv"
        record_url = reverse("distribution:consent-detail", args=[record.consent_id])
        assert record_url in detail.text
        history = client.get(record_url)
        line = record.import_source.row
        assert f"{response.url}?row={line}#file-row-{line}" in history.text
        assert f'id="file-row-{line}"' in detail.text and f"row {line}" in history.text
    assert (
        AuditEvent.objects.filter(
            action="distribution.consent_recorded", actor=actor, reason=REASON
        ).count()
        == 2
    )
    with pytest.raises(ValidationError, match="already committed"):
        commit(actor, batch)
    files.validate_file(actor=actor, content=b"participant_code\nSYN-X\n", filename="codes.csv")
    register = client.get(
        reverse("distribution:participant-file-list"), {"q": "synthetic", "kind": "consent"}
    )
    (row,) = csv.DictReader(
        io.StringIO(client.get(register.context["export_url"]).content.decode())
    )
    assert (
        row["File name"] == "synthetic.csv"
        and row["Kind"] == "Consent records"
        and row["Rows"] == "2"
    )
    client.force_login(people["viewer"])
    assert "synthetic.csv" not in client.get(record_url).text


def test_inactive_or_changed_form_invalidates_the_preview(people, dist):
    m = people["manager"]
    participant(people, "SYN-A")
    batch = preview(m, decision())
    services.save_distribution_catalogue(
        actor=m,
        kind="consent_form",
        object_id=dist.form.pk,
        expected_revision=dist.form.revision,
        values={"is_active": False},
        reason="New synthetic version",
    )
    with pytest.raises(ValidationError, match="Row 2 · form_version"):
        commit(m, batch)
    assert not ParticipantImportCommit.objects.exists()
    assert preview(m, decision()).errors[0]["column"] == "form_version"


def test_refusal_is_absent_from_candidates_only_for_governed_material(people, dist, world):
    actor = people["manager"]
    accepted, denied = (participant(people, code) for code in ("SYN-A", "SYN-B"))
    good = make_specimen(people, world, "A1", participant=accepted)
    bad = make_specimen(people, world, "A2", participant=denied)
    separate = make_specimen(
        people, world, "A3", participant=denied, collection=collection(people, "SYN-OTHER")
    )
    request = approved_request(people, dist, world)
    batch = preview(actor, decision(), refusal("SYN-B"))
    commit(actor, batch)
    ids = set(queries.candidate_queryset(request, request.items.get()).values_list("pk", flat=True))
    assert good.pk in ids and separate.pk in ids and bad.pk not in ids
    assert not gate(people, request, good)
    assert "consent_refused" in gate(people, request, bad)


@pytest.mark.parametrize("role", ["technician", "viewer"])
def test_non_managers_cannot_validate_read_or_commit_consent_files(people, dist, client, role):
    participant(people, "SYN-A")
    batch = preview(people["manager"], decision())
    actor = people[role]
    client.force_login(actor)
    for call in (
        lambda: preview(actor, decision()),
        lambda: commit(actor, batch),
        lambda: consent_imports.template(actor),
    ):
        with pytest.raises(PermissionDenied):
            call()
    assert (
        client.get(
            reverse("distribution:participant-file-template"), {"kind": "consent"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            reverse("distribution:participant-file-upload"),
            {
                "kind": "consent",
                "file": SimpleUploadedFile("synthetic.csv", csv_file(decision())),
            },
        ).status_code
        == 403
    )
    assert (
        client.get(reverse("distribution:participant-file-detail", args=[batch.pk])).status_code
        == 403
    )
    assert not ImportedConsent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("file_first", [True, False])
def test_concurrent_single_entry_and_file_never_overwrite_each_other(
    people, dist, monkeypatch, file_first
):
    manager = people["manager"]
    participant(people, "SYN-A")
    other = participant(people, "SYN-B")
    batch = preview(manager, decision(), decision("SYN-B"))
    assert not batch.errors

    def single():
        return consent_for(
            people, dist.study, dist.form, other, decision="refused", actor=people["manager2"]
        )

    def bulk():
        return commit(manager, batch)

    first, second = race(
        HoldFirst(monkeypatch), *((bulk, single) if file_first else (single, bulk))
    )
    assert isinstance(second, ValidationError)
    if file_first:
        assert isinstance(first, ParticipantImportCommit) and ImportedConsent.objects.count() == 2
        assert Consent.objects.get(participant=other).status == "consented"
    else:
        assert isinstance(first, ConsentRecord) and "Row 3" in str(second)
        assert not ParticipantImportCommit.objects.exists() and not ImportedConsent.objects.exists()
        assert not Consent.objects.filter(participant__code="SYN-A").exists()
        assert not AuditEvent.objects.filter(
            action="distribution.consent_recorded", reason=REASON
        ).exists()
    assert ConsentRecord.objects.filter(consent__participant=other).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("winner", ["file", "single", "catalogue"])
def test_first_answer_and_category_edit_cannot_cross(people, monkeypatch, winner):
    actor = people["manager"]
    scope = category(people, "SYN-UNUSED")
    study = make_study(people, "SYN-STUDY")
    form = make_form(people, study, [scope])
    person = participant(people, "SYN-A")
    row = {k: v for k, v in decision().items() if not k.startswith("scope_")}
    row.update(study_code=study.code, form_code=form.code)
    row["scope_SYN-UNUSED"] = "permitted"
    batch = preview(actor, row, columns=[*consent_imports.COLUMNS, "scope_SYN-UNUSED"])
    assert not batch.errors

    def change():
        return services.save_distribution_catalogue(
            actor=people["manager2"],
            kind="category",
            object_id=scope.pk,
            expected_revision=scope.revision,
            values={"code": "SYN-OTHER"} if winner != "catalogue" else {"gates_use": False},
            reason="Synthetic catalogue change",
        )

    def bulk():
        return commit(actor, batch)

    def single():
        return consent_for(people, study, form, person, answers={scope.code: "permitted"})

    if winner != "catalogue":
        # Pause after validating the categories, before the first answer could
        # lock them by its foreign key.
        hold = SimpleNamespace(reached=Event(), release=Event())
        save = services._record_first_consents

        def pause(*args, **kwargs):
            hold.reached.set()
            assert hold.release.wait(15)
            return save(*args, **kwargs)

        monkeypatch.setattr(services, "_record_first_consents", pause)
        first, second = race(hold, single if winner == "single" else bulk, change)
        assert isinstance(second, ValidationError)
        record = first if winner == "single" else ImportedConsent.objects.get().record
        assert isinstance(record, ConsentRecord)
        answer = record.answers.get()
        assert {answer.category.code: answer.answer} == batch.rows[0]["scope"]
        event = AuditEvent.objects.get(action="distribution.consent_recorded")
        assert event.after["record"] == services._record_snapshot(record)
    else:
        first, second = race(HoldFirst(monkeypatch), change, bulk)
        assert first.gates_use is False
        assert isinstance(second, ValidationError) and "scope categories" in str(second)
        assert not ImportedConsent.objects.exists() and not ParticipantImportCommit.objects.exists()


def test_decision_file_rolls_back_records_answers_and_audits_together(people, dist, monkeypatch):
    actor = people["manager"]
    participant(people, "SYN-A")
    participant(people, "SYN-B")
    batch = preview(actor, decision(), decision("SYN-B"))
    real = services.record_event
    calls = 0

    def fail_second(**values):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Synthetic audit failure")
        return real(**values)

    monkeypatch.setattr(services, "record_event", fail_second)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        commit(actor, batch)
    assert not Consent.objects.filter(participant__code__startswith="SYN-").exists()
    assert not ConsentRecord.objects.filter(reason=REASON).exists()
    assert not ParticipantImportCommit.objects.exists()
    assert not AuditEvent.objects.filter(
        action="distribution.consent_recorded", reason=REASON
    ).exists()


def test_consent_file_batches_the_writes_and_preserves_each_snapshot(
    people, dist, django_assert_max_num_queries
):
    from specimens.models import Participant

    actor = people["manager"]
    codes = [f"SYN-FILE-{i:03d}" for i in range(100)]
    Participant.objects.bulk_create([Participant(code=code, created_by=actor) for code in codes])
    batch = preview(actor, *(decision(code) for code in codes))
    # One audit insert per decision, plus bounded catalogue, batch and file queries.
    with django_assert_max_num_queries(len(codes) + 25):
        committed = commit(actor, batch)
    assert committed.consent_records.count() == len(codes)
    assert Consent.objects.filter(current_record__reason=REASON).count() == len(codes)
    record = committed.consent_records.get(row=101).record
    event = AuditEvent.objects.get(
        action="distribution.consent_recorded", object_id=str(record.consent_id)
    )
    assert event.after["record"] == services._record_snapshot(record)
