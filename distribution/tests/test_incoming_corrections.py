"""Correct an incoming receipt by version and print its verification report (8.2 part 4)."""

import threading
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.audit import events_for
from distribution import incoming_documents as documents
from distribution import incoming_services as services
from distribution.incoming_models import (
    IncomingReceipt,
    IncomingReceiptAttachment,
    IncomingShipment,
    IncomingVerification,
)
from distribution.incoming_views import history_changes
from distribution.models import Institution, OutputRecord
from specimens.tests.test_concurrency import race

from .helpers import fast_password_hashing  # noqa: F401
from .test_incoming_verification import missing, receive, register, status, text, verify

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4\n% synthetic manifest\n"


@pytest.fixture
def institution(people):
    return Institution.objects.create(
        code="DEMO-SITE", name="Synthetic collection site", created_by=people["manager"]
    )


@pytest.fixture
def shipment(people, institution):
    return receive(people["technician"], institution)


def facts(receipt, **changes):
    """The receipt's facts as the correction form would post them, with `changes` applied."""
    values = {name: getattr(receipt, name) for name in services.RECEIPT_FIELDS}
    values["institution"] = receipt.institution
    values.update(changes)
    return values


def correct(actor, shipment, *, expected_version=None, reason="The sender's manifest was revised",
            attachments=(), **changes):  # fmt: skip
    shipment.refresh_from_db()
    receipt = shipment.receipt
    return services.correct_incoming_receipt(
        actor=actor,
        shipment_id=shipment.pk,
        expected_version=receipt.version if expected_version is None else expected_version,
        reason=reason,
        attachments=attachments,
        **facts(receipt, **changes),
    )


def close(actor, shipment):
    return services.close_incoming_shipment(actor=actor, shipment_id=shipment.pk)


def closed_shipment(people, world, shipment):
    """Received, one specimen registered from it, verified, a missing one resolved, closed."""
    tech = people["technician"]
    specimen = register(tech, world, shipment.pk)
    verify(tech, shipment)
    discrepancy = missing(tech, shipment)
    services.resolve_discrepancy(
        actor=tech,
        shipment_id=shipment.pk,
        discrepancy_id=discrepancy.pk,
        reason="The sender confirmed it was not sent",
    )
    close(tech, shipment)
    return specimen


# --- corrections by version -----------------------------------------------------------------


def test_a_correction_adds_a_version_and_keeps_the_earlier_one_with_its_verification(
    people, shipment
):
    tech, manager = people["technician"], people["manager"]
    first = shipment.receipt
    verification = verify(tech, shipment)

    corrected = correct(manager, shipment, specimens_received=3, reason="Recount: three tubes")

    receipt = corrected.receipt
    assert (receipt.version, receipt.supersedes, receipt.reason) == (
        2,
        first,
        "Recount: three tubes",
    )
    assert receipt.specimens_received == 3 and receipt.recorded_by == manager
    first.refresh_from_db()
    assert first.version == 1 and first.specimens_received == 2  # kept as it was
    assert services.receipt_versions(corrected) == [receipt, first]
    # The earlier verification stays with the earlier version; the corrected one is unverified.
    assert IncomingVerification.objects.get() == verification
    assert verification.receipt == first
    assert services.current_verification(corrected) is None
    assert status(shipment) == "open"

    event = events_for(shipment).get(action="distribution.incoming_receipt_corrected")
    assert event.actor == manager and event.reason == "Recount: three tubes"
    assert event.before == {"receipt_version": 1, "specimens_received": 2}
    assert event.after == {
        "receipt_version": 2,
        "specimens_received": 3,
        "verification": "needs_verifying",
    }
    assert history_changes(event) == [
        ("Receipt version", "1", "2"),
        ("Specimens received", "2", "3"),
        ("Verification", "", "To verify again"),
    ]


