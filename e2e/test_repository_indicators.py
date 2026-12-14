"""A manager opens Repository indicators from the manager dashboard and follows a month's count
to the register behind it; a technician cannot open the page."""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_manager_follows_a_monthly_count_to_its_register(page: Page, sign_in_as):
    sign_in_as("manager")
    link = page.get_by_role("link", name="Repository indicators", exact=True)
    link.focus()
    link.press("Enter")
    expect(page.get_by_role("heading", level=1, name="Repository indicators")).to_be_visible()

    decisions = page.get_by_role("table", name="Request decision time")
    dispatches = page.get_by_role("table", name="Approval to dispatch")
    expect(decisions.locator("tbody tr")).to_have_count(13)
    expect(dispatches.locator("tbody tr")).to_have_count(13)
    expect(decisions.locator("tfoot tr")).to_have_count(2)
    current = decisions.locator("tbody tr").first
    expect(current.get_by_role("rowheader")).to_contain_text("to date")
    count = current.get_by_role("link")
    shown = int(count.inner_text())
    assert shown > 0, "the demo records request decisions in the current month"
    # Medians and percentiles are figures, never links.
    expect(current.get_by_role("link")).to_have_count(1)

    # On a phone each table fits its width: month, counts and times without sideways scrolling.
    # Measured with the bundled fonts loaded: the fallback fonts are narrower and hide overflow.
    page.set_viewport_size({"width": 390, "height": 844})
    loaded = page.evaluate(
        """async () => {
          await document.fonts.ready;
          return [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family);
        }"""
    )
    for family in ("Geologica", "Martian Mono"):
        assert any(family in name for name in loaded), (family, loaded)
    # The scrolling wrapper's own widths, so its padding and the table's edge both count.
    overflow = page.evaluate(
        """() => [...document.querySelectorAll('.vr-indicator-table')].map(table => {
          const wrap = table.closest('.vr-table-wrap');
          const edge = table.getBoundingClientRect().right - wrap.getBoundingClientRect().right;
          return Math.max(wrap.scrollWidth - wrap.clientWidth, Math.ceil(edge));
        })"""
    )
    assert len(overflow) == 2 and max(overflow) <= 0, overflow
    # And with a wide margin (the narrowest each table can be), because platforms set the same
    # fonts differently: Linux Chromium needs several pixels more than macOS.
    spare = page.evaluate(
        """() => [...document.querySelectorAll('.vr-indicator-table')].map(table => {
          const wrap = table.closest('.vr-table-wrap');
          table.style.width = 'min-content';
          const narrowest = table.getBoundingClientRect().width;
          table.style.width = '';
          return Math.floor(wrap.clientWidth - narrowest);
        })"""
    )
    assert min(spare) >= 24, spare
    page.set_viewport_size({"width": 1366, "height": 900})

    count.focus()
    count.press("Enter")
    expect(page.get_by_role("heading", level=1, name="Requests", exact=True)).to_be_visible()
    assert "decided_from=" in page.url and "decided_to=" in page.url
    # The current month's register stops when the figures were calculated, shown as a chip.
    assert "decided_until=" in page.url
    expect(page.get_by_role("list", name="Active filters")).to_contain_text("Decision up to")
    register = page.get_by_role("table", name="Requests")
    expect(register.locator("tbody tr")).to_have_count(shown)
    assert page.console_errors == []


def test_technician_cannot_open_repository_indicators(page: Page, sign_in_as):
    sign_in_as("technician")
    expect(page.get_by_role("link", name="Repository indicators")).to_have_count(0)
    response = page.goto("/dashboards/indicators/")
    assert response is not None and response.status == 403
