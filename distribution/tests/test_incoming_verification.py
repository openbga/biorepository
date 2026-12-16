"""Verify an incoming shipment, record and resolve discrepancies, and close it (8.2 part 3)."""

import re
import threading
from datetime import timedelta
from html import unescape

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.audit import events_for
from distribution import incoming_services as services
from distribution.incoming_models import (
    IncomingDiscrepancy,
    IncomingDiscrepancyResolution,
    IncomingShipment,
    IncomingShipmentSpecimen,
    IncomingVerification,
)
from distribution.incoming_views import history_changes
from distribution.models import Institution
from specimens import services as specimen_services
from specimens.models import CustodyEvent, Hold, Specimen
from specimens.tests.conftest import registration
from specimens.tests.test_concurrency import race

from .helpers import fast_password_hashing  # noqa: F401

pytestmark = pytest.mark.django_db


def receive(actor, institution, *, reference="DEMO-MANIFEST-03"):
    return services.record_incoming_shipment(
        actor=actor,
        institution=institution,
        sender_reference=reference,
        received_at=timezone.now() - timedelta(hours=2),
        received_by_name="Example Receiver",
        packages_expected=1,
        packages_received=1,
        specimens_expected=3,
        specimens_received=2,
        package_condition="as_expected",
        container_condition="as_expected",
        refrigerant_on_arrival="adequate",
    )


@pytest.fixture
def institution(people):
    return Institution.objects.create(
        code="DEMO-SITE", name="Synthetic collection site", created_by=people["manager"]
    )


@pytest.fixture
def shipment(people, institution):
    return receive(people["technician"], institution)


def register(actor, world, shipment_id=None):
    return specimen_services.register_specimen(
        actor=actor,
        data=registration(world),
        occurred_at=timezone.now() - timedelta(minutes=5),
        reason="Received from the collection site",
        incoming_shipment_id=shipment_id,
    )


def verify(actor, shipment, **kwargs):
    return services.record_verification(
        actor=actor,
        shipment_id=shipment.pk,
        expected_version=shipment.receipt.version,
        verified_at=kwargs.pop("verified_at", timezone.now() - timedelta(minutes=30)),
        **kwargs,
    )


def missing(actor, shipment, reference="DEMO-REF-3"):
    return services.record_discrepancy(
        expected_version=shipment.receipt.version,
        actor=actor,
        shipment_id=shipment.pk,
        kind="missing",
        sender_reference=reference,
        note="Listed on the manifest, not in the box",
    )


def text(response):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", response.text)))


def status(shipment):
    shipment.refresh_from_db()
    return shipment.status


# --- the journey through the pages ----------------------------------------------------------


