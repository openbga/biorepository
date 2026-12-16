"""A report clears the due queue. A corrected publication appears just once in the export."""

import csv
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick
from playwright.sync_api import Page, expect

from distribution.models import Agreement, EndOfUse, RecipientReport, Shipment

pytestmark = pytest.mark.django_db(transaction=True)


def test_reporting_schedule_publication_and_end_of_use(page: Page, sign_in_as):
    call_command("seed_demo", full=True, verbosity=0)
    sign_in_as("manager")
    agreement = Agreement.objects.get(title="Project MTA with Example Valley Institute")
    earlier = agreement.reporting_due_on.isoformat()
    later = (timezone.localdate() + timedelta(days=150)).isoformat()
    agreement_url = reverse("distribution:agreement-detail", args=[agreement.pk])
    queue_url = reverse("distribution:agreement-list", query={"horizon": "1"})

    def open_queue():
        page.goto(reverse("dashboard"))
        page.locator(f'main a[href="{queue_url}"]').first.click()
        return page.locator(f'tbody a[href="{agreement_url}"]')

    open_queue().first.click()
    form = page.locator("#vr-form-dialog")

    def record(kind, reference):
        page.get_by_role("link", name="Record recipient report", exact=True).click()
        expect(form).to_be_visible()
        pick(field(form, "Kind"), label=kind)
        field(form, "Reference").fill(reference)
        if kind == "Use report":
            field(form, "Period covered").fill("First reporting period")
            field(form, "Next reporting date").fill(later)
            field(form, "Attachments").set_input_files(
                {
                    "name": "synthetic.csv",
                    "mimeType": "text/csv",
                    "buffer": b"project,report\nexample,1\n",
                }
            )
        else:
            expect(field(form, "Next reporting date")).to_have_value(later)
        form.get_by_role("button", name="Record recipient report", exact=True).click()
        expect(form).to_be_hidden()
        expect(page.get_by_role("link", name=reference, exact=True)).to_be_visible()

    record("Use report", "Synthetic report 01")
    timeline = page.locator("details").filter(has=page.locator("#timeline-heading"))
    expect(timeline).to_contain_text(earlier)
    expect(timeline).to_contain_text(later)
    expect(open_queue()).to_have_count(0)
    page.goto(agreement_url)
    original = "10.0000/synthetic.01"
    replacement = "10.0000/synthetic.02"
    record("Publication", original)
    page.get_by_role("link", name=original, exact=True).click()
    page.get_by_role("link", name="Correct recipient report", exact=True).click()
    expect(form).to_be_visible()
    field(form, "Reference").fill(replacement)
    field(form, "Reason for the correction").fill("Updated synthetic citation")
    form.get_by_role("button", name="Save correction", exact=True).click()
    expect(form).to_be_hidden()
    expect(page.locator("#version-2")).to_be_visible()
    for text in (original, replacement, "Updated synthetic citation"):
        expect(page.locator("main")).to_contain_text(text)
    page.goto(reverse("distribution:recipient-report-list"))
    pick(field(page.locator("main"), "Kind"), label="Publication")
    page.get_by_role("button", name="Apply", exact=True).first.click()
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody tr")).to_contain_text(replacement)
    with page.expect_download() as result:
        page.get_by_role("link", name="Export CSV", exact=True).click()
    with result.value.path().open(encoding="utf-8-sig", newline="") as stream:
        (row,) = csv.DictReader(stream)
    assert row["Kind"] == "Publication" and row["Reference"] == replacement
    assert RecipientReport.objects.filter(agreement=agreement).count() == 3

    def record_use(outcome, reference, count, *, evidence=False):
        page.get_by_role("link", name="Record end of use", exact=True).click()
        expect(form).to_be_visible()
        choices = form.locator('input[name="items"]')
        expect(choices).to_have_count(count)
        for choice in choices.all():
            choice.check()
        pick(field(form, "End of use"), label=outcome)
        field(form, "Date reported").fill(timezone.localdate().isoformat())
        field(form, "Reported by").fill("Synthetic receiving desk")
        field(form, "Reference").fill(reference)
        if evidence:
            field(form, "Attachment").set_input_files(
                {
                    "name": "synthetic-attestation.csv",
                    "mimeType": "text/csv",
                    "buffer": b"example,answer\nSYN-1,destroyed\n",
                }
            )
        form.get_by_role("button", name="Record end of use", exact=True).click()
        expect(form).to_be_hidden()
        expect(page.locator("main")).to_contain_text(reference)

    received = Shipment.objects.get(tracking="EX-TRACK-0001")
    item = received.items.get(specimen_return__isnull=True)
    page.goto(reverse("distribution:shipment-detail", args=[received.pk]))
    expect(page.locator("main")).to_contain_text("Recorded return")
    record_use("Destroyed by the recipient", "SYN-ATTESTATION", 1, evidence=True)
    expect(page.get_by_role("link", name="synthetic-attestation.csv")).to_be_visible()
    assert EndOfUse.objects.get(item=item).attachment_id
    page.goto(reverse("specimens:specimen-detail", args=[item.specimen_id]))
    expect(page.locator("main")).to_contain_text("Destroyed by the recipient")
    assert item.specimen.status == "distributed"

    ended = Shipment.objects.get(tracking="EX-TRACK-0002")
    label = f"{ended.request.agreement.number} · Shipments missing end of use"
    page.goto(reverse("dashboard"))
    followup = page.get_by_role("link").filter(has_text=label)
    followup.first.click()
    expect(page.locator("tbody tr")).to_have_count(1)
    page.get_by_role("link", name=ended.number, exact=True).first.click()
    record_use("Used up", "SYN-COMPLETE", ended.items.count())
    page.goto(reverse("dashboard"))
    expect(followup).to_have_count(0)
    assert EndOfUse.objects.filter(item__shipment=ended).count() == ended.items.count()
