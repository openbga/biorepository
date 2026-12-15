"""A review never moves stock. Disposal keeps its original reason and approval rules."""

import csv
import io
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import dashboard, services
from specimens.models import DisposalRequest, OutputRecord, RetentionReview, Specimen

from .conftest import ask_disposal, catalogue, decide, make_user, register

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fast_password_hashing(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


def day(offset=0):
    return timezone.localdate() + timedelta(days=offset)


def review(actor, collection, **changes):
    collection.refresh_from_db()
    return services.record_retention_review(
        **{
            "actor": actor,
            "collection_id": collection.pk,
            "expected_revision": collection.revision,
            "reviewed_on": day(),
            "outcome": "dispose",
            "note": "Synthetic collection review",
            **changes,
        }
    )


def csv_rows(response):
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(response.content.decode())))


def test_due_register_export_and_dashboard_match_without_changing_stock(people, world, client):
    actor = people["manager"]
    client.force_login(actor)
    register(people["technician"], world)
    before = list(Specimen.objects.values())
    collection = world.collection
    earlier = catalogue(actor, "collection", code="OLDER", name="Earlier review")
    review(actor, earlier, reviewed_on=day(-4), next_review_on=day(-1))

    def check(expected):
        (queue,) = dashboard.manager_followups(actor)
        page = client.get(queue["url"])
        assert queue["count"] == len(expected) == page.context["page_obj"].paginator.count
        assert [item.code for item in page.context["page_obj"]] == expected
        rows = csv_rows(client.get(page.context["export_url"]))
        assert [row["code"] for row in rows] == expected
        return rows

    check([earlier.code])
    for value, count in (("true", 1), ("false", 2), ("", 2)):
        page = client.get(reverse("specimens:collection-list"), {"review_due": value})
        assert page.context["page_obj"].paginator.count == count
        assert len(csv_rows(client.get(page.context["export_url"]))) == count
    first = review(actor, collection, next_review_on=day(60))
    rows = check(sorted([collection.code, earlier.code]))
    current = next(row for row in rows if row["code"] == collection.code)
    assert current["next_review_on"] == day(60).isoformat()
    assert current["review_outcome"] == "Dispose of some or all"
    later = review(actor, collection, next_review_on=day(61), outcome="retain")
    check([earlier.code])
    review(actor, collection, reviewed_on=day(-1), next_review_on=day(10))
    corrected = review(
        people["admin"],
        collection,
        corrects_id=first.pk,
        reason="Revised note",
        note="Earlier decision",
        next_review_on=day(1),
    )
    assert corrected.corrects == first and corrected.version == 2
    check([earlier.code])
    assert collection.reviews.count() == 4
    audit = AuditEvent.objects.get(action="specimens.retention_review_corrected")
    assert audit.actor == people["admin"] and audit.reason == "Revised note"
    assert audit.before["note"] == first.note and audit.after["note"] == corrected.note
    assert (
        AuditEvent.objects.filter(action="specimens.retention_review_recorded", actor=actor).count()
        == 4
    )
    review(actor, collection, corrects_id=later.pk, reason="No review date", next_review_on=None)
    check([earlier.code])
    assert list(Specimen.objects.values()) == before and not DisposalRequest.objects.exists()


def test_review_rechecks_dates_revisions_and_versions(people, world):
    actor = people["manager"]
    first = review(actor, world.collection)
    another = catalogue(actor, "collection", code="SYN", name="Synthetic")
    for data in (
        {"expected_revision": 1},
        {"reviewed_on": day(1)},
        {"note": " "},
        {"outcome": "missing"},
        {"corrects_id": first.pk, "reason": " "},
    ):
        with pytest.raises(ValidationError):
            review(actor, world.collection, **data)
    with pytest.raises(ValidationError):
        review(actor, another, corrects_id=first.pk, reason="Wrong collection")
    review(actor, world.collection, corrects_id=first.pk, reason="Updated record")
    with pytest.raises(ValidationError):
        review(actor, world.collection, corrects_id=first.pk, reason="Stale correction")
    assert RetentionReview.objects.count() == 2


@pytest.mark.parametrize("role", ["technician", "viewer"])
def test_review_and_catalogue_access(people, world, client, role):
    manager = people["manager"]
    actor = people[role]
    collection = world.collection
    item = review(manager, collection)
    category = catalogue(manager, "disposal_category", code="QUALITY", name="Example category")
    client.force_login(actor)
    assert dashboard.manager_followups(actor) == []
    for route, args in (
        ("retention-create", [collection.pk]),
        ("retention-correct", [collection.pk, item.pk]),
        ("disposal-category-create", []),
        ("disposal-category-edit", [category.pk]),
    ):
        path = reverse("specimens:" + route, args=args)
        assert client.get(path).status_code == 403
        assert client.post(path, {}).status_code == 403
    assert client.get(reverse("specimens:retention-list", args=[collection.pk])).status_code == 200
    categories = client.get(reverse("specimens:disposal-category-list"))
    assert csv_rows(client.get(categories.context["export_url"]))[0]["code"] == category.code
    with pytest.raises(PermissionDenied):
        review(actor, collection)
    with pytest.raises(PermissionDenied):
        catalogue(actor, "disposal_category", code="BAD", name="Example")


