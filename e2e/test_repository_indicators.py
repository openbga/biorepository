"""A manager opens Repository indicators from the manager dashboard and follows a month's count
to the register behind it, for requests and, on the full demonstration, for excursions,
deviations and inventory audits; a technician cannot open the page."""

import re

import pytest
from django.core.management import call_command
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

FONTS_LOADED = """async () => {
  await document.fonts.ready;
  return [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family);
}"""
# The scrolling wrapper's own widths, so its padding and the table's edge both count.
OVERFLOW = """() => [...document.querySelectorAll('.vr-indicator-table')].map(table => {
  const wrap = table.closest('.vr-table-wrap');
  const edge = table.getBoundingClientRect().right - wrap.getBoundingClientRect().right;
  return Math.max(wrap.scrollWidth - wrap.clientWidth, Math.ceil(edge));
})"""
# The narrowest each table can be, against its wrapper.
SPARE = """() => [...document.querySelectorAll('.vr-indicator-table')].map(table => {
  const wrap = table.closest('.vr-table-wrap');
  table.style.width = 'min-content';
  const narrowest = table.getBoundingClientRect().width;
  table.style.width = '';
  return Math.floor(wrap.clientWidth - narrowest);
})"""


def assert_tables_fit_a_phone(page: Page, tables: int, percentiles: int):
    """On a phone each table fits its width: month, counts and times without sideways scrolling.
    Measured with the bundled fonts loaded: the fallback fonts are narrower and hide overflow.
    And with a wide margin, because platforms set the same fonts differently: Linux Chromium
    needs several pixels more than macOS. The short "90th pct." heading that makes room is still
    named "90th percentile" for a screen reader."""
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.get_by_text("90th pct.", exact=True).filter(visible=True)).to_have_count(
        percentiles
    )
    expect(page.get_by_role("columnheader", name="90th percentile", exact=True)).to_have_count(
        percentiles
    )
    loaded = page.evaluate(FONTS_LOADED)
    for family in ("Geologica", "Martian Mono"):
        assert any(family in name for name in loaded), (family, loaded)
    overflow = page.evaluate(OVERFLOW)
    assert len(overflow) == tables and max(overflow) <= 0, overflow
    spare = page.evaluate(SPARE)
    assert min(spare) >= 24, spare
    page.set_viewport_size({"width": 1366, "height": 900})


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

    # The minimal demonstration has decisions, dispatches, specimen flow (two tables),
    # excursions and a receipt; deviations and inventory accuracy say they have no records.
    assert_tables_fit_a_phone(page, tables=6, percentiles=3)
    expect(page.get_by_text("No deviations were created, closed or open")).to_be_visible()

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


