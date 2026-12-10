"""Technician sign-in and dashboard drill-down to personal training."""

from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.utils import timezone
from playwright.sync_api import Page, expect

from accounts.models import User
from quality.training_services import create_training

pytestmark = pytest.mark.django_db(transaction=True)


def test_technician_opens_their_training_from_the_bench_dashboard(page: Page, sign_in_as):
    manager = User.objects.get(username="demo_manager")
    technician = User.objects.get(username="demo_technician")
    due = timezone.localdate() + timedelta(days=7)
    own = create_training(
        actor=manager,
        trainee_id=technician.pk,
        values={"topic": "Synthetic return-to-storage refresher", "due_on": due},
        reason="Synthetic assignment",
    )
    other = create_training(
        actor=manager,
        trainee_id=manager.pk,
        values={"topic": "Synthetic training review", "due_on": due},
        reason="Synthetic assignment",
    )

    sign_in_as("technician")
    assert urlsplit(page.url).path == "/"
    expect(page.get_by_role("heading", level=1, name="Bench dashboard", exact=True)).to_be_visible()
    help_toggle = page.locator(".vr-topbar [data-vr-documentation-toggle]")
    help_panel = page.locator("#vr-documentation")
    help_toggle.click()
    expect(help_panel.get_by_role("heading", level=2, name="Bench dashboard")).to_be_visible()
    help_panel.get_by_role("button", name="Close documentation").click()

    queue = page.get_by_role("main").get_by_role("link", name="My training due", exact=True)
    queue.focus()
    expect(queue).to_be_focused()
    queue.press("Enter")

    expect(
        page.get_by_role("heading", level=1, name="Training records", exact=True)
    ).to_be_visible()
    toolbar = page.get_by_role("search", name="Filter training records")
    expect(toolbar.get_by_role("checkbox", name="Mine", exact=True)).to_be_checked()
    expect(toolbar.locator("select[name=due] option:checked")).to_have_text(
        "Overdue or due in 30 days"
    )
    expect(page.get_by_role("link", name=own.number, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=other.number, exact=True)).to_have_count(0)

    help_toggle.click()
    expect(help_panel.get_by_role("heading", level=2, name="Training records")).to_be_visible()
    assert page.console_errors == []
