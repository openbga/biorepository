"""Recording an incoming shipment in the form dialog: repository time and the combined file limit.

The files a save sends together must fit under the request body limit; the file control says so
beside the field and stops the submission instead of letting the server refuse the whole request.
"""

import re
from datetime import UTC, datetime

import pytest
from django.urls import reverse
from helpers import REPOSITORY_TZ, field, pick
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

MIB = 1024 * 1024


def test_technician_records_a_receipt_in_repository_time_within_the_upload_limit(
    page: Page, sign_in_as
):
    from distribution.incoming_models import IncomingShipment

    sign_in_as("technician")
    page.goto(reverse("distribution:incoming-shipment-list"))
    page.get_by_role("link", name="New incoming shipment", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()

    # Received at starts at the current repository time, to the second, with its offset.
    received = field(dialog, "Received at")
    prefilled = datetime.fromisoformat(received.input_value())
    assert abs((datetime.now(UTC) - prefilled).total_seconds()) < 120
    assert prefilled.utcoffset() == datetime.now(REPOSITORY_TZ).utcoffset()

    pick(field(dialog, "Sending institution"), index=1)
    field(dialog, "Sender's reference").fill("DEMO-E2E-MANIFEST")
    received.fill("2026-12-13 09:15:30")  # repository time, no offset
    field(dialog, "Received by").fill("Example Receiver")
    for name, value in (
        ("Packages expected", "2"),
        ("Packages received", "2"),
        ("Specimens expected", "6"),
        ("Specimens received", "6"),
    ):
        field(dialog, name).fill(value)
    pick(field(dialog, "Package condition"), label="As expected")
    pick(field(dialog, "Container condition"), label="As expected")
    pick(field(dialog, "Refrigerant on arrival"), index=1)

    # Two files within the per-file limit but over the combined one: refused beside the field.
    files = field(dialog, "Attachments")
    files.set_input_files(
        [
            {"name": f"synthetic-photo-{n}.txt", "mimeType": "text/plain", "buffer": b"x" * 7 * MIB}
            for n in (1, 2)
        ]
    )
    error = dialog.locator(".vr-file-error")
    expect(error).to_have_text(
        re.compile(r"total 14\.0 MB; together they must stay under 11\.5 MB")
    )
    expect(files).to_have_attribute("aria-invalid", "true")
    expect(files).to_have_attribute("aria-describedby", re.compile(error.get_attribute("id")))
    dialog.get_by_role("button", name="Record receipt", exact=True).click()
    expect(files).to_be_focused()
    expect(dialog).to_be_visible()
    assert not IncomingShipment.objects.exists()

    # Within the limit the message clears and the receipt saves.
    files.set_input_files(
        [
            {
                "name": "synthetic-manifest.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF-1.7 synthetic",
            },
            {"name": "synthetic-photo.txt", "mimeType": "text/plain", "buffer": b"x" * 4 * MIB},
        ]
    )
    expect(error).to_be_empty()
    expect(files).not_to_have_attribute("aria-invalid", "true")
    dialog.get_by_role("button", name="Record receipt", exact=True).click()
    expect(dialog).to_be_hidden()
    shipment = IncomingShipment.objects.get()
    expect(page.get_by_role("heading", level=1)).to_have_text(shipment.number)
    assert shipment.receipt.received_at == datetime(2026, 12, 13, 14, 15, 30, tzinfo=UTC)
    assert shipment.receipt.attachment_links.count() == 2
    expect(page.get_by_text("2026-12-13 09:15:30-05:00").first).to_be_visible()
    assert page.console_errors == []
