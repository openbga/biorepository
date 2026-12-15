"""Recipient reports of end of use. All fixtures and attachments are synthetic."""

import importlib
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import Attachment, AuditEvent
from distribution import dashboard, queries, services
from distribution.models import EndOfUse, Shipment, ShipmentEvent
from distribution.record_rows import specimen_rows
from specimens.models import Specimen
from specimens.tests.test_concurrency import race

from .helpers import (
    collection,
    consent_for,
    csv_file,
    dispatch,
    dispatched,
    fast_password_hashing,  # noqa: F401
    fresh,
    govern,
    link,
    make_agreement,
    make_form,
    make_specimen,
    make_study,
    shipment_for,
)
from .test_concurrency import HoldFirst
from .test_services_consent import withdraw

pytestmark = pytest.mark.django_db


def report(people, shipment, items, **changes):
    return services.record_end_of_use(
        **{
            "actor": people["technician"],
            "shipment_id": shipment.pk,
            "expected_revision": shipment.revision,
            "item_ids": [item.pk for item in items],
            "outcome": "used",
            "reported_on": timezone.localdate(),
            "reported_by": "Synthetic recipient",
            "reference": "SYN-REPORT",
            **changes,
        }
    )


def end_agreement(people, dist, days=0):
    agreement = fresh(dist.agreement)
    services.terminate_agreement(
        actor=people["manager"],
        agreement_id=agreement.pk,
        expected_revision=agreement.revision,
        terminated_on=timezone.localdate() + timedelta(days=days),
        reason="Synthetic agreement ended",
    )


def return_one(people, item):
    return services.record_return(
        actor=people["technician"],
        item_id=item.pk,
        expected_revision=fresh(item.specimen).revision,
        quantity=Decimal("1.5"),
        supplied_text="1.5",
        thaw_count=None,
        condition="Unopened",
        recipient_id=people["technician"].pk,
        occurred_at=timezone.now(),
        reason="Synthetic return",
    )


def test_one_answer_per_item_shared_attachment_and_reasoned_correction(people, dist, world):
    _, _, shipment = dispatched(people, dist, world)
    items = list(shipment.items.all())
    before = [(i.specimen.status, i.specimen.revision) for i in items]
    count = Attachment.objects.count()
    rows = report(people, shipment, items, outcome="destroyed", upload=csv_file())
    assert len(rows) == 2 and rows[0].attachment_id == rows[1].attachment_id
    assert Attachment.objects.count() == count + 1
    assert (
        AuditEvent.objects.filter(
            action="distribution.end_of_use_recorded", actor=people["technician"]
        ).count()
        == 2
    )
    shipment.refresh_from_db()
    with pytest.raises(ValidationError, match="reason"):
        report(people, shipment, items[:1], corrects_id=rows[0].pk)
    with pytest.raises(ValidationError, match="latest"):
        report(people, shipment, items[:1], corrects_id=rows[1].pk, reason="Wrong line")
    (change,) = report(
        people, shipment, items[:1], corrects_id=rows[0].pk, reason="Synthetic correction"
    )
    assert change.version == 2 and change.corrects == rows[0]
    assert change.attachment_id == rows[0].attachment_id
    assert fresh(rows[0]).outcome == "destroyed"
    event = AuditEvent.objects.get(action="distribution.end_of_use_corrected")
    assert event.reason == change.reason and event.before["version"] == 1
    assert event.after["version"] == 2 and event.after["outcome"] == "Used up"
    with pytest.raises(ValidationError, match="latest"):
        report(people, fresh(shipment), items[:1], corrects_id=rows[0].pk, reason="Stale")
    current = [fresh(i.specimen) for i in items]
    assert all(s.status == Specimen.Status.DISTRIBUTED for s in current)
    assert [(s.status, s.revision) for s in current] == before
    for specimen, label in zip(current, ["Used up", "Destroyed by the recipient"], strict=True):
        rows = specimen_rows(people["viewer"], specimen)
        assert any(row["status_label"] == label for row in rows)


