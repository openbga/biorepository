"""Reports are versioned on one agreement. Only a new report updates its schedule."""

import csv
import io
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from distribution import dashboard, governance_views, services
from distribution.models import AgreementEvent, RecipientReport, RecipientReportFile

from .helpers import csv_file, fast_password_hashing, refused  # noqa: F401
from .test_services_agreements import draft, edit

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate


def record(actor, agreement, **changes):
    agreement.refresh_from_db()
    return services.record_recipient_report(
        **{
            "actor": actor,
            "agreement_id": agreement.pk,
            "expected_revision": agreement.revision,
            "received_on": TODAY(),
            "kind": "use",
            "period": "First reporting period",
            "reference": "SYN-FILE-1",
            "note": "Synthetic use report",
            **changes,
        }
    )


def url(name, *args):
    return reverse("distribution:recipient-report-" + name, args=args)


def test_schedule_advances_or_clears_with_history_and_dashboard(people, dist, world):
    actor = people["manager"]
    due = TODAY() + timedelta(days=10)
    agreement = edit(people, dist.agreement, {"reporting_due_on": due})
    count = dashboard._agreements(actor)["count"]
    assert count >= 1
    later = TODAY() + timedelta(days=90)
    original_revision = agreement.revision
    report = record(actor, agreement, reporting_due_on=later)
    assert dashboard._agreements(actor)["count"] == count - 1
    agreement.refresh_from_db()
    assert agreement.revision == original_revision + 1 and agreement.reporting_due_on == later
    event = agreement.events.get(kind=AgreementEvent.Kind.REPORT)
    assert event.changes["reporting_due_on"] == [due.isoformat(), later.isoformat()]
    audit = AuditEvent.objects.get(action="distribution.recipient_report_recorded", actor=actor)
    assert audit.before["reporting_due_on"] == due.isoformat()
    assert audit.after["reporting_due_on"] == later.isoformat()
    assert audit.after["report"] == str(report.pk)
    refused(lambda: record(actor, agreement, expected_revision=original_revision), "stale_revision")
    record(people["admin"], agreement, kind="publication", reporting_due_on=None)
    agreement.refresh_from_db()
    assert agreement.reporting_due_on is None
    assert agreement.events.filter(kind="report", actor=people["admin"]).get().changes[
        "reporting_due_on"
    ] == [later.isoformat(), None]


def test_corrections_append_and_preserve_schedule_and_evidence(people, dist, world):
    actor = people["manager"]
    agreement = dist.agreement
    first = record(actor, agreement, attachments=[csv_file()])
    later = TODAY() + timedelta(days=90)
    record(actor, agreement, kind="publication", reporting_due_on=later)
    with pytest.raises(ValidationError):
        record(actor, agreement, corrects_id=first.pk, reason=" ")
    refused(
        lambda: record(
            actor, agreement, corrects_id=first.pk, reason="Change", reporting_due_on=TODAY()
        ),
        "invalid",
    )
    second = record(
        actor, agreement, corrects_id=first.pk, reason="Correct reference", reference="SYN-FILE-2"
    )
    refused(
        lambda: record(actor, agreement, corrects_id=first.pk, reason="Stale version"),
        "stale_revision",
    )
    third = record(
        actor,
        agreement,
        corrects_id=second.pk,
        reason="Replace evidence",
        reference="SYN-FILE-2",
        keep_files=False,
        attachments=[csv_file("a,b\n3,4\n", name="revised.csv")],
    )
    assert third.version == 3 and third.corrects == second and second.corrects == first
    assert first.series_id == second.series_id == third.series_id
    agreement.refresh_from_db()
    assert agreement.reporting_due_on == later
    assert first.files.get().attachment_id == second.files.get().attachment_id
    assert third.files.get().attachment.name == "revised.csv"
    audit = AuditEvent.objects.get(
        action="distribution.recipient_report_corrected", reason="Replace evidence"
    )
    assert (
        audit.before["attachments"][0]["attachment_sha256"] == first.files.get().attachment.sha256
    )
    assert audit.after["attachments"][0]["attachment"] == str(third.files.get().attachment_id)


def test_invalid_or_draft_rolls_back_completely(people, dist, world):
    actor = people["manager"]
    agreement = draft(people, dist)
    refused(lambda: record(actor, agreement), "invalid_transition")
    agreement = dist.agreement
    agreement.refresh_from_db()
    revision = agreement.revision
    for changes in (
        {"received_on": TODAY() + timedelta(days=1)},
        {"reference": " "},
        {"kind": "missing"},
        {"attachments": [csv_file(), csv_file(name="invalid.invalid")]},
    ):
        with pytest.raises(ValidationError):
            record(actor, agreement, **changes)
    agreement.refresh_from_db()
    assert agreement.revision == revision
    assert not RecipientReport.objects.exists() and not RecipientReportFile.objects.exists()
    assert not agreement.events.filter(kind="report").exists()


@pytest.mark.parametrize("role", ["technician", "viewer"])
def test_staff_read_and_download_only(people, dist, world, role, client):
    actor = people[role]
    report = record(people["manager"], dist.agreement, attachments=[csv_file()])
    client.force_login(actor)
    for target in (
        url("detail", report.series_id),
        url("list"),
        reverse("distribution:agreement-detail", args=[dist.agreement.pk]),
    ):
        assert client.get(target).status_code == 200
    download = reverse("distribution:attachment", args=["recipient-report", report.files.get().pk])
    response = client.get(download)
    assert response.status_code == 200 and "attachment" in response["Content-Disposition"]
    for target in (url("create", dist.agreement.pk), url("correct", report.pk)):
        assert client.get(target).status_code == 403
        assert client.post(target, {}).status_code == 403
    with pytest.raises(PermissionDenied):
        record(actor, dist.agreement)
    with pytest.raises(PermissionDenied):
        record(actor, dist.agreement, corrects_id=report.pk, reason="Not allowed")


