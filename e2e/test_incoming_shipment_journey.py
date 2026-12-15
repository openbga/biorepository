"""8.2 on the full demonstration (product.md § 8.2 "Done means"). The register shows the seeded
closed receipt, whose verification report prints. A technician records the receipt of the waiting
partner-site import, links the import when committing it, records the verification and a missing
specimen, resolves it with a reason, closes the receipt and prints the report. A manager corrects
the received count: the receipt reopens and the report is refused until the corrected version is
verified and the receipt closed again. A viewer reads it, prints the report and is refused the
correction. The receipt reads at 390 px in the dark theme without sideways scrolling."""

import pytest
from conftest import NARROW
from django.core.management import call_command
from django.urls import reverse
from helpers import field, nav, pdf_text, pick, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def dialog(page: Page):
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    return form


def report_text(page: Page, tmp_path, name: str) -> str:
    href = page.get_by_role("link", name="Print report").get_attribute("href")
    response = page.request.get(href)
    assert response.ok and response.headers["content-type"] == "application/pdf"
    target = tmp_path / name
    target.write_bytes(response.body())
    return pdf_text(target)


def test_receive_link_verify_resolve_close_print_and_correct_a_delivery(
    page: Page, sign_in_as, tmp_path
):
    from distribution.incoming_models import IncomingShipment
    from distribution.models import Institution
    from specimens.models import ImportBatch, Specimen
    from specimens.seed import SHIPMENT

    call_command("seed_demo", full=True, verbosity=0)
    batch = ImportBatch.objects.get(filename="partner-site-shipment-2.csv")
    seeded = IncomingShipment.objects.get(receipt__sender_reference="EXV-TRANSFER-0001 (synthetic)")
    seeded_codes = set(
        Specimen.objects.filter(pk__in=seeded.specimen_links.values("specimen_id"))
        .exclude(participant=None)
        .values_list("participant__code", flat=True)
    )
    assert seeded_codes

    # The register shows the seeded closed receipt; its report prints without participant codes.
    sign_in_as("technician")
    nav(page, "Incoming shipments")
    row = page.locator("tr", has=page.get_by_role("link", name=seeded.number, exact=True))
    expect(row).to_contain_text("Closed")
    row.get_by_role("link", name=seeded.number, exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(seeded.number)
    expect(page.locator("main")).to_contain_text("The sender confirmed a typing error")
    text = report_text(page, tmp_path, "seeded.pdf")
    assert f"Shipment verification report {seeded.number}" in text
    assert "EXV-TRANSFER-0001" in text and "EXAMPLE-TRACK-0000" in text
    assert not any(code in text for code in seeded_codes)

    # The technician records the receipt of the waiting partner-site delivery: the manifest
    # lists seven tubes, and the receiver first counts seven received by mistake.
    page.goto(reverse("distribution:incoming-shipment-list"))
    page.get_by_role("link", name="New incoming shipment", exact=True).first.click()
    form = dialog(page)
    pick(field(form, "Sending institution"), str(Institution.objects.get(code="PSITE").pk))
    field(form, "Sender's reference").fill("journey" + "A" * 145 + "REFEND99")
    field(form, "Received by").fill("Demo technician")
    field(form, "Tracking number").fill("EXAMPLE-TRACK-0042")
    for name, value in (
        ("Packages expected", "1"),
        ("Packages received", "1"),
        ("Specimens expected", "7"),
        ("Specimens received", "7"),
    ):
        field(form, name).fill(value)
    pick(field(form, "Package condition"), label="As expected")
    pick(field(form, "Container condition"), label="As expected")
    pick(field(form, "Refrigerant on arrival"), index=1)
    form.get_by_role("button", name="Record receipt", exact=True).click()
    expect(form).to_be_hidden()
    shipment = IncomingShipment.objects.get(receipt__sender_reference__contains="journey")
    expect(page.get_by_role("heading", level=1)).to_have_text(shipment.number)
    # Not ready: Close shipment and Print report are disabled with their reasons beside them.
    expect(page.get_by_role("button", name="Close shipment")).to_be_disabled()
    expect(page.locator("#close-why")).to_have_text(
        "Close shipment: Record the verification first."
    )
    expect(page.get_by_role("button", name="Print report")).to_be_disabled()
    expect(page.locator("#report-why")).to_contain_text(f"Close {shipment.number} first.")

    # Committing the waiting import names the new receipt; its six specimens link to it.
    page.goto(reverse("specimens:import-detail", args=[batch.pk]))
    page.get_by_role("button", name="Register 6 specimens").click()
    form = dialog(page)
    pick(field(form, "Incoming shipment"), str(shipment.pk))
    field(form, "Reason").fill("Partner site delivery received and checked (synthetic)")
    form.get_by_role("button", name="Register 6 specimens").click()
    expect(form).to_be_hidden()
    expect(page.locator("main")).not_to_contain_text("Register these specimens")
    assert shipment.specimen_links.count() == 6
    page.goto(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    expect(page.locator("main")).to_contain_text("6 registered from this shipment")

    # Verification, then the missing seventh tube as a discrepancy, resolved with a reason.
    page.get_by_role("link", name="Record verification").first.click()
    form = dialog(page)
    field(form, "Note").fill("Labels checked against the manifest (synthetic)")
    form.get_by_role("button", name="Record verification", exact=True).click()
    expect(form).to_be_hidden()
    page.get_by_role("link", name="Record discrepancy").first.click()
    form = dialog(page)
    pick(field(form, "Kind"), label="Missing")
    field(form, "Sender's specimen reference").fill("SITE2-B-007" + "X" * 141 + "SUBEND99")
    field(form, "Note").fill("Listed on the manifest, not in the box (synthetic)")
    form.get_by_role("button", name="Record discrepancy", exact=True).click()
    expect(form).to_be_hidden()
    expect(page.locator("#close-why")).to_have_text("Close shipment: Resolve 1 discrepancy first.")
    page.get_by_role("link", name="Resolve", exact=True).click()
    form = dialog(page)
    field(form, "Reason").fill("The sender confirmed it was not sent (synthetic)")
    form.get_by_role("button", name="Resolve discrepancy", exact=True).click()
    expect(form).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Ready to close")
    page.get_by_role("button", name="Close shipment").click()
    expect(page.locator("main")).to_contain_text(f"Closed {shipment.number}.")
    text = report_text(page, tmp_path, "journey.pdf")
    # The PDF may wrap the printed references at a hyphen or between characters.
    compact = "".join(text.split())
    assert "SITE2-B-007" + "X" * 141 + "SUBEND99" in compact
    assert "journey" + "A" * 145 + "REFEND99" in compact
    assert "The sender confirmed it was not sent" in " ".join(text.split())
    assert "EXAMPLE-TRACK-0042" in text and "Receipt version 1" in text
    assert not any(code in text for code in SHIPMENT)
    sign_out(page)

    # The manager corrects the received count: the receipt reopens and the report is refused.
    sign_in_as("manager")
    page.goto(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    page.get_by_role("link", name="Correct receipt").click()
    form = dialog(page)
    expect(field(form, "Specimens received")).to_have_value("7")
    field(form, "Specimens received").fill("6")
    field(form, "Reason for the correction").fill(
        "The empty slot was counted as a tube (synthetic)"
    )
    form.get_by_role("button", name="Save corrected version", exact=True).click()
    expect(form).to_be_hidden()
    main = page.locator("main")
    expect(main).to_contain_text("Verify the corrected version before the shipment can close.")
    expect(main).to_contain_text("Receipt versions")
    expect(page.locator("#report-why")).to_contain_text(f"Close {shipment.number} first.")
    refused = page.request.get(
        reverse("distribution:incoming-shipment-report", args=[shipment.pk]), max_redirects=0
    )
    assert refused.status == 302
    shipment.refresh_from_db()
    assert shipment.status == "open" and shipment.receipt.version == 2

    # Verified again and closed, the report prints the corrected version.
    page.get_by_role("link", name="Record verification").first.click()
    form = dialog(page)
    form.get_by_role("button", name="Record verification", exact=True).click()
    expect(form).to_be_hidden()
    page.get_by_role("button", name="Close shipment").click()
    expect(main).to_contain_text(f"Closed {shipment.number}.")
    text = report_text(page, tmp_path, "corrected.pdf")
    assert "Receipt version 2" in text and "The empty slot was counted" in text
    sign_out(page)

    # A viewer reads the receipt and prints the report, but is refused the correction.
    sign_in_as("viewer")
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    page.goto(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    expect(page.get_by_role("link", name="Correct receipt")).to_have_count(0)
    expect(page.get_by_role("link", name="Print report")).to_be_visible()
    correct_url = reverse("distribution:incoming-receipt-correct", args=[shipment.pk])
    assert page.request.get(correct_url).status == 403
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 0, f"the receipt scrolls sideways by {overflow}px at 390 px"
    assert page.console_errors == []