def test_verify_record_a_missing_specimen_resolve_it_and_close_through_the_pages(
    client, people, world, shipment
):
    tech = people["technician"]
    client.force_login(tech)
    detail = reverse("distribution:incoming-shipment-detail", args=[shipment.pk])
    verify_url = reverse("distribution:incoming-shipment-verify", args=[shipment.pk])
    new_discrepancy = reverse("distribution:incoming-discrepancy-create", args=[shipment.pk])
    close_url = reverse("distribution:incoming-shipment-close", args=[shipment.pk])

    page = client.get(detail)
    body = text(page)
    assert "Before IN-" in body and "Record the verification first." in body
    for url in (verify_url, new_discrepancy):
        assert url in page.text
    # Close shipment is disabled with the reason beside it (ui-standards § 10), not posted.
    assert close_url not in page.text
    assert "Close shipment: Record the verification first." in body
    assert "Not verified yet" in body and "No discrepancies recorded" in body

    stamp = (timezone.localtime() - timedelta(minutes=20)).replace(microsecond=0)
    response = client.post(
        verify_url,
        {
            "expected_version": 1,
            "verified_at": stamp.isoformat(),
            "note": "Labels checked against manifest",
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    verification = IncomingVerification.objects.get()
    assert (verification.shipment, verification.receipt, verification.verified_by) == (
        shipment,
        shipment.receipt,
        tech,
    )
    assert verification.verified_at == stamp

    response = client.post(
        new_discrepancy,
        {
            "expected_version": 1,
            "kind": "missing",
            "sender_reference": "DEMO-REF-3",
            "note": "Not in the box",
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    discrepancy = IncomingDiscrepancy.objects.get()
    assert (discrepancy.sequence, discrepancy.kind, discrepancy.specimen) == (1, "missing", None)

    # The page says why Close shipment is unavailable; posting anyway is refused, naming the
    # unresolved discrepancy, and the shipment stays open.
    assert "Close shipment: Resolve 1 discrepancy first." in text(client.get(detail))
    assert close_url not in client.get(detail).text
    refused = client.post(close_url, follow=True)
    assert "Resolve 1 discrepancy first: Discrepancy 1 (Missing · DEMO-REF-3)." in text(refused)
    assert status(shipment) == "open"

    page = client.get(detail)
    body = text(page)
    assert verify_url not in page.text  # verified once per receipt
    resolve_url = reverse(
        "distribution:incoming-discrepancy-resolve", args=[shipment.pk, discrepancy.pk]
    )
    assert resolve_url in page.text and "Unresolved" in body
    assert "Labels checked against manifest" in body

    assert client.post(resolve_url, {"reason": ""}).status_code == 422
    response = client.post(resolve_url, {"reason": "The sender confirmed it was not sent"})
    assert response.status_code == 302, response.context["form"].errors
    ready = client.get(detail)
    assert "Ready to close" in text(ready) and close_url in ready.text
    assert "Close shipment:" not in text(ready)

    closed = client.post(close_url, follow=True)
    assert f"Closed {shipment.number}." in text(closed)
    assert status(shipment) == "closed"

    # Closed: nothing more is offered, Register specimen included (review of #169).
    page = client.get(detail)
    body = text(page)
    for url in (verify_url, new_discrepancy, close_url, resolve_url, "?incoming_shipment="):
        assert url not in page.text
    assert "No specimens registered from it" in body
    assert "The sender confirmed it was not sent" in body and "Resolved" in body

    titles = [title for _, title, _ in page.context["changes"]]
    assert titles == [
        "Incoming shipment recorded",
        "Verification recorded",
        "Discrepancy recorded",
        "Discrepancy resolved",
        "Incoming shipment closed",
    ]
    events = {e.action: e for e in events_for(shipment)}
    for action in (
        "distribution.incoming_verification_recorded",
        "distribution.incoming_discrepancy_recorded",
        "distribution.incoming_discrepancy_resolved",
        "distribution.incoming_shipment_closed",
    ):
        assert events[action].actor == tech
    resolved = events["distribution.incoming_discrepancy_resolved"]
    assert resolved.reason == "The sender confirmed it was not sent"
    closing = events["distribution.incoming_shipment_closed"]
    assert closing.before == {"status": "open"}
    assert closing.after == {
        "status": "closed",
        "specimens_registered": 0,
        "discrepancies_resolved": 1,
    }
    assert ("Status", "Open", "Closed") in history_changes(closing)
    recorded = events["distribution.incoming_discrepancy_recorded"]
    assert ("Kind", "", "Missing") in history_changes(recorded)
    assert ("Sender's specimen reference", "", "DEMO-REF-3") in history_changes(recorded)
    assert "Registered specimen" not in [label for label, _, _ in history_changes(recorded)]


def test_a_closed_shipment_refuses_the_action_pages(client, people, world, shipment):
    tech = people["technician"]
    verify(tech, shipment)
    discrepancy = missing(tech, shipment)
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Not sent"
    )
    services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    client.force_login(tech)
    response = client.post(
        reverse("distribution:incoming-discrepancy-create", args=[shipment.pk]),
        {"kind": "damaged", "sender_reference": "DEMO-REF-1", "note": "Cracked"},
    )
    assert response.status_code == 409
    assert "is closed. Nothing more can be recorded on it." in text(response)
    assert IncomingDiscrepancy.objects.count() == 1
    refused = client.post(
        reverse("distribution:incoming-shipment-close", args=[shipment.pk]), follow=True
    )
    assert "is closed. You can close it only while it is open." in text(refused)


def test_the_action_pages_say_when_the_verification_or_resolution_is_already_recorded(
    client, people, shipment
):
    """Review of #172 (M22, M23): the dialogs are blocked, not just refused by the service."""
    tech = people["technician"]
    verify(tech, shipment)
    discrepancy = missing(tech, shipment)
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Not sent"
    )
    client.force_login(tech)
    verify_url = reverse("distribution:incoming-shipment-verify", args=[shipment.pk])
    resolve_url = reverse(
        "distribution:incoming-discrepancy-resolve", args=[shipment.pk, discrepancy.pk]
    )
    for url, message in (
        (verify_url, f"The verification of {shipment.number} is already recorded."),
        (resolve_url, "Discrepancy 1 is already resolved."),
    ):
        page = client.get(url)
        assert message in text(page)
        assert all(field.disabled for field in page.context["form"].fields.values())
        posted = client.post(url, {"verified_at": timezone.now().isoformat(), "reason": "Again"})
        assert posted.status_code == 409 and message in text(posted)
    assert IncomingVerification.objects.count() == 1
    assert IncomingDiscrepancyResolution.objects.count() == 1


# --- close ----------------------------------------------------------------------------------


def test_closing_is_refused_without_a_recorded_verification(people, shipment):
    tech = people["technician"]
    with pytest.raises(ValidationError) as exc:
        services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    assert exc.value.code == "not_ready"
    assert "Record the verification first." in exc.value.messages[0]
    assert status(shipment) == "open"
    assert not events_for(shipment).filter(action="distribution.incoming_shipment_closed")

    verify(tech, shipment)
    services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    assert status(shipment) == "closed"


def test_closing_is_refused_while_any_discrepancy_is_unresolved(people, world, shipment):
    tech = people["technician"]
    verify(tech, shipment)
    specimen = register(tech, world, shipment.pk)
    first = missing(tech, shipment)
    second = services.record_discrepancy(
        expected_version=shipment.receipt.version,
        actor=tech,
        shipment_id=shipment.pk,
        kind="mismatch",
        specimen=specimen,
        note="Label reads a different collection date",
    )
    with pytest.raises(ValidationError) as exc:
        services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    assert (
        "Resolve 2 discrepancies first: Discrepancy 1 (Missing · DEMO-REF-3), "
        f"Discrepancy 2 (Does not match the manifest · {specimen.accession})."
    ) in exc.value.messages[0]
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=first.pk, reason="Not sent"
    )
    with pytest.raises(ValidationError, match="Resolve 1 discrepancy first: Discrepancy 2"):
        services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=second.pk, reason="Relabelled"
    )
    services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    assert status(shipment) == "closed"
    closing = events_for(shipment).get(action="distribution.incoming_shipment_closed")
    assert closing.after["specimens_registered"] == 1