def test_forms_and_current_versions_only_in_filtered_register_and_export(
    people, dist, world, client
):
    actor = people["manager"]
    client.force_login(actor)
    agreement = dist.agreement
    record(actor, agreement, received_on=TODAY() - timedelta(days=1))
    agreement.refresh_from_db()
    data = {
        "expected_revision": agreement.revision,
        "received_on": TODAY().isoformat(),
        "kind": "publication",
        "period": "First half",
        "reference": "SYN-DOI-v1",
        "note": "Sample publication",
    }
    create = url("create", agreement.pk)
    assert client.get(create).status_code == 200
    assert client.post(create, {**data, "reference": ""}).status_code == 422
    assert (
        client.post(
            create, {**data, "attachments": [SimpleUploadedFile("synthetic.csv", b"a,b\n")]}
        ).status_code
        == 302
    )
    report = RecipientReport.objects.get(kind="publication")
    correct = url("correct", report.pk)
    assert client.get(correct).status_code == 200
    data.update(reference="SYN-DOI-v2", reason="Citation corrected", keep_files="on")
    assert client.post(correct, data).status_code == 422
    agreement.refresh_from_db()
    data["expected_revision"] = agreement.revision
    response = client.post(correct, data, follow=True)
    assert response.status_code == 200
    for text in (
        "Version 1",
        "Version 2",
        "SYN-DOI-v1",
        "SYN-DOI-v2",
        "Citation corrected",
        "Superseded",
    ):
        assert text in response.text
    assert client.post(correct, data).status_code == 409
    params = {
        "kind": "publication",
        "agreement": agreement.pk,
        "received_from": TODAY().isoformat(),
        "received_to": TODAY().isoformat(),
    }
    page = client.get(url("list"), params)
    assert page.status_code == 200 and "SYN-DOI-v2" in page.text and "SYN-DOI-v1" not in page.text
    export = reverse("distribution:catalogue-export", args=["recipient-reports"])

    def rows(**query):
        response = client.get(export, query)
        assert response.status_code == 200
        return list(csv.DictReader(io.StringIO(response.content.decode())))

    listing = client.get(url("list"))
    assert (
        [r["Reference"] for r in rows()]
        == [item.reference for item in listing.context["page_obj"]]
        == ["SYN-DOI-v2", "SYN-FILE-1"]
    )
    (current,) = rows(**params)
    assert current["Version"] == "2" and current["Reference"] == "SYN-DOI-v2"
    assert current["Files"] == "1" and current["Agreement"] == agreement.number
    assert current["Received on"] == TODAY().isoformat() and current["Kind"] == "Publication"
    assert rows(kind="publication", agreement=draft(people, dist).pk) == []
    assert len(rows(received_to=(TODAY() - timedelta(days=1)).isoformat())) == 1
    assert len(rows(received_from=TODAY().isoformat())) == 1
    assert rows(q="v1") == [] and len(rows(q="half")) == 1
    before = AuditEvent.objects.filter(action="distribution.exported").count()
    for invalid in (
        {"sort": "retired"},
        {"missing": "value"},
        {"received_from": "2026-02-30"},
        {"agreement": [agreement.pk, ""]},
        {"kind": ["publication", ""]},
        {"received_from": [TODAY(), ""]},
        {"sort": ["received", "-received"]},
        {"q": ["half", ""]},
    ):
        invalid_page = client.get(url("list"), invalid)
        assert invalid_page.context["filter_form"].errors and not invalid_page.context["export_url"]
        assert not invalid_page.context["page_obj"].paginator.count
        assert client.get(export, invalid).status_code == (400 if "missing" in invalid else 302)
    assert AuditEvent.objects.filter(action="distribution.exported").count() == before
    data = governance_views.export_rows(
        actor=actor, slug="recipient-reports", filters={"kind": "data"}
    )
    assert len(data.decode().splitlines()) == 1


def test_reposting_a_stale_agreement_edit_cannot_undo_the_new_schedule(people, dist, world, client):
    actor = people["manager"]
    due = TODAY() + timedelta(days=7)
    later = TODAY() + timedelta(days=90)
    agreement = edit(people, dist.agreement, {"reporting_due_on": due})
    client.force_login(actor)
    edit_url = reverse("distribution:agreement-edit", args=[agreement.pk])
    old = client.get(edit_url).context["form"]["expected_revision"].value()
    record(people["manager2"], agreement, reporting_due_on=later)
    data = {
        "title": "Revised synthetic title",
        "reason": "Update only the title",
        "reporting_due_on": due.isoformat(),
        "expected_revision": old,
    }
    for _ in range(2):
        response = client.post(edit_url, data)
        assert response.status_code == 422
        data["expected_revision"] = response.context["form"]["expected_revision"].value()
        assert int(data["expected_revision"]) == old
    agreement.refresh_from_db()
    assert agreement.reporting_due_on == later
    fresh = client.get(edit_url).context["form"]
    assert fresh["expected_revision"].value() == agreement.revision
    assert fresh["reporting_due_on"].value() == later
