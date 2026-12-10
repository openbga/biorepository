import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone
from pytest_django.asserts import assertRedirects

from core.models import AuditEvent
from quality.dashboard import manager_decisions, status_waiting
from quality.deviation_exports import export_deviations
from quality.tests.test_deviations import create, review, submit

pytestmark = pytest.mark.django_db

HEADERS = ["Deviation", "Status", "Title", "Occurred at", "Updated", "Created by"]
EXPORT_ACTION = "quality.deviations_exported"


def csv_rows(response):
    return list(csv.reader(io.StringIO(response.content.decode(), newline="")))


def test_review_queue_register_and_export_follow_the_latest_submission(client, people):
    manager = people["manager"]
    # Both records await review generally, but this manager cannot decide either.
    submit(people, create(people, role="manager", complete=True))
    resubmitted = submit(people, create(people, complete=True), role="manager")
    create(people)
    first = submit(people, create(people, complete=True))
    review(people, submit(people, create(people, complete=True)))
    (before,) = manager_decisions(manager)
    assert before["count"] == 1
    returned = review(people, resubmitted, role="admin", decision="return")
    eligible = submit(people, returned, role="technician2")

    (queue,) = manager_decisions(manager)
    assert queue["count"] == 2 and queue["oldest_at"] == first.submitted_at
    client.force_login(manager)
    register = client.get(queue["url"])
    assert register.context["filter_form"]["awaiting_me"].value()
    assert set(register.context["page_obj"]) == {first, eligible}
    export = client.get(register.context["export_url"])
    assert {row[0] for row in csv_rows(export)[1:]} == {first.number, eligible.number}
    assert AuditEvent.objects.get(action=EXPORT_ACTION).after["filters"] == {"awaiting_me": True}


def test_shared_review_filter_cannot_export_an_unfiltered_register(client, people):
    submit(people, create(people, complete=True))
    client.force_login(people["manager"])
    queue = manager_decisions(people["manager"])[0]
    export_url = client.get(queue["url"]).context["export_url"]
    client.force_login(people["technician"])
    assert manager_decisions(people["technician"]) == []
    page = client.get(queue["url"])
    assert "awaiting_me" not in page.context["filter_form"].fields
    assert b"Only managers and administrators can use Awaiting my review" in page.content
    assert not page.context["page_obj"] and not page.context["export_url"]
    assert client.get(export_url).status_code == 400
    assert not AuditEvent.objects.filter(action=EXPORT_ACTION).exists()


def test_viewer_waiting_age_uses_the_current_submission_from_any_requester(client, people):
    first = submit(people, create(people, complete=True))
    other = submit(people, create(people, role="manager", complete=True), role="manager")
    returned = review(people, first, decision="return")
    resubmitted = submit(people, returned)
    create(people)
    review(people, submit(people, create(people, complete=True)))
    viewer = people["viewer"]

    (queue,) = status_waiting(viewer)
    assert queue["count"] == 2 and queue["oldest_at"] == other.submitted_at
    client.force_login(viewer)
    register = client.get(queue["url"])
    assert register.context["filter_form"]["status"].value() == "awaiting_review"
    assert set(register.context["page_obj"]) == {other, resubmitted}
    assert status_waiting(people["nobody"]) == []


def test_export_matches_register_selection_and_order_across_pages(client, people):
    earlier = timezone.now() - timedelta(days=2)
    later = earlier + timedelta(days=1)
    tied = [create(people, title="Synthetic review", occurred_at=earlier) for _ in range(25)]
    latest = create(people, description="Synthetic review found this issue.", occurred_at=later)
    create(people, occurred_at=later)
    submit(people, create(people, complete=True, title="Synthetic review", occurred_at=later))
    client.force_login(people["viewer"])
    params = {"q": "  Synthetic review  ", "status": "open", "sort": "-observed", "per_page": "25"}

    register_url = reverse("quality:deviation-list")
    first_page = client.get(register_url, params).context["page_obj"]
    second_page = client.get(register_url, {**params, "page": "2"}).context["page_obj"]
    response = client.get(reverse("quality:deviation-export"), {**params, "page": "2"})

    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="deviations.csv"'
    assert response["Cache-Control"] == "no-store"
    headers, *rows = csv_rows(response)
    assert headers == HEADERS
    assert [row[0] for row in rows] == [latest.number, *(record.number for record in tied)]
    assert [row[0] for row in rows] == [record.number for record in [*first_page, *second_page]]
    event = AuditEvent.objects.get(action=EXPORT_ACTION)
    assert event.actor == people["viewer"]
    assert event.object_type == "quality.deviation_export"
    assert event.object_id == "deviations"
    assert event.after == {
        "filters": {"q": "Synthetic review", "status": "open"},
        "sort": "-observed",
        "rows": 26,
    }