def test_review_form_preserves_state_and_versions(people, world, client):
    manager = people["manager"]
    client.force_login(manager)
    obj = world.collection
    endpoint = reverse("specimens:retention-create", args=[obj.pk])
    data = {
        "expected_revision": obj.revision,
        "outcome": "transfer",
        "reviewed_on": day().isoformat(),
        "note": "Transfer decision",
    }
    assert client.get(endpoint).status_code == 200
    assert client.post(endpoint, {**data, "reviewed_on": day(1).isoformat()}).status_code == 422
    response = client.post(endpoint, data, follow=True)
    assert response.status_code == 200 and "Transfer decision" in response.text
    assert client.post(endpoint, data).status_code == 422
    one = RetentionReview.objects.get()
    change = reverse("specimens:retention-correct", args=[obj.pk, one.pk])
    obj.refresh_from_db()
    data.update(expected_revision=obj.revision, note="Corrected wording")
    assert client.post(change, data).status_code == 422
    response = client.post(change, {**data, "reason": "Correction reason"}, follow=True)
    for text in ("Transfer decision", "Corrected wording", "Superseded", "Correction reason"):
        assert text in response.text


def test_disposal_keeps_the_chosen_category_after_a_catalogue_change(people, world, client):
    manager = people["manager"]
    requester = people["approver"]
    category = catalogue(manager, "disposal_category", code="RETENTION", name="Period ended")
    old = ask_disposal(requester, register(requester, world))
    assert old.category_id is None and old.category_label == ""
    specimen = register(requester, world)
    client.force_login(requester)
    endpoint = reverse("specimens:disposal-request", args=[specimen.pk])
    value = next(
        key for key, label in client.get(endpoint).context["form"].fields["category"].choices if key
    )
    data = {
        "expected_revision": specimen.revision,
        "method": "Approved local method",
        "destination": "Synthetic destination",
        "reason": "Study closure",
        "category": value,
    }
    assert client.post(endpoint, data).status_code == 302
    request = DisposalRequest.objects.get(specimen=specimen)
    assert request.category_label == "RETENTION · Period ended"
    with pytest.raises(ValidationError):
        decide(requester, request)
    other_approver = make_user("synthetic-manager", "manager", approver=True)
    assert decide(other_approver, request).decision == "approve"
    services.save_specimen_catalogue(
        actor=manager,
        kind="disposal_category",
        object_id=category.pk,
        expected_revision=category.revision,
        values={"name": "Updated wording", "is_active": False},
        reason="Correction",
    )
    request.refresh_from_db()
    assert request.category_label == "RETENTION · Period ended"
    audit = AuditEvent.objects.get(
        action="specimens.disposal_requested", object_id=str(specimen.pk)
    )
    assert (
        audit.after["category_code"] == "RETENTION"
        and audit.after["category_name"] == "Period ended"
    )
    other = register(requester, world)
    assert (
        client.post(
            reverse("specimens:disposal-request", args=[other.pk]),
            {**data, "expected_revision": other.revision},
        ).status_code
        == 422
    )
    with pytest.raises(ValidationError):
        services.request_disposal(
            actor=requester,
            specimen_id=other.pk,
            expected_revision=other.revision,
            method="Example",
            destination="Example",
            reason="Example",
            category_id=category.pk,
        )
    page = client.get(reverse("specimens:disposal-list"), {"category": category.pk})
    assert page.context["page_obj"].paginator.count == 1
    assert request.category_label in page.text
    (row,) = csv_rows(client.get(page.context["export_url"]))
    assert (
        row["Reason category"] == request.category_label and row["Specimen"] == specimen.accession
    )
    assert (
        request.category_label
        in client.get(reverse("specimens:disposal-detail", args=[request.pk])).text
    )


def test_invalid_catalogue_selection_cannot_download_a_broader_csv(client, people, world):
    actor = people["manager"]
    client.force_login(actor)
    catalogue(actor, "disposal_category", code="QUALITY", name="Synthetic category")
    for kind, params in (
        ("collection", {"review_due_typo": "on"}),
        ("collection", {"review_due": "invalid"}),
        ("collection", {"review_due": "0"}),
        ("collection", {"review_due": "1"}),
        ("collection", {"review_due": ["on", ""]}),
        ("collection", {"sort": "retired"}),
        ("disposal_category", {"review_due": "on"}),
        ("disposal_category", {"sort": "retired"}),
    ):
        url = reverse(f"specimens:{kind.replace('_', '-')}-list")
        page = client.get(url, params)
        assert page.context["page_obj"].paginator.count == 0
        assert not page.context["export_url"]
        assert b"Clear the filters" in page.content
        export = client.get(reverse("specimens:catalogue-export", args=[kind]), params)
        assert export.status_code == 302 and export.url.startswith(url)
    assert not OutputRecord.objects.exists()