def test_manager_follows_quality_counts_to_their_registers(page: Page, sign_in_as):
    """On the full demonstration: excursions, deviations and inventory accuracy each show their
    figures, the five tables fit a phone, and a count from each opens its register with the
    same number of rows; figures no register can list are not links."""
    call_command("seed_demo", full=True, verbosity=0)
    sign_in_as("manager")
    page.goto("/dashboards/indicators/")
    expect(page.get_by_role("navigation", name="On this page").get_by_role("link")).to_have_count(7)
    # Specimen flow has two tables; it, inventory accuracy and receipt exceptions have no
    # times, so no percentile.
    assert_tables_fit_a_phone(page, tables=8, percentiles=4)

    journeys = (
        # The table, the register its first count opens, the filter's name and its cutoff chip.
        ("Temperature excursions", "Temperature excursions", "opened", "Opened up to"),
        ("Deviations", "Deviations", "created", "Created up to"),
        ("Inventory accuracy", "Inventory audits", "completed", "Completed up to"),
    )
    for name, register, parameter, chip in journeys:
        page.goto("/dashboards/indicators/")
        table = page.get_by_role("table", name=name, exact=True)
        expect(table.locator("tbody tr")).to_have_count(13)
        expect(table.locator("tfoot tr")).to_have_count(2)
        current = table.locator("tbody tr").first
        expect(current.get_by_role("rowheader")).to_contain_text("to date")
        count = current.get_by_role("cell").first.get_by_role("link")
        shown = int(count.inner_text())
        assert shown > 0, f"the full demo has {name.lower()} this month"
        count.focus()
        count.press("Enter")
        expect(page.get_by_role("heading", level=1, name=register, exact=True)).to_be_visible()
        assert f"{parameter}_from=" in page.url and f"{parameter}_until=" in page.url
        expect(page.get_by_role("list", name="Active filters")).to_contain_text(chip)
        rows = page.get_by_role("table", name=register).locator("tbody tr")
        expect(rows).to_have_count(shown)
        if parameter == "opened":
            # The register shows the time each record was opened, in the month counted.
            month = re.search(r"opened_from=(\d{4}-\d{2})-01", page.url)[1]
            grid = page.get_by_role("table", name=register)
            column = grid.get_by_role("columnheader").all_inner_texts().index("Opened")
            for opened in rows.locator(f"> :nth-child({column + 1})").all_inner_texts():
                assert opened.startswith(month), (month, opened)
        # Apply keeps the cutoff, so the register still lists the records counted.
        page.get_by_role("button", name="Apply").click()
        assert f"{parameter}_until=" in page.url
        expect(page.get_by_role("list", name="Active filters")).to_contain_text(chip)
        expect(rows).to_have_count(shown)

    # Specimen flow: this month's disposals open Specimens for that event, up to the moment the
    # figures were calculated, and Apply keeps the cutoff.
    page.goto("/dashboards/indicators/")
    table = page.get_by_role("table", name="All specimens", exact=True)
    expect(table.locator("tbody tr")).to_have_count(13)
    current = table.locator("tbody tr").first
    disposed = current.get_by_role("cell").nth(2).get_by_role("link")
    shown = int(disposed.inner_text())
    assert 0 < shown <= 25, "the full demo disposes of a few specimens this month"
    disposed.focus()
    disposed.press("Enter")
    expect(page.get_by_role("heading", level=1, name="Specimens", exact=True)).to_be_visible()
    assert "event=dispose" in page.url and "event_until=" in page.url
    chips = page.get_by_role("list", name="Active filters")
    expect(chips).to_contain_text("Custody event: Disposed")
    expect(chips).to_contain_text("Events up to")
    rows = page.get_by_role("table", name="Specimens").locator("tbody tr")
    expect(rows).to_have_count(shown)
    page.get_by_role("button", name="Apply").click()
    assert "event_until=" in page.url
    expect(rows).to_have_count(shown)
    # Receipt figures are not links.
    page.goto("/dashboards/indicators/")
    received = page.get_by_role("table", name="Recipient-reported exceptions", exact=True)
    expect(received.get_by_role("link")).to_have_count(0)
    expect(received.locator("tbody tr").first).to_contain_text("%")

    # An earlier month's closed count links by dates alone and lists the same excursions.
    page.goto("/dashboards/indicators/")
    table = page.get_by_role("table", name="Temperature excursions", exact=True)
    total = table.locator("tfoot tr").first
    expect(total.get_by_role("rowheader")).to_contain_text("12 complete months")
    closed = total.get_by_role("cell").nth(1).get_by_role("link")
    shown = int(closed.inner_text())
    assert shown >= 2, "the standby freezer's earlier excursions were closed in complete months"
    # Opened and Closed are the row's only links: times and Open at month end are figures.
    expect(total.get_by_role("link")).to_have_count(2)
    closed.click()
    assert "closed_from=" in page.url and "closed_until=" not in page.url
    expect(
        page.get_by_role("table", name="Temperature excursions").locator("tbody tr")
    ).to_have_count(shown)
    expect(page.get_by_role("link", name=re.compile(r"^EX-\d{6}$")).first).to_be_visible()
    assert page.console_errors == []


def test_technician_cannot_open_repository_indicators(page: Page, sign_in_as):
    sign_in_as("technician")
    expect(page.get_by_role("link", name="Repository indicators")).to_have_count(0)
    response = page.goto("/dashboards/indicators/")
    assert response is not None and response.status == 403
