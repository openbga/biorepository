"""Collection-site receipts using synthetic shipment facts and files."""

import csv
import io
import re
from datetime import UTC, datetime
from html import unescape
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.attachments import MAX_ATTACHMENT_BYTES
from core.audit import events_for
from core.models import Attachment
from distribution import incoming_services
from distribution.incoming_models import (
    IncomingReceipt,
    IncomingReceiptAttachment,
    IncomingShipment,
)
from distribution.incoming_views import history_changes
from distribution.models import Institution, OutputRecord

from .helpers import fast_password_hashing  # noqa: F401

pytestmark = pytest.mark.django_db

REGISTER = "/distribution/incoming-shipments/"
CREATE = f"{REGISTER}new/"
EXPORT = f"{REGISTER}export/"


def test_viewer_can_read_and_export_but_cannot_create(client, people):
    client.force_login(people["viewer"])
    register = client.get(REGISTER)
    assert register.status_code == 200
    assert f'href="{CREATE}"' not in register.text
    assert client.get(EXPORT).status_code == 200
    assert client.get(CREATE).status_code == 403
    assert client.post(CREATE, {}).status_code == 403


def test_register_exports_its_columns(client, people):
    client.force_login(people["technician"])
    response = client.get(EXPORT)
    assert response.status_code == 200
    assert list(csv.reader(io.StringIO(response.text))) == [
        [
            "Incoming shipment",
            "Status",
            "Sending institution",
            "Sender's reference",
            "Received at",
            "Tracking number",
            "Packages expected",
            "Packages received",
            "Specimens expected",
            "Specimens received",
        ]
    ]


@pytest.fixture
def institution(people):
    return Institution.objects.create(
        code="DEMO-SITE", name="Synthetic collection site", created_by=people["manager"]
    )


@pytest.fixture
def facts(institution):
    return {
        "institution": str(institution.pk),
        "sender_reference": "DEMO-MANIFEST-01",
        "received_by_name": "Example Receiver",
        "received_at": "2026-11-01T01:30:00.123456-04:00",
        "courier": "Example Courier",
        "tracking": "SYNTHETIC-TRACK-01",
        "packages_expected": 2,
        "packages_received": 1,
        "specimens_expected": 3,
        "specimens_received": 0,
        "package_condition": "damaged",
        "container_condition": "as_expected",
        "refrigerant_on_arrival": "adequate",
        "temperature_note": "Logger read -77.125 °C on arrival.",
    }


def manifest():
    return SimpleUploadedFile("synthetic-manifest.pdf", b"%PDF-1.7 synthetic manifest")


def photograph():
    return SimpleUploadedFile("synthetic-arrival.png", b"\x89PNG\r\n\x1a\nsynthetic image")


def receipt_url(shipment):
    return reverse("distribution:incoming-shipment-detail", args=[shipment.pk])


def attachment_url(shipment, file):
    return reverse("distribution:incoming-shipment-attachment", args=[shipment.pk, file.pk])


def service_values(facts, sender, **changes):
    return {
        **facts,
        "institution": sender,
        "received_at": datetime.fromisoformat(facts["received_at"]),
        **changes,
    }


