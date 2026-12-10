"""Viewer follows a repository-wide waiting count through to its read-only record."""

from datetime import datetime

import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from specimens.queries import disposal_queryset

pytestmark = pytest.mark.django_db(transaction=True)


def test_viewer_opens_a_waiting_disposal_from_repository_status(page: Page, sign_in_as):
    sign_in_as("viewer")
    expect(page.get_by_role("heading", level=1, name="Repository status")).to_be_visible()
    expect(page.get_by_role("link", name="Disposal requests awaiting my approval")).to_have_count(0)

    waiting = disposal_queryset({"state": "pending"}).order_by("recorded_at", "pk")
    oldest = waiting.first()
    assert oldest is not None
    row = page.get_by_role("row").filter(
        has=page.get_by_role("link", name="Disposal requests awaiting approval", exact=True)
    )
    count = row.get_by_role("cell").first.get_by_role("link")
    expect(count).to_have_text(str(waiting.count()))
    assert (
        datetime.fromisoformat(row.locator("time").get_attribute("datetime")) == oldest.recorded_at
    )
    count.focus()
    count.press("Enter")

    expect(
        page.get_by_role("heading", level=1, name="Disposal requests", exact=True)
    ).to_be_visible()
    expect(page.locator('select[name="state"]')).to_have_value("pending")
    register = page.get_by_role("table", name="Disposal requests")
    expect(register.locator("tbody tr")).to_have_count(waiting.count())
    register.locator(f'a[href="{reverse("specimens:disposal-detail", args=[oldest.pk])}"]').click()
    expect(page.get_by_role("heading", level=1)).to_have_text(
        f"Disposal request for {oldest.specimen.accession}"
    )
    expect(page.get_by_role("link", name="Approve disposal")).to_have_count(0)
    assert page.console_errors == []