def test_a_refusal_names_five_discrepancies_and_counts_the_rest(people, shipment):
    tech = people["technician"]
    verify(tech, shipment)
    for n in range(1, 8):
        missing(tech, shipment, reference=f"DEMO-REF-{n}")
    blockers = services.close_blockers(shipment)
    assert blockers == [
        "Resolve 7 discrepancies first: "
        + ", ".join(f"Discrepancy {n} (Missing · DEMO-REF-{n})" for n in range(1, 6))
        + " and 2 more."
    ]


def test_nothing_more_is_recorded_on_a_closed_shipment(people, world, shipment):
    tech = people["technician"]
    verify(tech, shipment)
    discrepancy = missing(tech, shipment)
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Not sent"
    )
    services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk)
    calls = (
        lambda: missing(tech, shipment, reference="DEMO-REF-9"),
        lambda: services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk),
    )
    for call in calls:
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "invalid_transition"
    other = receive(tech, shipment.receipt.institution, reference="DEMO-MANIFEST-04")
    late = missing(tech, other)
    IncomingShipment.objects.filter(pk=other.pk).update(status="closed")
    for call in (
        lambda: verify(tech, other),
        lambda: services.resolve_discrepancy(
            actor=tech, shipment_id=other.pk, discrepancy_id=late.pk, reason="Not sent"
        ),
    ):
        with pytest.raises(ValidationError) as exc:
            call()
        assert exc.value.code == "invalid_transition"


# --- verification ---------------------------------------------------------------------------