def test_a_correction_to_a_verified_count_reopens_a_closed_shipment_until_verified_again(
    people, world, shipment
):
    tech, manager = people["technician"], people["manager"]
    closed_shipment(people, world, shipment)
    assert documents.report_context(actor=tech, shipment_id=shipment.pk)

    corrected = correct(
        manager, shipment, specimens_received=1, reason="One tube was counted twice"
    )

    assert status(shipment) == "open"
    event = events_for(shipment).get(action="distribution.incoming_receipt_corrected")
    assert (event.before["status"], event.after["status"]) == ("closed", "open")
    # Closing and the report are refused until the corrected version is verified.
    with pytest.raises(ValidationError) as refused:
        close(tech, shipment)
    assert "Record the verification first." in refused.value.messages[0]
    with pytest.raises(ValidationError) as withheld:
        documents.report_context(actor=tech, shipment_id=shipment.pk)
    assert withheld.value.code == "not_ready"
    assert status(shipment) == "open"

    # A new discrepancy on the corrected version must be resolved too.
    verify(tech, corrected)
    later = missing(tech, corrected, reference="DEMO-REF-4")
    with pytest.raises(ValidationError):
        close(tech, shipment)
    services.resolve_discrepancy(
        actor=tech, shipment_id=shipment.pk, discrepancy_id=later.pk, reason="Not sent either"
    )
    close(tech, shipment)
    context = documents.report_context(actor=tech, shipment_id=shipment.pk)
    assert context["receipt"].version == 2 and context["verified_version"] == 2


def test_a_correction_changing_nothing_verified_carries_the_verification_and_stays_closed(
    people, world, shipment
):
    tech, manager = people["technician"], people["manager"]
    closed_shipment(people, world, shipment)
    original = services.current_verification(shipment)

    correct(manager, shipment, courier="Example Courier", reason="Courier left out")

    shipment.refresh_from_db()
    assert status(shipment) == "closed" and shipment.receipt.version == 2
    carried = services.current_verification(shipment)
    assert carried.receipt == shipment.receipt and carried.carried_from == original
    assert (carried.verified_at, carried.verified_by) == (original.verified_at, tech)
    event = events_for(shipment).get(action="distribution.incoming_receipt_corrected")
    assert event.after["verification"] == "carried" and "status" not in event.after
    context = documents.report_context(actor=tech, shipment_id=shipment.pk)
    assert context["verified_version"] == 1  # verified on version 1, carried to version 2
    assert (
        "later corrections changed nothing that was verified"
        in documents.report_html(actor=tech, shipment_id=shipment.pk)[1]
    )


@pytest.mark.parametrize(
    "change",
    [
        {"packages_received": 0},
        {"specimens_expected": 4},
        {"sender_reference": "DEMO-MANIFEST-03-REV"},
    ],
)
def test_each_verified_fact_leaves_the_corrected_version_unverified(people, shipment, change):
    verify(people["technician"], shipment)
    corrected = correct(people["manager"], shipment, **change)
    assert services.current_verification(corrected) is None


def test_another_sender_or_a_new_file_leaves_the_corrected_version_unverified(
    people, institution, shipment
):
    tech, manager = people["technician"], people["manager"]
    other = Institution.objects.create(
        code="DEMO-SITE-2", name="Second synthetic site", created_by=manager
    )
    verify(tech, shipment)
    moved = correct(manager, shipment, institution=other, reason="Sent by the second site")
    assert services.current_verification(moved) is None
    assert moved.receipt.institution == other

    verify(tech, moved)
    manifest = SimpleUploadedFile("revised-manifest.pdf", PDF, "application/pdf")
    filed = correct(manager, shipment, attachments=[manifest], reason="Revised manifest")
    assert services.current_verification(filed) is None
    # Files already attached stay attached to the corrected version.
    names = IncomingReceiptAttachment.objects.filter(receipt=filed.receipt).values_list(
        "attachment__name", flat=True
    )
    assert list(names) == ["revised-manifest.pdf"]
    later = correct(manager, shipment, courier="Example Courier", reason="Courier left out")
    assert IncomingReceiptAttachment.objects.filter(receipt=later.receipt).count() == 1


def test_moving_the_arrival_after_the_verification_needs_verifying_again(people, shipment):
    tech = people["technician"]
    verification = verify(tech, shipment, verified_at=timezone.now() - timedelta(minutes=90))
    corrected = correct(
        people["manager"], shipment, received_at=verification.verified_at + timedelta(minutes=5)
    )
    assert services.current_verification(corrected) is None