def test_batch_bounds_dates_and_roles(people, dist, world):
    _, _, shipment = shipment_for(people, dist, world)
    with pytest.raises(PermissionDenied):
        report(people, shipment, [], actor=people["viewer"])
    with pytest.raises(ValidationError, match="dispatched"):
        report(people, shipment, [], item_ids=[uuid.uuid4()])
    dispatch(people, shipment)
    shipment.refresh_from_db()
    items = list(shipment.items.all())
    for changes, error in (
        ({"item_ids": []}, "200"),
        ({"item_ids": [uuid.uuid4() for _ in range(201)]}, "200"),
        ({"item_ids": [items[0].pk] * 2}, "once"),
        ({"item_ids": [items[0].pk, uuid.uuid4()]}, "this shipment"),
        ({"outcome": "returned"}, "end of use"),
        ({"reported_on": timezone.localdate() + timedelta(days=1)}, "future"),
        ({"reported_on": timezone.localdate() - timedelta(days=1)}, "precede dispatch"),
        ({"reported_by": "   "}, "who reported"),
        ({"reference": ""}, "reference"),
    ):
        with pytest.raises(ValidationError, match=error):
            report(people, shipment, items, **changes)
    assert not EndOfUse.objects.exists() and fresh(shipment).revision == shipment.revision


def test_recorded_return_counts_and_blocks_the_whole_batch(people, dist, world):
    _, _, shipment = dispatched(people, dist, world)
    items = list(shipment.items.all())
    end_agreement(people, dist)
    return_one(people, items[1])
    shipment.refresh_from_db()
    assert queries.awaiting_end_of_use(Shipment.objects.all()).get() == shipment
    count = Attachment.objects.count()
    with pytest.raises(ValidationError, match=items[1].accession):
        report(people, shipment, items, upload=csv_file())
    assert not EndOfUse.objects.exists() and Attachment.objects.count() == count
    report(people, shipment, items[:1], outcome="retained")
    assert not queries.awaiting_end_of_use(Shipment.objects.all()).exists()


def test_destruction_counts_only_for_withdrawn_study_in_mixed_shipment(people, dist, world):
    study = make_study(people, "SYN-OTHER")
    other = collection(people, "SYN-SECOND")
    original = govern(people, study, other)
    form = make_form(people, study, [dist.categories["GENERAL"]])
    consent_for(people, study, form, world.participant, answers={"GENERAL": "permitted"})
    dist.specimens[1] = make_specimen(people, world, "A1", collection=other)
    _, _, shipment = dispatched(people, dist, world)
    first = shipment.items.get(specimen=dist.specimens[0])
    second = shipment.items.get(specimen=dist.specimens[1])
    end_agreement(people, dist)
    withdrawal = withdraw(people, dist.consent)

    def follow(action):
        return services.record_follow_up(
            actor=people["manager"],
            withdrawal_id=withdrawal.pk,
            shipment_id=shipment.pk,
            action=action,
            note="Synthetic report from recipient",
            occurred_at=timezone.now(),
        )

    follow("returned")
    assert all(not queries.end_of_use_label(i) for i in queries.with_end_of_use(shipment.items))
    confirmed = follow("destruction_confirmed")
    rows = {i.pk: i for i in queries.with_end_of_use(shipment.items)}
    assert rows[first.pk].destruction_id == confirmed.pk
    assert rows[second.pk].destruction_id is None
    assert queries.awaiting_end_of_use(Shipment.objects.all()).get() == shipment
    # Linking another collection later cannot extend what the recipient confirmed.
    services.end_collection_link(
        actor=people["manager"],
        link_id=original.pk,
        expected_revision=fresh(study).revision,
        reason="Synthetic transfer",
    )
    later = govern(people, dist.study, other)
    assert later.linked_at > confirmed.recorded_at
    assert queries.with_end_of_use(shipment.items).get(pk=second.pk).destruction_id is None
    assert queries.awaiting_end_of_use(Shipment.objects.all()).get() == shipment
    with pytest.raises(ValidationError, match=first.accession):
        report(people, shipment, [second, first])
    assert not EndOfUse.objects.exists()
    report(people, shipment, [second])
    assert not queries.awaiting_end_of_use(Shipment.objects.all()).exists()
    assert EndOfUse.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_overlapping_answers_commit_only_once(people, dist, world, monkeypatch):
    _, _, shipment = dispatched(people, dist, world)
    items = list(shipment.items.all())
    first, second = race(
        HoldFirst(monkeypatch),
        lambda: report(people, shipment, items[:1]),
        lambda: report(people, shipment, items, outcome="destroyed"),
    )
    assert len(first) == 1 and isinstance(second, ValidationError)
    assert EndOfUse.objects.count() == 1 and EndOfUse.objects.get().item == items[0]


