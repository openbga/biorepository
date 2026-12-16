"""Participant codes are catalogue records. Validations and commits retain the source rows."""

import csv
import io
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from distribution import participant_imports as imports
from distribution import participant_views as views
from distribution.models import (
    ImportedParticipant,
    OutputRecord,
    ParticipantImport,
    ParticipantImportCommit,
)
from specimens import services
from specimens.models import Participant
from specimens.tests.conftest import catalogue
from specimens.tests.test_concurrency import HoldFirst, race

from .helpers import fast_password_hashing  # noqa: F401

pytestmark = pytest.mark.django_db

HEADER = "participant_code\r\n"


def validate(actor, *codes, name="synthetic.csv"):
    return imports.validate_file(
        actor=actor,
        content=(HEADER + "\r\n".join(codes) + "\r\n").encode(),
        filename=name,
    )


def commit(actor, batch, sha=None):
    return imports.commit_file(
        actor=actor,
        batch_id=batch.pk,
        expected_sha256=sha or batch.sha256,
        reason="New synthetic cohort",
    )


def test_all_errors_numbered_and_existing_codes_present(people):
    manager = people["manager"]
    existing = catalogue(manager, "participant", code="SYN-01")
    batch = validate(
        manager, " syn-01 ", "syn-02", "bad code", "SYN-02", "wrong,width", '""', "X" * 41
    )
    assert batch.row_count == 7
    assert batch.rows[0] == {"line": 2, "code": "SYN-01", "present_id": str(existing.pk)}
    assert [(e["line"], e["column"]) for e in batch.errors] == [
        (i, "participant_code") for i in (4, 5, 6, 7, 8)
    ]
    assert "row 3" in batch.errors[1]["message"]
    assert "bad code" not in str(batch.rows) and "width" not in str(batch.rows)
    with pytest.raises(ValidationError, match="Correct"):
        commit(manager, batch)
    assert Participant.objects.count() == 1 and not ParticipantImportCommit.objects.exists()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"participant_code\n",
        b"participant_code,extra\nSYN-001,1\n",
        b"participant_code\nSYN-01\x00",
        b"participant_code\n\xff",
        b'participant_code\n"broken',
        b"x" * (2 * 1024 * 1024 + 1),
        b"participant_code\n" + b"A\n" * 1001,
    ],
)
def test_invalid_or_oversized_files_are_refused(people, data):
    with pytest.raises(ValidationError):
        imports.validate_file(actor=people["manager"], content=data, filename="synthetic.csv")
    assert not ParticipantImport.objects.exists()


def test_boundary_and_every_invalid_row_is_reported(people):
    batch = validate(people["manager"], *["invalid code"] * 1000)
    assert len(batch.errors) == 1000
    assert batch.errors[-1]["line"] == 1001


def test_commit_rechecks_presence_keeps_the_source_and_audits_every_new_code(people):
    manager, admin = people["manager"], people["admin"]
    existing = catalogue(manager, "participant", code="SYN-01")
    batch = validate(manager, "syn-01", "syn-02", "SYN-03", "SYN-04")
    assert batch.expires_at == batch.recorded_at + timedelta(hours=24)
    assert Participant.objects.count() == 1
    late = catalogue(admin, "participant", code="SYN-02")
    done = commit(admin, batch)
    assert list(done.participants.values_list("row", "participant__code", "present")) == [
        (2, existing.code, True),
        (3, late.code, True),
        (4, "SYN-03", False),
        (5, "SYN-04", False),
    ]
    events = AuditEvent.objects.filter(
        action="specimens.participant_created", reason=done.reason, actor=admin
    )
    assert set(events.values_list("object_id", flat=True)) == {
        str(link.participant_id) for link in done.participants.filter(present=False)
    }
    assert (
        AuditEvent.objects.get(action="distribution.participant_import_committed").after["created"]
        == 2
    )
    with pytest.raises(ValidationError, match="already committed"):
        commit(manager, batch)


def test_late_conflict_rolls_back_earlier_rows_and_audits(people):
    manager = people["manager"]
    previous = catalogue(manager, "participant", code="SYN-OLD")
    batch = validate(manager, "SYN-NEW", "SYN-OLD")
    services.save_specimen_catalogue(
        actor=manager,
        kind="participant",
        object_id=previous.pk,
        expected_revision=previous.revision,
        values={"code": "SYN-RENAMED"},
        reason="Synthetic correction",
    )
    count = AuditEvent.objects.count()
    with pytest.raises(ValidationError, match="Row 3"):
        commit(manager, batch)
    assert list(Participant.objects.values_list("code", flat=True)) == ["SYN-RENAMED"]
    assert not ParticipantImportCommit.objects.exists() and AuditEvent.objects.count() == count