def test_the_current_receipt_is_verified_once_and_not_before_it_arrived(people, shipment):
    tech = people["technician"]
    with pytest.raises(ValidationError, match="cannot be earlier than"):
        verify(tech, shipment, verified_at=shipment.receipt.received_at - timedelta(minutes=1))
    with pytest.raises(ValidationError, match="cannot be in the future"):
        verify(tech, shipment, verified_at=timezone.now() + timedelta(minutes=5))
    verify(tech, shipment, note="Containers and labels checked")
    with pytest.raises(ValidationError) as exc:
        verify(tech, shipment)
    assert exc.value.code == "invalid_transition"
    assert IncomingVerification.objects.count() == 1
    assert services.current_verification(shipment).note == "Containers and labels checked"
    with pytest.raises(IntegrityError), transaction.atomic():
        IncomingVerification.objects.create(
            shipment=shipment,
            receipt=shipment.receipt,
            verified_at=timezone.now(),
            verified_by=tech,
        )


# --- discrepancies --------------------------------------------------------------------------


def test_a_discrepancy_needs_a_kind_and_a_sender_reference_or_registered_specimen(
    people, world, institution, shipment
):
    tech = people["technician"]
    other = receive(tech, institution, reference="DEMO-MANIFEST-04")
    elsewhere = register(tech, world, other.pk)
    unlinked = register(tech, world)
    ours = register(tech, world, shipment.pk)

    def record(**kwargs):
        return services.record_discrepancy(
            expected_version=shipment.receipt.version,
            actor=tech,
            shipment_id=shipment.pk,
            **{"note": "Differs", **kwargs},
        )

    with pytest.raises(ValidationError) as exc:
        record(kind="", sender_reference="DEMO-REF-1")
    assert exc.value.message_dict == {"kind": ["Choose the kind of discrepancy."]}
    with pytest.raises(ValidationError) as exc:
        record(kind="missing")
    assert exc.value.code == "no_subject"
    for specimen in (elsewhere, unlinked):
        with pytest.raises(ValidationError) as exc:
            record(kind="not_on_manifest", specimen=specimen)
        assert exc.value.message_dict == {
            "specimen": [f"Choose a specimen registered from {shipment.number}."]
        }
    with pytest.raises(ValidationError) as exc:
        record(kind="damaged", sender_reference="DEMO-REF-1", note="  ")
    assert "note" in exc.value.message_dict
    assert not IncomingDiscrepancy.objects.exists()

    by_reference = record(kind="missing", sender_reference="DEMO-REF-1")
    by_specimen = record(kind="not_on_manifest", specimen=ours.pk)
    both = record(kind="mismatch", sender_reference="DEMO-REF-2", specimen=ours)
    assert [d.sequence for d in (by_reference, by_specimen, both)] == [1, 2, 3]
    assert services.discrepancy_subject(both) == f"DEMO-REF-2 · {ours.accession}"

    # The database refuses a discrepancy with neither, or an unknown kind.
    for fields in ({"kind": "missing"}, {"kind": "lost", "sender_reference": "DEMO-REF-4"}):
        with pytest.raises(IntegrityError), transaction.atomic():
            IncomingDiscrepancy.objects.create(
                shipment=shipment,
                receipt=shipment.receipt,
                sequence=9,
                note="Direct write",
                recorded_by=tech,
                **fields,
            )


def test_the_discrepancy_form_offers_only_this_shipments_specimens(
    client, people, world, institution, shipment
):
    tech = people["technician"]
    ours = register(tech, world, shipment.pk)
    theirs = register(tech, world, receive(tech, institution, reference="DEMO-MANIFEST-05").pk)
    client.force_login(tech)
    url = reverse("distribution:incoming-discrepancy-create", args=[shipment.pk])
    form = client.get(url).context["form"]
    assert list(form.fields["specimen"].queryset) == [ours]
    response = client.post(
        url, {"expected_version": 1, "kind": "not_on_manifest", "specimen": theirs.pk, "note": "x"}
    )
    assert response.status_code == 422
    assert "specimen" in response.context["form"].errors
    response = client.post(
        url, {"expected_version": 1, "kind": "missing", "note": "Not in the box"}
    )
    assert response.status_code == 422
    assert (
        "Enter the sender's specimen reference or choose the registered specimen."
        in response.context["form"].non_field_errors()
    )
    response = client.post(
        url, {"expected_version": 1, "kind": "damaged", "specimen": ours.pk, "note": "Cracked cap"}
    )
    assert response.status_code == 302
    assert IncomingDiscrepancy.objects.get().specimen == ours