def test_ended_agreement_opens_exact_pending_shipments_until_last_answer(
    people, dist, world, client
):
    _, _, shipment = dispatched(people, dist, world)
    manager = people["manager"]
    key = f"shipment_end_use_{dist.agreement.pk}"

    def queue():
        return {row["key"]: row for row in dashboard.manager_followups(manager)}.get(key)

    assert not queue()
    end_agreement(people, dist)
    assert queue()["count"] == 1
    assert not dashboard.manager_followups(people["viewer"])
    client.force_login(manager)
    page = client.get(queue()["url"])
    assert page.status_code == 200 and not page.context["filter_form"].errors
    assert list(page.context["page_obj"]) == [shipment]
    assert dist.agreement.number in page.text
    assert client.get(queue()["url"] + "&end_use=bogus").context["filter_form"].errors
    detail = reverse("distribution:shipment-detail", args=[shipment.pk])
    create = reverse("distribution:end-of-use", args=[shipment.pk])
    assert create in client.get(detail).text
    items = list(shipment.items.all())
    first = report(people, shipment, items[:1], outcome="retained")[0]
    assert queue()["count"] == 1
    page = client.get(create)
    choices = dict(page.context["form"].fields["items"].choices)
    assert list(choices) == [str(items[1].pk)]
    assert "Already recorded" in page.text and items[0].accession in page.text
    shipment.refresh_from_db()
    data = {
        "expected_revision": shipment.revision,
        "items": [str(items[1].pk)],
        "outcome": "destroyed",
        "reported_on": timezone.localdate().isoformat(),
        "reported_by": "SYN-RECIPIENT",
        "reference": "SYN-FILE",
    }
    from django.core.files.uploadedfile import SimpleUploadedFile

    data["attachment"] = SimpleUploadedFile(
        "synthetic.csv", b"synthetic,status\\nSYN-X,reported\\n"
    )
    assert client.post(create, data).status_code == 302
    assert not queue()
    latest = EndOfUse.objects.get(item=items[1])
    correction = reverse("distribution:end-of-use-correct", args=[latest.pk])
    detail_page = client.get(detail)
    assert create not in detail_page.text and correction in detail_page.text
    assert "SYN-FILE" in detail_page.text and "synthetic.csv" in detail_page.text
    download = reverse("distribution:attachment", args=["end-of-use", latest.pk])
    client.force_login(people["viewer"])
    assert client.get(download).status_code == 200
    assert correction not in client.get(detail).text
    for route in (create, correction):
        assert client.get(route).status_code == 403
        assert client.post(route, {}).status_code == 403
    client.force_login(people["technician"])
    initial = client.get(correction).context["form"].initial
    assert initial["reference"] == "SYN-FILE"
    assert (
        client.post(
            correction,
            {
                **initial,
                "outcome": "used",
                "reason": "Synthetic correction",
                "remove_attachment": "on",
            },
        ).status_code
        == 302
    )
    replacement = EndOfUse.objects.get(corrects=latest)
    assert replacement.attachment_id is None and first.item_id != replacement.item_id
    assert "Earlier answer" in client.get(detail).text