def test_only_managers_correct_a_receipt(client, people, shipment):
    url = reverse("distribution:incoming-receipt-correct", args=[shipment.pk])
    for role in ("technician", "viewer", "nobody"):
        with pytest.raises(PermissionDenied):
            correct(people[role], shipment)
        client.force_login(people[role])
        assert client.get(url).status_code in (302, 403)
        assert client.post(url, {"reason": "x"}).status_code in (302, 403)
    assert IncomingReceipt.objects.count() == 1
    detail = reverse("distribution:incoming-shipment-detail", args=[shipment.pk])
    client.force_login(people["technician"])
    assert url not in client.get(detail).text
    client.force_login(people["manager"])
    assert url in client.get(detail).text
    corrected = correct(people["admin"], shipment, courier="Example Courier")
    assert corrected.receipt.version == 2


def test_a_correction_needs_a_reason_a_change_and_the_current_version(people, shipment):
    manager = people["manager"]
    with pytest.raises(ValidationError) as exc:
        correct(manager, shipment, courier="Example Courier", reason=" ")
    assert "reason" in exc.value.message_dict
    with pytest.raises(ValidationError) as exc:
        correct(manager, shipment)
    assert exc.value.messages == ["Nothing to save: no value changed."]
    correct(manager, shipment, courier="Example Courier")
    with pytest.raises(ValidationError) as exc:
        correct(manager, shipment, expected_version=1, courier="Another Courier")
    assert exc.value.code == "stale_revision" and "now version 2" in exc.value.messages[0]
    with pytest.raises(ValidationError) as exc:
        correct(manager, shipment, specimens_received=-1)
    assert "specimens_received" in exc.value.message_dict
    assert IncomingReceipt.objects.count() == 2


def test_the_database_keeps_one_line_of_versions(people, shipment):
    first = shipment.receipt
    corrected = correct(people["manager"], shipment, courier="Example Courier")
    second = corrected.receipt
    fork = IncomingReceipt(
        **{name: getattr(second, name) for name in services.RECEIPT_FIELDS},
        institution=second.institution,
        recorded_by=people["manager"],
        version=2,
        supersedes=first,  # already superseded by version 2
        reason="A second correction of version 1",
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        fork.save()
    fork.supersedes, fork.reason = None, "A second version 1 cannot have a reason"
    with pytest.raises(IntegrityError), transaction.atomic():
        fork.save()
    with pytest.raises(Exception, match="cannot be updated"), transaction.atomic():  # noqa: PT011
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE distribution_incomingreceipt SET specimens_received = 9 WHERE id = %s",
                [first.pk],
            )


def test_the_correction_page_prefills_the_receipt_and_saves_a_version(client, people, shipment):
    client.force_login(people["manager"])
    url = reverse("distribution:incoming-receipt-correct", args=[shipment.pk])
    page = client.get(url)
    form = page.context["form"]
    assert form.initial["specimens_received"] == 2 and form.initial["expected_revision"] == 1
    assert form.initial["institution"] == shipment.receipt.institution_id
    data = {
        name: form.initial[name]
        for name in form.fields
        if name not in ("attachments", "reason") and form.initial.get(name) is not None
    }
    data["received_at"] = timezone.localtime(shipment.receipt.received_at).isoformat()
    data["specimens_received"] = 3
    assert client.post(url, {**data, "reason": ""}).status_code == 422
    response = client.post(url, {**data, "reason": "Recount: three tubes"}, follow=True)
    assert response.redirect_chain, response.context["form"].errors
    body = text(response)
    assert f"Corrected the receipt of {shipment.number} (version 2)." in body
    assert "Receipt versions" in body and "Recount: three tubes" in body
    titles = [title for _, title, _ in response.context["changes"]]
    assert titles[-1] == "Receipt corrected"

    # A second manager's form, opened on version 1, is refused and then carries version 2.
    stale = client.post(url, {**data, "specimens_received": 1, "reason": "Recount again"})
    assert "was corrected since you opened it" in text(stale)
    assert stale.context["form"].data["expected_revision"] == 2
    assert IncomingReceipt.objects.count() == 2