def test_recording_a_discrepancy_changes_no_specimen_status_or_hold(people, world, shipment):
    tech = people["technician"]
    specimen = register(tech, world, shipment.pk)
    before = (
        Specimen.objects.filter(pk=specimen.pk).values().get(),
        Hold.objects.count(),
        CustodyEvent.objects.count(),
    )
    for kind in ("damaged", "thawed", "mismatch", "other"):
        services.record_discrepancy(
            expected_version=shipment.receipt.version,
            actor=tech,
            shipment_id=shipment.pk,
            kind=kind,
            specimen=specimen,
            note="Seen",
        )
    discrepancy = IncomingDiscrepancy.objects.first()
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Recorded"
    )
    after = (
        Specimen.objects.filter(pk=specimen.pk).values().get(),
        Hold.objects.count(),
        CustodyEvent.objects.count(),
    )
    assert after == before


def test_a_resolution_needs_a_reason_and_is_recorded_once(people, shipment):
    tech = people["technician"]
    discrepancy = missing(tech, shipment)
    with pytest.raises(ValidationError) as exc:
        services.resolve_discrepancy(
            actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason=" "
        )
    assert exc.value.message_dict == {"reason": ["Enter the reason."]}
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Not sent"
    )
    with pytest.raises(ValidationError) as exc:
        services.resolve_discrepancy(
            actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Again"
        )
    assert exc.value.code == "invalid_transition"
    assert IncomingDiscrepancyResolution.objects.get().reason == "Not sent"
    with pytest.raises(IntegrityError), transaction.atomic():
        IncomingDiscrepancyResolution.objects.create(
            discrepancy=missing(tech, shipment, "DEMO-REF-4"), reason="", resolved_by=tech
        )


def test_a_discrepancy_of_another_shipment_is_not_found(client, people, institution, shipment):
    tech = people["technician"]
    other = receive(tech, institution, reference="DEMO-MANIFEST-04")
    discrepancy = missing(tech, other)
    with pytest.raises(IncomingDiscrepancy.DoesNotExist):
        services.resolve_discrepancy(
            actor=tech, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="Not sent"
        )
    client.force_login(tech)
    url = reverse("distribution:incoming-discrepancy-resolve", args=[shipment.pk, discrepancy.pk])
    assert client.get(url).status_code == 404


# --- permissions ----------------------------------------------------------------------------