def test_record_receipt_files_exact_time_and_field_level_audit(client, people, facts):
    client.force_login(people["technician"])
    page = client.get(CREATE)
    assert page.status_code == 200
    assert "Do not enter names, signatures, record numbers" in page.text
    assert "Do not upload consent forms" in page.text
    assert 'enctype="multipart/form-data"' in page.text

    uploads = [manifest(), photograph()]
    response = client.post(CREATE, {**facts, "attachments": uploads})
    shipment = IncomingShipment.objects.get()
    receipt = shipment.receipt
    assert response.status_code == 302 and response.url == receipt_url(shipment)
    assert shipment.status == "open"
    assert receipt.received_at == datetime(2026, 11, 1, 5, 30, 0, 123456, tzinfo=UTC)
    assert receipt.recorded_by == people["technician"]
    for field in facts.keys() - {"received_at", "institution"}:
        assert getattr(receipt, field) == facts[field]
    event = events_for(shipment).get()
    assert event.actor == people["technician"]
    assert event.before == {}
    assert event.after["status"] == "open"
    assert event.after["received_at"] == "2026-11-01T05:30:00.123456+00:00"
    assert event.after["institution_id"] == facts["institution"]
    for field in facts.keys() - {"received_at", "institution"}:
        assert event.after[field] == facts[field]

    client.force_login(people["viewer"])
    detail = client.get(response.url)
    assert detail.status_code == 200
    assert "2026-11-01 01:30:00.123456-04:00" in detail.text
    assert "Incoming shipment recorded" in detail.text
    assert "Logger read -77.125 °C on arrival." in detail.text
    assert "Example Receiver" in detail.text
    register = client.get(REGISTER, {"status": "open"})
    assert shipment.number in register.text

    for link, upload, evidence in zip(
        receipt.attachment_links.all(), uploads, event.after["attachments"], strict=True
    ):
        assert evidence == {
            "id": str(link.attachment_id),
            "name": upload.name,
            "sha256": link.attachment.sha256,
        }
        url = attachment_url(shipment, link)
        assert url in detail.text
        downloaded = client.get(url)
        assert downloaded.status_code == 200
        assert downloaded["Content-Disposition"].startswith("attachment;")
        upload.seek(0)
        assert downloaded.content == upload.read()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("institution", ""),
        ("institution", "unknown"),
        ("sender_reference", "  "),
        ("received_by_name", ""),
        ("received_at", ""),
        ("received_at", "2026-11-01T01:30:00"),  # repeated hour in America/New_York
        ("received_at", "2026-03-08T02:30:00"),  # skipped hour
        ("received_at", "2026-11-01T01:30:00.1234567-04:00"),
        ("received_at", "2026-02-30T01:30:00-05:00"),
        ("received_at", "2099-01-01T01:30:00-05:00"),
        ("package_condition", ""),
        ("container_condition", "unrecognized"),
        ("refrigerant_on_arrival", ""),
        ("packages_expected", ""),
        ("packages_expected", "-1"),
        ("packages_received", "1.2"),
        ("specimens_expected", "1.5"),
        ("specimens_received", str(2**31)),
    ],
)
def test_receipt_validation_preserves_input(client, people, facts, field, value, settings):
    settings.TIME_ZONE = "America/New_York"
    client.force_login(people["technician"])
    response = client.post(CREATE, {**facts, field: value})
    assert response.status_code == 422
    assert field in response.context["form"].errors
    assert response.context["form"]["tracking"].value() == facts["tracking"]
    assert not IncomingShipment.objects.exists()
    assert not IncomingReceipt.objects.exists()


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("synthetic.html", b"test", "Attach a PDF"),
        ("synthetic.pdf", b"test", "does not look like a PDF"),
        ("synthetic.txt", b"x" * (MAX_ATTACHMENT_BYTES + 1), "larger than 10 MiB"),
    ],
)
def test_all_uploads_follow_attachment_rules(client, people, facts, name, data, error):
    client.force_login(people["technician"])
    response = client.post(
        CREATE, {**facts, "attachments": [manifest(), SimpleUploadedFile(name, data)]}
    )
    assert response.status_code == 422
    assert error in response.context["form"].errors["attachments"][0]
    assert not Attachment.objects.exists()
    assert not IncomingReceipt.objects.exists()


def test_attachment_budget_failure_rolls_back_first_upload(client, people, facts, settings):
    client.force_login(people["technician"])
    settings.ATTACHMENT_STORAGE_LIMIT_BYTES = manifest().size
    response = client.post(CREATE, {**facts, "attachments": [manifest(), photograph()]})
    assert response.status_code == 422
    assert "storage for attached files is full" in response.context["form"].errors["attachments"][0]
    assert not Attachment.objects.exists()
    assert not IncomingReceiptAttachment.objects.exists()
    assert not IncomingReceipt.objects.exists()
    assert not IncomingShipment.objects.exists()


