"""Contextual help follows the page, persists per account and stays usable in form dialogs."""

import json
import re
import secrets
from pathlib import Path

import pytest
from conftest import NARROW
from helpers import field, make_announcement, make_user, sign_in, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

PAGES = Path(__file__).resolve().parent.parent / "docs" / "pages"


def doc(page_id: str) -> dict:
    """The authored help for ``page_id`` (``"core/retention"``): the source of the expected text."""
    return json.loads((PAGES / f"{page_id}.json").read_text())


def help_article(page: Page):
    return page.locator("#vr-documentation [data-vr-documentation-id]")


def help_id(page: Page):
    return help_article(page).get_attribute("data-vr-documentation-id")


def open_help(page: Page):
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_be_visible()


def test_each_page_shows_its_own_authored_help(page: Page, sign_in_as):
    notice = make_announcement("E2E help notice")
    sign_in_as("admin")
    open_help(page)
    panel = page.locator("#vr-documentation")
    shared = doc("core/shared")
    cases = [
        ("/", "core/manager-dashboard"),
        ("/dashboards/status/", "core/repository-status"),
        ("/repository/record-retention/", "core/retention"),
        ("/repository/announcements/", "core/announcement-list"),
        ("/repository/announcements/new/", "core/announcement-form"),
        (f"/repository/announcements/{notice.pk}/", "core/announcement-form"),
        ("/accounts/password/change/", "accounts/change-password"),
        ("/accounts/2fa/", "accounts/mfa-index"),
    ]
    for path, name in cases:
        page.goto(path)
        expected = doc(name)
        # A direct form URL opens the dialog; its help is the form's, not the list's.
        expect(help_article(page)).to_have_attribute("data-vr-documentation-id", expected["id"])
        expect(panel.get_by_role("heading", level=2)).to_have_text(expected["title"])
        expect(panel).to_contain_text(expected["summary"][:60])
        expect(panel.get_by_role("heading", level=3, name="Common tasks")).to_be_visible()
        expect(
            panel.get_by_role("heading", level=4, name=expected["tasks"][0]["title"], exact=True)
        ).to_be_visible()
        # The reference sections are collapsed; each one's title stays visible in its summary.
        sections = panel.locator("[data-vr-help-section] > summary")
        first_section = expected["sections"][0]["title"]
        expect(sections.filter(has_text=first_section).first).to_be_visible()
        if name != "core/shared":
            expect(sections.filter(has_text=shared["sections"][0]["title"]).first).to_be_visible()
    assert page.console_errors == []


def test_help_follows_navigation_and_persists_width_and_closed_state(page: Page, sign_in_as):
    sign_in_as("manager")
    open_help(page)
    panel = page.locator("#vr-documentation")
    assert help_id(page) == doc("core/manager-dashboard")["id"]
    expect(panel.get_by_role("heading", level=2)).to_be_focused()
    # This is a reference sheet, so the page remains keyboard and pointer accessible.
    page.get_by_role("button", name="Setup", exact=True).click()
    page.get_by_role("link", name="Record retention", exact=True).first.click()
    expect(
        page.get_by_role("heading", level=1, name="Record retention", exact=True)
    ).to_be_visible()
    expect(panel).to_be_visible()
    assert help_id(page) == doc("core/retention")["id"]
    separator = panel.get_by_role("separator", name="Documentation panel width")
    separator.focus()
    separator.press("Home")
    separator.press("Shift+ArrowLeft")
    assert separator.get_attribute("aria-valuenow") == "400"
    bounds = separator.bounding_box()
    assert bounds
    page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + 100)
    page.mouse.down()
    page.mouse.move(page.viewport_size["width"] - 480, bounds["y"] + 100)
    page.mouse.up()
    assert separator.get_attribute("aria-valuenow") == "480"
    page.reload()
    expect(panel).to_be_visible()
    assert separator.get_attribute("aria-valuenow") == "480"
    separator.focus()
    separator.press("Escape")
    expect(panel).to_be_hidden()
    expect(page.locator(".vr-topbar [data-vr-documentation-toggle]")).to_be_focused()
    page.reload()
    expect(panel).to_be_hidden()
    assert page.console_errors == []