# --- concurrent corrections -----------------------------------------------------------------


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
def test_two_managers_correcting_the_same_version_one_waits_and_is_refused(
    people, institution, monkeypatch
):
    shipment = receive(people["technician"], institution)
    hold = HoldFirst(monkeypatch)
    first, second = race(
        hold,
        lambda: correct(people["manager"], shipment, expected_version=1, specimens_received=3),
        lambda: correct(people["admin"], shipment, expected_version=1, specimens_received=1),
    )
    assert isinstance(first, IncomingShipment), first
    assert isinstance(second, ValidationError), second
    assert second.code == "stale_revision"
    shipment.refresh_from_db()
    assert shipment.receipt.version == 2 and shipment.receipt.specimens_received == 3
    assert IncomingReceipt.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_a_close_waits_for_a_correction_and_is_then_refused(people, institution, monkeypatch):
    tech = people["technician"]
    shipment = receive(tech, institution)
    verify(tech, shipment)
    hold = HoldFirst(monkeypatch)
    corrected, closed = race(
        hold,
        lambda: correct(people["manager"], shipment, specimens_expected=4),
        lambda: close(tech, shipment),
    )
    assert isinstance(corrected, IncomingShipment), corrected
    assert isinstance(closed, ValidationError), closed
    assert "Record the verification first." in closed.messages[0]
    assert status(shipment) == "open"


# --- the verification report ----------------------------------------------------------------


def test_the_report_states_the_receipt_verification_and_discrepancies_without_participants(
    people, world, shipment
):
    tech = people["technician"]
    specimen = closed_shipment(people, world, shipment)
    _, html = documents.report_html(actor=people["viewer"], shipment_id=shipment.pk)
    receipt = shipment.receipt
    for expected in (
        f"Shipment verification report {shipment.number}",
        "Synthetic collection site",
        receipt.sender_reference,
        "Example Receiver",
        timezone.localtime(receipt.received_at).isoformat(sep=" "),
        "Packages",
        "Specimens",
        "As expected",
        "Verified by",
        tech.get_full_name() or tech.get_username(),
        "Discrepancies and resolutions (1)",
        "Missing",
        "DEMO-REF-3",
        "The sender confirmed it was not sent",
        "Participant fields are omitted",
    ):
        assert expected in html, expected
    assert world.participant.code not in html
    assert "Specimens registered into the repository from this shipment" in html
    assert specimen.participant_id == world.participant.pk  # a coded participant, left out


