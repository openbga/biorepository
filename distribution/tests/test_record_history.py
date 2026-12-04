"""The History panel on distribution records retains access to older audit entries."""

import re
from uuid import UUID

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent

from .conftest import new_request
from .helpers import fast_password_hashing, shipment_for  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", ["study", "consent", "agreement", "request", "shipment"])
def test_readers_can_browse_all_changes_to_one_distribution_record(
    client, people, dist, world, monkeypatch, kind
):
    if kind == "request":
        record = new_request(people["technician"], dist, world)
    elif kind == "shipment":
        _, _, record = shipment_for(people, dist, world)
    else:
        record = getattr(dist, kind)
    detail = reverse(f"distribution:{kind}-detail", args=[record.pk])
    client.force_login(people["viewer"])
    original_ids = list(
        AuditEvent.objects.filter(object_type=record._meta.label_lower, object_id=str(record.pk))
        .order_by("-occurred_at", "-id")
        .values_list("id", flat=True)
    )
    assert original_ids
    assert b"?history_page=" not in client.get(detail).content

    def change(number):
        return AuditEvent(
            id=UUID(int=number),
            object_type=record._meta.label_lower,
            object_id=str(record.pk),
            actor=people["manager"],
            action="distribution.record_updated",
            reason=f"Synthetic history change {number:02d}",
        )

    # More than one page has the same timestamp. Insert out of UUID order.
    other_record = change(52)
    other_record.object_id = "other-synthetic-record"
    other_type = change(53)
    other_type.object_type = "distribution.unrelated"
    timestamp = timezone.now()
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        AuditEvent.objects.bulk_create(
            [*(change(n) for n in range(51, 0, -1)), other_record, other_type]
        )

    first = client.get(detail).content.decode()
    reasons = re.compile(r"Synthetic history change (\d{2})")
    assert reasons.findall(first) == [f"{n:02d}" for n in range(2, 52)]
    assert 'href="?history_page=2#history-heading"' in first
    assert 'aria-labelledby="history-heading">' in first

    older = client.get(detail, {"history_page": 2})
    assert [entry.id for entry in older.context["history"]] == [UUID(int=1), *original_ids]
    html = older.content.decode()
    assert reasons.findall(html) == ["01"]
    assert 'href="?history_page=1#history-heading"' in html
    assert 'aria-labelledby="history-heading" open>' in html
    latest = client.get(detail, {"history_page": 1}).content.decode()
    assert reasons.findall(latest) == reasons.findall(first)
    assert 'aria-labelledby="history-heading" open>' in latest

    client.force_login(people["nobody"])
    assert client.get(detail, {"history_page": 2}).status_code == 403


@pytest.mark.parametrize("kind", ["category", "consent_form", "institution", "investigator"])
def test_catalogue_edit_links_to_its_history(client, people, dist, kind):
    if kind == "category":
        record = dist.categories["GENERAL"]
    else:
        record = getattr(dist, "form" if kind == "consent_form" else kind)
    route = kind.replace("_", "-")
    edit = reverse(f"distribution:{route}-edit", args=[record.pk])
    history = reverse("distribution:catalogue-history", kwargs={"kind": kind, "pk": record.pk})
    client.force_login(people["manager"])

    for headers in ({}, {"X-VR-Form": "1"}):
        response = client.get(edit, headers=headers)
        assert response.status_code == 200
        assert f'href="{history}"'.encode() in response.content

    response = client.get(history)
    assert response.status_code == 200
    assert f'href="{edit}"'.encode() in response.content
    assert b"Initial definition" in response.content
    assert b"?history_page=" not in response.content


def test_catalogue_history_paginates_only_changes_to_the_selected_entry(
    client, people, dist, monkeypatch
):
    record = dist.categories["GENERAL"]
    history = reverse(
        "distribution:catalogue-history", kwargs={"kind": "category", "pk": record.pk}
    )

    def change(number, **overrides):
        values = {
            "id": UUID(int=number),
            "actor": people["manager"],
            "action": "distribution.category_updated",
            "object_type": record._meta.label_lower,
            "object_id": str(record.pk),
            "reason": f"Synthetic scope category change {number:02d}",
        }
        return AuditEvent(**(values | overrides))

    timestamp = timezone.now()
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: timestamp)
        AuditEvent.objects.bulk_create(
            [
                *(change(n) for n in [*range(2, 52, 2), *range(51, 0, -2)]),
                change(52, object_id=str(dist.categories["GENETIC"].pk)),
                change(53, object_type="distribution.institution"),
            ]
        )

    client.force_login(people["manager"])
    reasons = re.compile(r"Synthetic scope category change (\d{2})")
    first = client.get(history).content.decode()
    assert reasons.findall(first) == [f"{n:02d}" for n in range(2, 52)]
    assert "Initial definition" not in first
    older_link = "?history_page=2#history-heading"
    assert f'href="{older_link}"' in first
    older = client.get(history + older_link).content.decode()
    assert reasons.findall(older) == ["01"]
    assert "Initial definition" in older
    assert 'href="?history_page=1#history-heading"' in older
    assert client.post(history).status_code == 405

    create = client.get(reverse("distribution:category-create"))
    assert b">Change history</a>" not in create.content
    for role in ("viewer", "technician"):
        client.force_login(people[role])
        assert client.get(history + older_link).status_code == 403