def test_help_tracks_dialog_errors_close_and_save_without_losing_input(page: Page, sign_in_as):
    sign_in_as("admin")
    page.goto("/repository/announcements/")
    open_help(page)
    original_help = help_id(page)
    assert original_help == doc("core/announcement-list")["id"]
    page.get_by_role("link", name="New announcement", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    panel = page.locator("#vr-documentation")
    expect(dialog).to_be_visible()
    expect(help_article(page)).not_to_have_attribute("data-vr-documentation-id", original_help)
    form_help = help_id(page)
    assert form_help == doc("core/announcement-form")["id"]
    assert not panel.evaluate("el => Boolean(el.closest('[inert]'))")
    # Closing help from its own focus boundary does not close or dirty the form.
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    expect(dialog).to_be_visible()
    trigger = dialog.locator("[data-vr-documentation-toggle]")
    expect(trigger).to_be_focused()
    trigger.click()
    panel.get_by_role("heading", level=2).press("Escape")
    expect(panel).to_be_hidden()
    expect(dialog).to_be_visible()
    page.set_viewport_size(NARROW)
    trigger.click()
    box = panel.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= NARROW["width"] + 1
    # Sticky form actions must not cover the overlaid reference sheet on a phone.
    assert panel.evaluate("""el => {
      const r = el.getBoundingClientRect();
      return [0.25, 0.65, 0.9].every(fraction =>
        el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height * fraction)));
    }""")
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    expect(trigger).to_be_focused()
    page.set_viewport_size({"width": 1366, "height": 860})
    trigger.click()
    field(dialog, "Title").fill("E2E documentation notice")
    field(dialog, "Message").fill("Example text only.")
    dialog.get_by_role("button", name="Post announcement", exact=True).click()
    expect(dialog.get_by_text("Choose at least one place").first).to_be_visible()
    expect(field(dialog, "Title")).to_have_value("E2E documentation notice")
    expect(panel).to_be_visible()
    assert help_id(page) == form_help
    dialog.get_by_label("Staff dashboard").check()
    dialog.get_by_role("button", name="Post announcement", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(panel).to_be_visible()
    assert help_id(page) == original_help
    # A fresh dialog's cancellation restores its background page's documentation.
    page.get_by_role("link", name="New announcement", exact=True).first.click()
    expect(dialog).to_be_visible()
    expect(field(dialog, "Title")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    # Bootstrap finishes its backdrop transition before hidden.bs.modal restores the guide.
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", original_help)
    assert page.console_errors == []


def test_help_narrow_anonymous_and_per_user_preferences(page: Page, demo):
    page.set_viewport_size(NARROW)
    page.goto("/accounts/login/")
    page.locator("[data-vr-documentation-toggle]").first.click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    anonymous_help = help_id(page)
    assert anonymous_help == doc("accounts/login")["id"]
    box = panel.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= NARROW["width"] + 1
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    sign_in(page, "demo_viewer", demo.password, visit=False)
    expect(panel).to_be_hidden()
    # The staff shell uses the same help control and its own route-specific content.
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(panel).to_be_visible()
    assert help_id(page) == doc("core/repository-status")["id"]
    page.reload()
    expect(panel).to_be_visible()
    sign_out(page)
    expect(panel).to_be_hidden()  # The anonymous preference was closed.
    sign_in(page, "demo_viewer", demo.password, visit=False)
    expect(panel).to_be_visible()  # The viewer's preference survived sign-out.
    # Another account keeps its own, closed, preference.
    sign_out(page)
    sign_in(page, "demo_technician", demo.password, visit=False)
    expect(panel).to_be_hidden()


def test_unavailable_help_fallback_on_error_pages(page: Page, sign_in_as):
    fallback = doc("core/unavailable")
    # Anonymous visitor on an unknown page: sign-in layout, still usable help.
    page.goto("/no-such-page/")
    page.locator("[data-vr-documentation-toggle]").first.click()
    panel = page.locator("#vr-documentation")
    expect(panel.get_by_role("heading", level=2)).to_have_text(fallback["title"])
    assert help_id(page) == fallback["id"]
    # Signed in: 404 and 403 pages in the staff shell keep the panel open with the fallback.
    sign_in_as("viewer")
    open_help(page)
    assert page.goto("/no-such-page/").status == 404
    expect(panel).to_be_visible()
    expect(panel.get_by_role("heading", level=2)).to_have_text(fallback["title"])
    assert page.goto("/repository/announcements/").status == 403
    expect(panel).to_be_visible()
    expect(panel.get_by_role("heading", level=2)).to_have_text(fallback["title"])
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    )


def test_failed_form_load_keeps_current_help_and_allows_retry(page: Page, sign_in_as):
    sign_in_as("admin")
    page.goto("/repository/announcements/")
    open_help(page)
    original_help = help_id(page)
    path = "/repository/announcements/new/"
    page.route("**" + path, lambda route: route.fulfill(status=503, body="Unavailable"))
    page.get_by_role("link", name="New announcement", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.locator("#vr-form-error")).to_be_visible()
    expect(page.locator("#vr-documentation")).to_be_visible()
    assert help_id(page) == original_help
    page.unroute("**" + path)
    dialog.get_by_role("button", name="Try again", exact=True).click()
    expect(field(dialog, "Title")).to_be_enabled()
    expect(help_article(page)).not_to_have_attribute("data-vr-documentation-id", original_help)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    # The dialog is invisible before Bootstrap reports it hidden, which is when help returns.
    expect(help_article(page)).to_have_attribute("data-vr-documentation-id", original_help)


def test_admin_help_follows_index_users_form_and_resizes(page: Page, tmp_path):
    password = secrets.token_urlsafe(18)
    owner = make_user("e2e_help_owner", password, "admin", superuser=True)
    page.goto("/accounts/login/?next=/admin/")
    sign_in(page, owner.username, password, visit=False)
    expect(page).to_have_url(re.compile(r"/admin/$"))
    page.locator("#header [data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    index_help = help_id(page)
    assert index_help == doc("admin/home")["id"]
    users_path = "/admin/accounts/user/"
    page.locator(f'#content-main a[href="{users_path}"]').first.click()
    expect(panel).to_be_visible()
    assert help_id(page) == doc("admin/users")["id"]
    page.locator("#result_list").get_by_role("link", name=owner.username, exact=True).click()
    expect(panel.get_by_role("heading", level=2)).to_have_text(doc("admin/user-form")["title"])
    # The field reference is collapsed under "All fields and actions"; the item is in it.
    expect(
        panel.locator("[data-vr-help-section] dt").filter(has_text="Groups").first
    ).to_be_attached()
    separator = panel.get_by_role("separator", name="Documentation panel width")
    separator.focus()
    separator.press("Home")
    separator.press("Shift+ArrowLeft")
    assert separator.get_attribute("aria-valuenow") == "400"
    page.reload()
    expect(panel).to_be_visible()
    assert separator.get_attribute("aria-valuenow") == "400"
    container_box = page.locator("#container").bounding_box()
    assert container_box["width"] <= panel.bounding_box()["x"] + 1
    toggle_box = page.locator("#header [data-vr-documentation-toggle]").bounding_box()
    assert toggle_box["x"] + toggle_box["width"] >= container_box["width"] - 41
    page.screenshot(path=str(tmp_path / "admin-desktop.png"))
    page.set_viewport_size(NARROW)
    box = panel.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= NARROW["width"] + 1
    scroller = panel.locator("[data-vr-documentation-content]")
    assert scroller.evaluate("el => el.scrollHeight > el.clientHeight")
    scroller.evaluate("el => el.scrollTop = el.scrollHeight")
    assert scroller.evaluate("el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1")
    assert panel.evaluate("""el => {
      const r = el.getBoundingClientRect();
      return [0.2, 0.6, 0.9].every(fraction =>
        el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height * fraction)));
    }""")
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    expect(panel).to_be_hidden()
    expect(page.locator("#header [data-vr-documentation-toggle]")).to_be_focused()
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    )
    assert page.console_errors == []


def test_closed_help_stays_out_of_live_dom_across_pages_and_forms(page: Page, sign_in_as):
    sign_in_as("admin")
    page.set_viewport_size(NARROW)
    page.goto("/repository/announcements/")
    # A wider font reproduces the toolbar min-content pressure seen in Linux CI
    # without changing the viewport contract.
    page.evaluate("document.body.style.fontFamily = 'Verdana, sans-serif'")
    geometry = page.evaluate("""() => ({
      width: document.documentElement.clientWidth,
      scrollWidth: document.documentElement.scrollWidth,
      toolbar: Array.from(document.querySelector('.vr-topbar').children).map(el => {
        const r = el.getBoundingClientRect();
        return {class: el.className, width: r.width, right: r.right};
      })
    })""")
    assert geometry["scrollWidth"] <= geometry["width"] + 1, geometry
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_hidden()
    expect(help_article(page)).to_have_count(0)
    page.get_by_role("link", name="New announcement", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(field(dialog, "Title")).to_be_focused()
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    )
    expect(help_article(page)).to_have_count(0)
    trigger = dialog.locator("[data-vr-documentation-toggle]")
    trigger.click()
    expect(help_article(page)).to_have_count(1)
    form_help = help_id(page)
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    expect(help_article(page)).to_have_count(0)
    trigger.click()
    assert help_id(page) == form_help
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(help_article(page)).to_have_count(0)
    open_help(page)
    assert help_id(page) != form_help
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    page.reload()
    expect(panel).to_be_hidden()
    expect(help_article(page)).to_have_count(0)
    assert page.console_errors == []