def test_printing_the_report_is_audited_and_nothing_is_sent(client, people, world, shipment):
    closed_shipment(people, world, shipment)
    client.force_login(people["viewer"])
    response = client.get(reverse("distribution:incoming-shipment-report", args=[shipment.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert f"verification-report-{shipment.number}-v1.pdf" in response["Content-Disposition"]
    record = OutputRecord.objects.get(kind=OutputRecord.Kind.VERIFICATION)
    assert record.actor == people["viewer"] and record.count == 1
    assert record.details["incoming_shipment"] == shipment.number
    event = events_for(shipment).get(action="distribution.incoming_report_generated")
    assert event.actor == people["viewer"] and event.after["receipt_version"] == 1
    assert ("Receipt version", "", "1") in history_changes(event)
    from django.core import mail

    assert not mail.outbox


def test_the_report_is_refused_while_the_shipment_is_open(client, people, shipment):
    tech = people["technician"]
    client.force_login(tech)
    detail = reverse("distribution:incoming-shipment-detail", args=[shipment.pk])
    url = reverse("distribution:incoming-shipment-report", args=[shipment.pk])
    page = client.get(detail)
    assert url not in page.text  # disabled, with the reason beside it
    assert f"Print report: Close {shipment.number} first." in text(page)
    refused = client.get(url, follow=True)
    assert "is not available yet" in text(refused)
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.VERIFICATION).exists()
    assert not events_for(shipment).filter(action="distribution.incoming_report_generated")
    with pytest.raises(PermissionDenied):
        documents.report_context(actor=people["nobody"], shipment_id=shipment.pk)


@pytest.mark.django_db(transaction=True)
def test_correction_blocks_pending_verification_but_allows_registration(
    people, world, institution, monkeypatch
):
    tech = people["technician"]
    shipment = receive(tech, institution)
    hold = HoldFirst(monkeypatch)
    corrected, verified = race(
        hold,
        lambda: correct(people["manager"], shipment, specimens_expected=4),
        lambda: verify(tech, shipment),
    )
    assert isinstance(corrected, IncomingShipment), corrected
    assert isinstance(verified, ValidationError) and verified.code == "stale_revision", verified
    shipment.refresh_from_db()
    assert shipment.receipt.version == 2
    assert not IncomingVerification.objects.exists()
    assert verify(tech, shipment).receipt == shipment.receipt

    hold = HoldFirst(monkeypatch)
    corrected, linked = race(
        hold,
        lambda: correct(people["manager"], shipment, courier="Example Courier"),
        lambda: register(tech, world, shipment.pk),
    )
    assert isinstance(corrected, IncomingShipment), corrected
    assert not isinstance(linked, Exception), linked
    assert shipment.specimen_links.count() == 1


@pytest.mark.parametrize("verification", [True, False])
def test_a_form_opened_before_a_correction_cannot_attest_the_new_facts(
    client, people, shipment, verification
):
    client.force_login(people["technician"])
    route = "incoming-shipment-verify" if verification else "incoming-discrepancy-create"
    url = reverse(f"distribution:{route}", args=[shipment.pk])
    form = client.get(url).context["form"]
    data = {field.name: field.value() for field in form.hidden_fields()}
    assert data["expected_version"] == 1
    data["note"] = "Checked the first manifest"
    if verification:
        data["verified_at"] = timezone.now().isoformat()
    else:
        data.update(kind="missing", sender_reference="SYNTHETIC-X")
    updated = correct(people["manager"], shipment, specimens_expected=4)
    response = client.post(url, data)
    assert response.status_code == 422
    assert "receipt changed to version 2" in text(response)
    assert not updated.verifications.exists() and not updated.discrepancies.exists()


def test_previous_release_can_record_a_first_receipt(people, shipment):
    from django.db.migrations.executor import MigrationExecutor

    state = MigrationExecutor(connection).loader.project_state(
        [("distribution", "0006_incoming_verification")]
    )
    previous = state.apps.get_model("distribution", "IncomingReceipt")
    fields = {
        field.attname: getattr(shipment.receipt, field.attname)
        for field in previous._meta.concrete_fields
        if not field.primary_key
    }
    prior = previous.objects.create(**fields)
    receipt = IncomingReceipt.objects.get(pk=prior.pk)
    assert (receipt.version, receipt.reason, receipt.supersedes_id) == (1, "", None)


@pytest.mark.django_db(transaction=True)
def test_report_snapshot_excludes_discrepancies_of_a_concurrent_correction(
    people, shipment, monkeypatch
):
    tech = people["technician"]
    verify(tech, shipment)
    close(tech, shipment)
    hold = HoldFirst(monkeypatch)
    real = services.report_blocker

    def checked(shipped):
        value = real(shipped)
        hold.reached.set()
        assert hold.release.wait(15)
        return value

    def change():
        updated = correct(people["manager"], shipment, specimens_expected=4)
        missing(tech, updated)
        return updated

    monkeypatch.setattr(services, "report_blocker", checked)
    before, after = race(
        hold, lambda: documents.report_context(actor=tech, shipment_id=shipment.pk), change
    )
    assert before["receipt"].version == 1 and before["discrepancies"] == []
    assert after.receipt.version == 2 and after.discrepancies.count() == 1


def test_correction_during_rendering_withholds_the_pdf_and_output_record(
    people, shipment, monkeypatch
):
    tech = people["technician"]
    verify(tech, shipment)
    close(tech, shipment)

    def concurrent_correction(html):
        assert "No discrepancies were recorded." in html
        correct(people["manager"], shipment, specimens_expected=4)
        return b"%PDF"

    monkeypatch.setattr(documents, "_pdf", concurrent_correction)
    with pytest.raises(ValidationError, match="receipt changed"):
        documents.render_verification_report(actor=tech, shipment_id=shipment.pk)
    assert not OutputRecord.objects.filter(kind=OutputRecord.Kind.VERIFICATION).exists()
    assert not events_for(shipment).filter(action="distribution.incoming_report_generated").exists()
