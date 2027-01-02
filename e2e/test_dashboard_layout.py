"""Role dashboards keep queue labels and waiting counts together as the workspace resizes."""

from itertools import pairwise

import pytest
from playwright.sync_api import Page


@pytest.mark.parametrize("role", ["manager", "technician", "viewer"])
def test_dashboard_cards_reflow_without_losing_counts(page: Page, sign_in_as, role):
    sign_in_as(role)
    cards = page.locator("main .vr-bench-queues")
    queues = cards.locator(".vr-queue-table tbody tr")
    assert queues.count() > 0
    assert queues.evaluate_all("""rows => rows.every(row =>
        row.querySelector('th a').href === row.querySelector('td a').href
    )""")

    if role == "viewer":
        # A maximum-length storage code in the sticky column must leave the figures visible.
        code = cards.locator('table[aria-labelledby="capacity"] .vr-path-part').first
        code.evaluate('el => el.textContent = "X".repeat(40)')

    for width in (3440, 1440, 820, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate("document.fonts.ready")
        boxes = cards.evaluate_all("cards => cards.map(card => card.getBoundingClientRect())")
        assert len(boxes) >= 2
        if width <= 768:
            assert all(a["bottom"] <= b["top"] for a, b in pairwise(boxes)), boxes
        else:
            first, second = boxes[:2]
            assert first["top"] == second["top"] and first["right"] <= second["left"], boxes

        # Even a short label on an ultrawide monitor should be close to its count.
        gaps = queues.evaluate_all("""rows => rows.map(row => {
            const label = row.querySelector('th a').getBoundingClientRect();
            const count = row.querySelector('td a').getBoundingClientRect();
            return label.width && count.width ? count.left - label.right : -1;
        })""")
        assert min(gaps) >= 0 and max(gaps) < 512, (width, gaps)

        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        overflow = cards.locator(".vr-table-wrap").evaluate_all("""wraps => wraps
            .filter(wrap => wrap.scrollWidth > wrap.clientWidth + 1)
            .map(wrap => wrap.querySelector('table').getAttribute('aria-labelledby'))
        """)
        assert not overflow, (width, overflow)
    assert not page.console_errors