def test_audit_failure_rolls_back_the_whole_receipt(people, facts, institution, monkeypatch):
    def fail_audit(**kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(incoming_services, "record_event", fail_audit)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        incoming_services.record_incoming_shipment(
            actor=people["technician"],
            attachments=[manifest()],
            **service_values(facts, institution),
        )
    assert not Attachment.objects.exists()
    assert not IncomingReceiptAttachment.objects.exists()
    assert not IncomingReceipt.objects.exists()
    assert not IncomingShipment.objects.exists()


def test_service_rechecks_actor_counts_and_active_sender(people, facts, institution):
    values = service_values(facts, institution)
    with pytest.raises(PermissionDenied):
        incoming_services.record_incoming_shipment(actor=people["viewer"], **values)
    with pytest.raises(ValidationError) as exc:
        incoming_services.record_incoming_shipment(
            actor=people["manager"], **{**values, "packages_expected": True}
        )
    assert "packages_expected" in exc.value.message_dict
    institution.is_active = False
    institution.save(update_fields=["is_active"])
    with pytest.raises(ValidationError) as exc:
        incoming_services.record_incoming_shipment(actor=people["admin"], **values)
    assert "institution" in exc.value.message_dict
    assert not IncomingShipment.objects.exists()


def test_urls_check_roles_and_attachment_membership(client, people, facts, institution):
    values = service_values(facts, institution)
    shipment = incoming_services.record_incoming_shipment(
        actor=people["manager"], attachments=[manifest()], **values
    )
    other = incoming_services.record_incoming_shipment(actor=people["admin"], **values)
    link = shipment.receipt.attachment_links.get()
    urls = (REGISTER, EXPORT, CREATE, receipt_url(shipment), attachment_url(shipment, link))
    for url in urls:
        assert client.get(url).status_code == 302
    assert client.post(CREATE, facts).status_code == 302
    client.force_login(people["nobody"])
    for url in urls:
        assert client.get(url).status_code == 403
    assert client.post(CREATE, facts).status_code == 403

    client.force_login(people["viewer"])
    assert client.get(attachment_url(other, link)).status_code == 404
    assert client.post(receipt_url(shipment), facts).status_code == 405
    assert IncomingShipment.objects.count() == 2
    for role in ("technician", "manager", "admin"):
        client.force_login(people[role])
        assert client.get(CREATE).status_code == 200


def test_filters_sort_paging_and_csv_share_the_selection(
    client, people, facts, institution, settings
):
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    day = datetime(2026, 11, 1, 0, 0, tzinfo=zone)
    end = datetime(2026, 11, 1, 23, 59, 59, 999999, tzinfo=zone)
    other = Institution.objects.create(
        code="DEMO-OTHER", name="Another synthetic site", created_by=people["manager"]
    )

    def record(**changes):
        return incoming_services.record_incoming_shipment(
            actor=people["technician"], **service_values(facts, institution, **changes)
        )

    first = record(received_at=day, sender_reference="=synthetic")
    matches = [first, *(record(received_at=end) for _ in range(25))]
    record(received_at=datetime(2026, 11, 2, 0, 0, tzinfo=zone))
    record(received_at=datetime(2026, 10, 31, 23, 59, 59, 999999, tzinfo=zone))
    record(received_at=day, institution=other)

    client.force_login(people["viewer"])
    params = {
        "institution": institution.pk,
        "status": "open",
        "received_from": "2026-11-01",
        "received_to": "2026-11-01",
        "sort": "received",
    }
    response = client.get(REGISTER, params)
    assert response.status_code == 200
    assert list(response.context["page_obj"]) == matches[:25]
    assert response.context["page_obj"].paginator.count == 26
    next_link = re.search(r'href="([^"]+)" rel="next"', response.text)
    next_page = client.get(urljoin(REGISTER, unescape(next_link[1])))
    assert list(next_page.context["page_obj"]) == matches[25:]

    export = client.get(next_page.context["export_url"])
    rows = list(csv.DictReader(io.StringIO(export.text)))
    assert [row["Incoming shipment"] for row in rows] == [match.number for match in matches]
    assert rows[0]["Sender's reference"] == "'=synthetic"
    assert rows[-1]["Received at"] == "2026-11-01 23:59:59.999999-05:00"
    assert rows[-1]["Specimens received"] == "0"
    output = OutputRecord.objects.get()
    assert output.actor == people["viewer"] and output.count == 26
    assert events_for(output).get().after["rows"] == 26


@pytest.mark.parametrize(
    "params",
    [
        {"received_from": "2026-11-02", "received_to": "2026-11-01"},
        {"received_to": "2026-02-30"},
        {"status": "cancelled"},
    ],
)
def test_invalid_filters_show_errors_and_refuse_export(client, people, params):
    client.force_login(people["viewer"])
    register = client.get(REGISTER, params)
    assert register.status_code == 200
    assert "These filters cannot be applied" in register.text
    assert register.context["export_url"] is None
    response = client.get(EXPORT, params)
    assert response.status_code == 302
    assert not OutputRecord.objects.exists()


def test_received_at_takes_repository_time_and_starts_at_now(client, people, facts, settings):
    settings.TIME_ZONE = "America/New_York"
    client.force_login(people["technician"])
    before = timezone.now().replace(microsecond=0)
    page = client.get(CREATE)
    prefilled = datetime.fromisoformat(page.context["form"]["received_at"].value())
    assert before <= prefilled <= timezone.now()
    assert "America/New_York time" in page.text
    assert "UTC offset only for a repeated hour" in page.text

    response = client.post(CREATE, {**facts, "received_at": "2026-12-13T09:15:30.5"})
    assert response.status_code == 302
    received = IncomingShipment.objects.get().receipt.received_at
    assert received == datetime(2026, 12, 13, 14, 15, 30, 500000, tzinfo=UTC)


def test_attachments_state_and_carry_the_combined_upload_limit(client, people, settings):
    client.force_login(people["technician"])
    page = client.get(CREATE)
    assert 'data-vr-max-total="12058624"' in page.text  # 12 MiB request less 512 KiB
    assert "up to 10 MiB" in page.text
    assert "must stay under 11.5 MiB; add more files in a later save" in page.text
    settings.MAX_REQUEST_BODY_BYTES = 20 * 1024 * 1024
    page = client.get(CREATE)
    assert 'data-vr-max-total="20447232"' in page.text
    assert "must stay under 19.5 MiB" in page.text


def test_history_follows_the_receipt_order_and_skips_unknown_keys():
    after = {
        "a_later_increment_key": "ignored",
        "attachments": [{"name": "synthetic-manifest.pdf"}],
        "tracking": "SYNTHETIC-TRACK-01",
        "package_condition": "damaged",
        "status": "open",
        "institution_id": "1",
        "sender_reference": "DEMO-MANIFEST-01",
    }
    event = type("Event", (), {"before": {}, "after": after})
    assert history_changes(event) == [
        ("Status", "", "Open"),
        ("Sender's reference", "", "DEMO-MANIFEST-01"),
        ("Tracking number", "", "SYNTHETIC-TRACK-01"),
        ("Package condition", "", "Damaged"),
        ("Attachments", "", "synthetic-manifest.pdf"),
    ]


def test_status_column_leaves_room_for_later_states():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT character_maximum_length FROM information_schema.columns "
            "WHERE table_name = 'distribution_incomingshipment' AND column_name = 'status'"
        )
        assert cursor.fetchone()[0] == 16
