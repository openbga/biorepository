"""Browse as a viewer and extend a layout as a manager on the same map."""

import re

from helpers import field, nav, pick
from playwright.sync_api import Page, expect


def test_follow_box_and_wells(page: Page, sign_in_as):
    sign_in_as("viewer")
    page.set_viewport_size({"width": 1920, "height": 1080})
    nav(page, "Storage map")
    rack = page.locator("#map-layout")
    box = page.locator("#map-box")
    assert page.get_by_role("main").evaluate(
        "el => el.offsetWidth === document.documentElement.clientWidth"
    )
    # In 3D the selected box projects forward. In Flat it lines up with its neighbour.
    selected = rack.locator(".vr-map-slot[aria-current]")
    offset = """el => {
        const other = el.parentElement.querySelector('.vr-map-slot:not([aria-current])');
        return el.getBoundingClientRect().top - other.getBoundingClientRect().top;
    }"""
    assert selected.evaluate(offset) > 0
    rack.get_by_role("link", name="Flat").click()
    assert selected.evaluate(offset) == 0
    pick(field(page, "Find a box"), label="BOX-003")
    page.get_by_role("button", name="Locate").click()
    expect(rack.get_by_role("link", name="Flat")).to_have_attribute("aria-current", "true")
    expect(selected).to_contain_text("BOX-003")
    expect(box.get_by_role("heading")).to_contain_text("BOX-003")
    wells = box.get_by_role("grid")
    expect(wells.locator('a[tabindex="0"]')).to_have_count(1)
    box.get_by_role("link", name=re.compile("First free")).click()
    page.keyboard.press("Control+Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowRight")
    expect(wells.get_by_role("link", name=re.compile(r"^B2\s*,"))).to_be_focused()
    expect(box.locator("[data-well-label]")).to_have_text("B2")
    page.keyboard.press("Control+End")
    expect(wells.get_by_role("link", name=re.compile(r"^I9\s*, blocked"))).to_be_focused()
    expect(box.locator("[data-well-state]")).to_have_text("Blocked")
    page.keyboard.press("Enter")
    expect(page.locator(":target")).to_contain_text("I9")

    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_role("main").get_by_role("link", name="Storage map", exact=True).click()
    expect(box.get_by_role("heading")).to_contain_text("BOX-003")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Change", exact=True).click()
    page.locator("#map-units").get_by_role("link", name=re.compile("MF-01")).click()
    expect(rack.get_by_role("heading")).to_contain_text("MF-01")
    expect(box).to_contain_text("No box selected")
    assert not page.console_errors


def test_extend_layout_in_place(page: Page, sign_in_as):
    sign_in_as("manager")
    nav(page, "Storage map")
    rack = page.locator("#map-layout")
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Edit layout").click()
    rack.get_by_role("link", name="Edit slots for T-01", exact=True).click()
    expect(field(dialog, "Node slots")).to_have_value("3")
    field(dialog, "Node slots").fill("4")
    field(dialog, "Reason for the change").fill("Add a demonstration shelf")
    dialog.get_by_role("button", name="Save changes").click()

    rack.get_by_role("link", name="Add shelf to T-01 in slot 4").click()
    expect(field(dialog, "Slot")).to_have_value("4")
    field(dialog, "Code").fill("TEST-NEW-SHELF")
    field(dialog, "Name").fill("Example shelf")
    field(dialog, "Box slots").fill("2")
    dialog.get_by_role("button", name="Create rack or shelf").click()

    rack.get_by_role("link", name="Edit slots for TEST-NEW-SHELF").click()
    field(dialog, "Box slots").fill("3")
    field(dialog, "Reason for the change").fill("Fitted a third holder")
    dialog.get_by_role("button", name="Save changes").click()
    rack.get_by_role("link", name="Slot 3 Add box to TEST-NEW-SHELF").click()
    expect(field(dialog, "Box slot")).to_have_value("3")
    pick(field(dialog, "Container type"), index=1)
    field(dialog, "Code").fill("TEST-MAP-BOX")
    dialog.get_by_role("button", name="Create box", exact=True).click()
    expect(page.locator("#map-box").get_by_role("heading")).to_contain_text("TEST-MAP-BOX")
    page.get_by_role("link", name="Done editing").click()
    expect(rack.get_by_role("link", name="Edit slots for TEST-NEW-SHELF")).to_have_count(0)
    expect(rack.locator(".vr-map-slot[aria-current]")).to_contain_text("TEST-MAP-BOX")
    assert not page.console_errors