def test_stale_or_wrong_validation(people, monkeypatch):
    actor = people["manager"]
    batch = validate(actor, "SYN-01")
    with pytest.raises(ValidationError, match="which file"):
        commit(actor, batch, "0" * 64)
    monkeypatch.setattr(timezone, "now", lambda: batch.expires_at)
    with pytest.raises(ValidationError, match="expired"):
        commit(actor, batch)
    assert not Participant.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_commits_cannot_both_create_a_batch(people, monkeypatch):
    batch = validate(people["manager"], "SYN-01", "SYN-02")
    ok, duplicate = race(
        HoldFirst(monkeypatch),
        lambda: commit(people["manager"], batch),
        lambda: commit(people["admin"], batch),
    )
    assert isinstance(ok, ParticipantImportCommit)
    assert isinstance(duplicate, ValidationError) and "already committed" in str(duplicate)
    assert Participant.objects.count() == 2 and ImportedParticipant.objects.count() == 2


def route(action, *args):
    return reverse(f"distribution:participant-file-{action}", args=args)


@pytest.mark.parametrize("role", ["technician", "viewer", "nobody"])
def test_file_access_requires_management_server_side(people, client, role):
    user = people[role]
    batch = validate(people["manager"], "SYN-01")
    client.force_login(user)
    for url in (
        route("list"),
        route("upload"),
        route("template"),
        route("detail", batch.pk),
        route("export"),
    ):
        assert client.get(url).status_code == 403
    for url in (route("upload"), route("detail", batch.pk)):
        assert client.post(url, {}).status_code == 403
    with pytest.raises(PermissionDenied):
        validate(user, "SYN-02")
    with pytest.raises(PermissionDenied):
        commit(user, batch)
    with pytest.raises(PermissionDenied):
        views.export_files(actor=user, params={})
    assert not Participant.objects.exists()


def test_review_commit_and_export_filtered_file_register(people, client):
    actor = people["manager"]
    client.force_login(actor)
    assert client.get(route("template")).content.decode() == HEADER
    assert "participant_code" in client.get(route("upload")).text

    def upload(data, name):
        return client.post(route("upload"), {"file": SimpleUploadedFile(name, data)})

    assert upload(b"wrong\n", "synthetic.csv").status_code == 422
    assert upload(b"\xef\xbb\xbfparticipant_code\nSYN-01\n", "=SYN-A.csv").status_code == 302
    batch = ParticipantImport.objects.get()
    detail = route("detail", batch.pk)
    assert "SYN-01" in client.get(detail).text
    data = {"expected_sha256": batch.sha256, "reason": "New synthetic cohort"}
    assert client.post(detail, {"expected_sha256": batch.sha256}).status_code == 422
    assert client.post(detail, data).status_code == 302
    page = client.get(detail)
    obj = Participant.objects.get()
    assert reverse("specimens:catalogue-history", args=["participant", obj.pk]) in page.text
    assert "Created" in page.text and "New synthetic cohort" in page.text
    assert client.post(detail, data).status_code == 422
    other = validate(actor, "SYN-02", name="SYN-B.csv")
    params = {"kind": "participants", "q": "syn-a", "sort": "file"}
    page = client.get(route("list"), params)
    assert detail in page.text and route("detail", other.pk) not in page.text
    content = client.get(page.context["export_url"]).content
    (row,) = csv.DictReader(io.StringIO(content.decode()))
    assert row["File name"] == "'=SYN-A.csv" and row["Status"] == "Committed"
    assert row["Kind"] == "Participants" and row["Rows"] == "1"
    assert OutputRecord.objects.get().count == 1
    assert AuditEvent.objects.filter(action="distribution.exported", actor=actor).count() == 1
    for invalid in (
        {"kind": "invalid"},
        {"sort": "retired"},
        {"unavailable": "1"},
        {"q": ["syn-a", ""]},
        {"kind": ["invalid", ""]},
        {"sort": ["retired", "file"]},
    ):
        register = client.get(route("list"), invalid)
        assert register.context["filter_form"].errors
        assert not register.context["export_url"] and not register.context["page_obj"]
        assert client.get(route("export"), invalid).status_code == 302
    assert OutputRecord.objects.count() == 1


def test_diagnostics_use_the_first_line_of_each_csv_record(people):
    batch = validate(people["manager"], "SYN-01", '"invalid\ncode"', "SYN-01")
    assert [error["line"] for error in batch.errors] == [3, 5]


def test_older_app_does_not_preview_export_or_commit_unknown_file_kind(people, client):
    manager = people["manager"]
    client.force_login(manager)
    batch = ParticipantImport.objects.create(
        kind="future",
        actor=manager,
        filename="later.csv",
        sha256="0" * 64,
        expires_at=timezone.now() + timedelta(days=1),
        row_count=1,
        rows=[{"line": 2}],
        errors=[],
    )
    assert "later.csv" not in client.get(route("list")).text
    assert "later.csv" not in client.get(route("export")).text
    assert client.get(route("detail", batch.pk)).status_code == 404
    with pytest.raises(ValidationError, match="not supported"):
        commit(manager, batch)
    assert not ParticipantImportCommit.objects.exists()