def test_export_searches_by_deviation_number(client, people):
    selected = create(people)
    create(people)
    client.force_login(people["viewer"])
    url = reverse("quality:deviation-export")

    for query in (selected.number.lower(), str(selected.pk)):
        response = client.get(url, {"q": query})
        assert response.status_code == 200
        _, row = csv_rows(response)
        assert row[0] == selected.number


def test_export_formats_register_columns_and_excludes_detail_narratives(client, people):
    creator = people["technician"]
    creator.first_name, creator.last_name = "@Synthetic", "Example"
    creator.save(update_fields=["first_name", "last_name"])
    title = '=Synthetic résumé, "review"\ncontinued'
    occurred_at = datetime(2025, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
    reviewed = submit(people, create(people, complete=True, title=title, occurred_at=occurred_at))
    opened = create(people, role="technician2", occurred_at=occurred_at)
    client.force_login(people["technician"])

    with timezone.override("Asia/Kolkata"):
        response = client.get(reverse("quality:deviation-export"), {"sort": "number"})
        assert response.status_code == 200
        headers, reviewed_row, opened_row = csv_rows(response)
        assert headers == HEADERS
        assert reviewed_row == [
            reviewed.number,
            "Awaiting review",
            "'" + title,
            "2025-01-02T08:34:05.123456+05:30",
            timezone.localtime(reviewed.updated_at).isoformat(),
            "'@Synthetic Example",
        ]
        assert opened_row == [
            opened.number,
            "Open",
            opened.title,
            "2025-01-02T08:34:05.123456+05:30",
            timezone.localtime(opened.updated_at).isoformat(),
            people["technician2"].username,
        ]
    for omitted in (
        reviewed.description,
        reviewed.investigation,
        reviewed.corrective_action,
        reviewed.effectiveness,
        creator.email,
        "Investigation ready for independent review",
    ):
        assert omitted not in response.content.decode()


@pytest.mark.parametrize("role", ["admin", "manager", "technician", "viewer"])
def test_export_allows_read_roles_and_audits_an_empty_selection(client, people, role):
    create(people)
    client.force_login(people[role])
    response = client.get(reverse("quality:deviation-export"), {"q": "no-such-report"})

    assert response.status_code == 200
    assert csv_rows(response) == [HEADERS]
    event = AuditEvent.objects.get(action=EXPORT_ACTION)
    assert event.actor == people[role]
    assert event.after == {"filters": {"q": "no-such-report"}, "sort": "-updated", "rows": 0}


def test_export_rejects_unauthorized_users_at_the_view_and_service(client, people):
    url = reverse("quality:deviation-export")
    assert client.get(url).status_code == 302
    actor = people["nobody"]
    actor.is_superuser = True
    actor.save(update_fields=["is_superuser"])
    client.force_login(actor)
    assert client.get(url).status_code == 403
    with pytest.raises(PermissionDenied):
        export_deviations(actor=actor, params={})
    assert not AuditEvent.objects.filter(action=EXPORT_ACTION).exists()


@pytest.mark.parametrize(
    "params",
    [
        {"status": "unknown"},
        {"sort": "unknown"},
        {"unexpected": "1"},
        {"per_page": "999"},
        {"q": "Synthetic\x00report"},
    ],
)
def test_export_rejects_invalid_parameters_without_an_audit(client, people, params):
    client.force_login(people["viewer"])
    response = client.get(reverse("quality:deviation-export"), params)

    assert response.status_code == 400
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert "Content-Disposition" not in response
    assert not AuditEvent.objects.filter(action=EXPORT_ACTION).exists()


def test_saved_export_reopens_the_filtered_deviation_register(client, people, monkeypatch):
    monkeypatch.setattr("quality.deviation_exports.EXPORT_CAP", 1)
    selected = create(people, title="Synthetic label abrasion")
    viewer = people["viewer"]
    client.force_login(viewer)
    route = "quality:deviation-list"
    params = {"q": "Synthetic label", "status": "open", "sort": "title"}
    saved_link = client.get(reverse(route), params).context["export_url"]
    assert saved_link

    create(people, title="Synthetic label discrepancy")
    returned = client.get(saved_link, follow=True)
    assertRedirects(returned, reverse(route, query=params))
    assert b"Narrow the filters to 1 deviations or fewer." in returned.content
    assert b"Narrow the filters to export CSV. The row limit is 1." in returned.content
    assert not returned.context["export_url"]
    assert not AuditEvent.objects.filter(action=EXPORT_ACTION).exists()

    filters = {"q": "label abrasion", "status": "open"}
    narrowed = client.get(reverse(route), {**filters, "sort": "title"})
    download = client.get(narrowed.context["export_url"])
    assert download.status_code == 200
    _, row = csv_rows(download)
    assert row[0] == selected.number
    event = AuditEvent.objects.get(action=EXPORT_ACTION)
    assert event.actor == viewer
    assert event.after == {"filters": filters, "sort": "title", "rows": 1}
