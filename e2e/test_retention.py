"""Review a due collection, then follow the separate request and approval journey."""

import csv
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_out
from playwright.sync_api import Page, expect

from specimens.models import DisposalRequest, Specimen
from specimens.queries import with_flags

pytestmark = pytest.mark.django_db(transaction=True)


def test_review_and_disposal_reason(page: Page, sign_in_as):
    call_command("seed_demo", full=True, verbosity=0)
    sign_in_as("manager")
    queue = reverse("specimens:collection-list", query={"review_due": "on"})
    item = page.get_by_role("link", name="Retention reviews for COH-A", exact=True)
    page.locator(f'main a[href="{queue}"]').first.click()
    item.click()
    before = DisposalRequest.objects.count()
    page.get_by_role("link", name="Record retention review", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    pick(field(dialog, "Outcome"), "dispose")
    field(dialog, "Note").fill("Synthetic collection review, some specimens selected")
    next_date = (timezone.localdate() + timedelta(days=90)).isoformat()
    field(dialog, "Next review date").fill(next_date)
    dialog.get_by_role("button", name="Record review", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator("tbody")).to_contain_text(next_date)
    assert DisposalRequest.objects.count() == before
    page.goto(queue)
    expect(item).to_have_count(0)
    sign_out(page)

    specimen = (
        with_flags(
            Specimen.objects.filter(
                collection__code="COH-A",
                status="available",
                disposals__isnull=True,
                open_checkout__isnull=True,
            )
        )
        .filter(held=False)
        .first()
    )
    sign_in_as("technician")
    page.goto(reverse("specimens:specimen-detail", args=[specimen.pk]))
    header = page.locator(".vr-page-actions")
    request = header.get_by_role("link", name="Request disposal", exact=True)
    if not request.is_visible():
        header.get_by_role("button", name="More").click()
    request.click()
    expect(dialog).to_be_visible()
    category = "RETENTION · Retention period ended"
    pick(field(dialog, "Reason category"), label=category)
    field(dialog, "Method").fill("Synthetic repository method")
    field(dialog, "Destination").fill("Synthetic destination")
    field(dialog, "Reason").fill("Synthetic closure decision")
    dialog.get_by_role("button", name="Request disposal", exact=True).click()
    expect(dialog).to_be_hidden()
    pending = DisposalRequest.objects.get(specimen=specimen)
    assert pending.category_label == category
    sign_out(page)
    sign_in_as("manager")
    page.goto(reverse("specimens:disposal-detail", args=[pending.pk]))
    expect(page.locator("main")).to_contain_text(category)
    header.get_by_role("link", name="Approve disposal", exact=True).click()
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill("Independent synthetic decision")
    dialog.get_by_role("button", name="Approve disposal", exact=True).click()
    expect(dialog).to_be_hidden()
    page.goto(reverse("specimens:disposal-list"))
    pick(field(page.locator("main"), "Reason category"), label=category)
    page.get_by_role("button", name="Apply", exact=True).click()
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody tr")).to_contain_text(category)
    with page.expect_download() as result:
        page.get_by_role("link", name="Export CSV", exact=True).click()
    with result.value.path().open(encoding="utf-8-sig", newline="") as stream:
        (row,) = csv.DictReader(stream)
    assert row["Specimen"] == specimen.accession
    assert row["Reason category"] == category
    assert row["State"] == "Approved, not yet disposed"
    assert row["Decided by"] != row["Requested by"]