def test_expiry_is_inclusive_and_future_termination_waits_for_date(people, dist, world):
    _, _, shipment = dispatched(people, dist, world)
    expires = dist.agreement.expires_on
    all_shipments = Shipment.objects.all()
    assert not queries.awaiting_end_of_use(all_shipments, today=expires).exists()
    assert (
        queries.awaiting_end_of_use(all_shipments, today=expires + timedelta(days=1)).get()
        == shipment
    )
    end_agreement(people, dist, days=1)
    assert not queries.awaiting_end_of_use(all_shipments).exists()
    tomorrow = timezone.localdate() + timedelta(days=1)
    assert queries.awaiting_end_of_use(all_shipments, today=tomorrow).get() == shipment


def test_relink_does_not_reassign_a_sent_shipment(people, dist, world, client):
    request, _, shipment = dispatched(people, dist, world)
    actor = people["manager"]
    end_agreement(people, dist)
    link(people, request, None)
    assert queries.awaiting_end_of_use(Shipment.objects.all()).get() == shipment
    active = make_agreement(people, dist)
    link(people, request, active)
    assert fresh(shipment).dispatched_under == dist.agreement
    client.force_login(actor)
    queue = {row["key"]: row for row in dashboard.manager_followups(actor)}
    entry = queue[f"shipment_end_use_{dist.agreement.pk}"]
    assert entry["count"] == 1
    page = client.get(entry["url"])
    assert list(page.context["page_obj"]) == [shipment]
    assert shipment.number in client.get(page.context["export_url"]).content.decode()
    wrong = client.get(reverse("distribution:shipment-list"), {"agreement": active.pk})
    assert not list(wrong.context["page_obj"])
    detail = client.get(reverse("distribution:shipment-detail", args=[shipment.pk]))
    assert reverse("distribution:agreement-detail", args=[dist.agreement.pk]) in detail.text
    consent = client.get(reverse("distribution:consent-detail", args=[dist.consent.pk]))
    assert dist.agreement.number in consent.text
    with pytest.raises(IntegrityError, match="permanent"), transaction.atomic():
        Shipment.objects.filter(pk=shipment.pk).update(dispatched_under=active)


def test_dispatch_agreement_replay_and_rolling_upgrade(people, dist, world):
    request, _, shipment = shipment_for(people, dist, world)
    # Previous builds save the state without knowing about the new column.
    Shipment.objects.filter(pk=shipment.pk).update(
        state="dispatched", dispatched_at=timezone.now(), dispatched_by=people["technician"]
    )
    shipment.refresh_from_db()
    assert shipment.dispatched_under == dist.agreement
    # A historical row from before the column existed. Record a later link change, then
    # replay the migration. The entered event time may predate the link.
    shipment.pk = None
    shipment.dispatched_under = None
    shipment.save(force_insert=True)
    ShipmentEvent.objects.create(
        shipment=shipment,
        kind="dispatched",
        actor=people["manager"],
        occurred_at=timezone.now() - timedelta(days=1),
    )
    link(people, request, make_agreement(people, dist))
    migration = importlib.import_module("distribution.migrations.0009_dispatch_agreement")
    with connection.cursor() as cursor:
        cursor.execute(migration.BACKFILL)
    assert fresh(shipment).dispatched_under == dist.agreement


def test_malformed_shipment_filters_never_broaden_page_or_download(people, dist, world, client):
    dispatched(people, dist, world)
    client.force_login(people["manager"])
    register = reverse("distribution:shipment-list")
    download = reverse("distribution:export", args=["shipments"])
    for params in (
        "end_use=pending&end_use=",
        "agreement=1&agreement=",
        "q=SYN-NONE&q=",
        "end_use_typo=pending",
    ):
        page = client.get(register + "?" + params)
        assert page.context["filter_form"].errors
        assert not list(page.context["page_obj"])
        assert not page.context.get("export_url")
        response = client.get(download + "?" + params)
        if params.startswith("end_use_typo"):
            assert response.status_code == 400
        else:
            assert response.status_code == 302 and response.url == register + "?" + params