def test_viewers_are_refused_server_side(client, people, world, shipment):
    tech, viewer = people["technician"], people["viewer"]
    discrepancy = missing(tech, shipment)
    calls = (
        lambda: verify(viewer, shipment),
        lambda: missing(viewer, shipment, "DEMO-REF-5"),
        lambda: services.resolve_discrepancy(
            actor=viewer, shipment_id=shipment.pk, discrepancy_id=discrepancy.pk, reason="x"
        ),
        lambda: services.close_incoming_shipment(actor=viewer, shipment_id=shipment.pk),
    )
    for call in calls:
        with pytest.raises(PermissionDenied):
            call()
    client.force_login(viewer)
    urls = (
        reverse("distribution:incoming-shipment-verify", args=[shipment.pk]),
        reverse("distribution:incoming-discrepancy-create", args=[shipment.pk]),
        reverse("distribution:incoming-discrepancy-resolve", args=[shipment.pk, discrepancy.pk]),
    )
    for url in urls:
        assert client.get(url).status_code == 403
        assert client.post(url, {"reason": "x", "kind": "missing", "note": "x"}).status_code == 403
    close_url = reverse("distribution:incoming-shipment-close", args=[shipment.pk])
    assert client.post(close_url).status_code == 403
    assert status(shipment) == "open"
    assert IncomingDiscrepancy.objects.count() == 1
    assert not IncomingVerification.objects.exists()
    assert not IncomingDiscrepancyResolution.objects.exists()

    page = client.get(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    assert page.status_code == 200
    for url in (*urls, close_url):
        assert url not in page.text
    body = text(page)
    assert "Unresolved" in body and "Not verified" in body
    assert page.context["verify_url"] is page.context["close_url"] is None
    # The Open notice is for everyone who reads the page (review of #172, M31), while the
    # disabled Close shipment and its reason are not shown to a role that can never close.
    assert f"Before {shipment.number} can close:" in body
    assert "Record the verification first." in body
    assert "Close shipment:" not in body and 'id="close-why"' not in page.text


# --- review notes from #169 -----------------------------------------------------------------


def test_a_specimen_arrives_in_at_most_one_shipment(people, world, institution, shipment):
    tech = people["technician"]
    specimen = register(tech, world, shipment.pk)
    other = receive(tech, institution, reference="DEMO-MANIFEST-06")
    with pytest.raises(IntegrityError), transaction.atomic():
        IncomingShipmentSpecimen.objects.create(shipment=other, specimen=specimen, linked_by=tech)
    assert IncomingShipmentSpecimen.objects.filter(specimen=specimen).count() == 1


def test_an_open_shipment_beyond_the_listed_ones_is_refused_neutrally(
    client, people, world, institution, shipment, monkeypatch
):
    newer = receive(people["technician"], institution, reference="DEMO-MANIFEST-07")
    monkeypatch.setattr(services, "OPEN_CHOICES", 1)
    client.force_login(people["technician"])
    create = reverse("specimens:specimen-create")
    form = client.get(create).context["form"]
    assert [value for value, _ in form.fields["incoming_shipment"].choices] == ["", str(newer.pk)]
    stamp = (timezone.now() - timedelta(minutes=30)).isoformat()
    response = client.post(
        create,
        {
            "specimen_type": world.plasma.pk,
            "container_type": world.cryovial.pk,
            "quantity": "1.50",
            "unit": world.ml.pk,
            "collected_at": (timezone.now() - timedelta(hours=2)).isoformat(),
            "occurred_at": stamp,
            "baseline_unknown": "on",
            "custodian": people["technician"].pk,
            "reason": "Received for storage",
            "incoming_shipment": shipment.pk,  # open, but older than the one listed
        },
    )
    assert response.status_code != 302
    assert response.context["form"].errors["incoming_shipment"] == [
        "Choose one of the open incoming shipments listed."
    ]
    assert not Specimen.objects.exists()


# --- close racing a link (the shipment row lock) --------------------------------------------


class HoldFirst:
    """Hold the thread named "first" in incoming_services.record_event until released."""

    def __init__(self, monkeypatch):
        self.reached, self.release = threading.Event(), threading.Event()
        real = services.record_event

        def held(**kwargs):
            event = real(**kwargs)
            if threading.current_thread().name == "first" and not self.reached.is_set():
                self.reached.set()
                assert self.release.wait(15)
            return event

        monkeypatch.setattr(services, "record_event", held)


@pytest.mark.django_db(transaction=True)
def test_a_close_waits_for_a_registration_linking_to_the_shipment_and_counts_it(
    people, world, shipment, monkeypatch
):
    tech = people["technician"]
    verify(tech, shipment)
    hold = HoldFirst(monkeypatch)
    linked, closed = race(
        hold,
        lambda: register(tech, world, shipment.pk),
        lambda: services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk),
    )
    assert isinstance(linked, Specimen), linked
    assert isinstance(closed, IncomingShipment), closed
    assert status(shipment) == "closed"
    closing = events_for(shipment).get(action="distribution.incoming_shipment_closed")
    assert closing.after["specimens_registered"] == 1


@pytest.mark.django_db(transaction=True)
def test_a_registration_waits_for_a_close_and_then_finds_the_shipment_closed(
    people, world, shipment, monkeypatch
):
    tech = people["technician"]
    verify(tech, shipment)
    hold = HoldFirst(monkeypatch)
    closed, linked = race(
        hold,
        lambda: services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk),
        lambda: register(tech, world, shipment.pk),
    )
    assert isinstance(closed, IncomingShipment), closed
    assert isinstance(linked, ValidationError), linked
    assert "is closed" in " ".join(linked.messages)
    assert not Specimen.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_close_waits_for_a_discrepancy_being_recorded_and_is_then_refused(
    people, shipment, monkeypatch
):
    tech = people["technician"]
    verify(tech, shipment)
    hold = HoldFirst(monkeypatch)
    recorded, closed = race(
        hold,
        lambda: missing(tech, shipment),
        lambda: services.close_incoming_shipment(actor=tech, shipment_id=shipment.pk),
    )
    assert isinstance(recorded, IncomingDiscrepancy), recorded
    assert isinstance(closed, ValidationError), closed
    assert "Resolve 1 discrepancy first: Discrepancy 1" in closed.messages[0]
    assert status(shipment) == "open"
