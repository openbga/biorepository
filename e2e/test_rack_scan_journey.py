"""Apply a synthetic rack scan from the box record and review the help alongside it."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from specimens.tests import conftest as specimen_fixtures
from specimens.tests.conftest import PASSWORD, catalogue, check_out, register
from specimens.tests.test_rack_scan import identifier, upload

pytestmark = pytest.mark.django_db(transaction=True)
people = specimen_fixtures.people
world = specimen_fixtures.world


def test_review_and_save_scan_in_the_box_dialog(page, people, world):
    tech = people["technician"]
    kind = catalogue(people["manager"], "identifier_kind", code="TUBE", name="Tube barcode")
    specimen = register(tech, world)
    out = register(tech, world, position=world.position("B2"))
    check_out(tech, out, tech)
    identifier(tech, specimen, kind, "SYNTHETIC-TUBE-001")
    file = upload(
        world.box, {"A1": "SYNTHETIC-TUBE-001", "A2": out.accession, "A3": "SYNTHETIC-UNKNOWN"}
    )
    sign_in(page, tech.username, PASSWORD)
    box_url = reverse("storage:box-detail", args=[world.box.pk])
    page.goto(box_url)
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("link", name="Store from a scan file", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    dialog.locator("input[name=scanner_file]").set_input_files(
        {"name": file.name, "mimeType": "text/csv", "buffer": file.read()}
    )
    dialog.get_by_role("button", name="Preview scan", exact=True).click()
    expect(dialog.get_by_role("table")).to_contain_text(specimen.accession)
    expect(dialog.get_by_role("table")).to_contain_text("Unknown code")
    expect(dialog.get_by_role("link", name="Start a box audit")).to_be_visible()
    assert specimen.occupancy.position_id is None
    dialog.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_be_visible()
    expect(help_panel).to_contain_text("Same answer for all")
    help_panel.get_by_role("button", name="Close documentation", exact=True).click()

    pick(field(dialog, "Same answer for all"), "no")
    dialog.get_by_role("button", name="Apply to all", exact=True).click()
    expect(dialog.locator('select[name="thaw_3"]')).to_have_value("no")
    dialog.get_by_role("button", name="Save scan", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(box_url)
    expect(page.locator("#box-grid")).to_be_visible()
    specimen.occupancy.refresh_from_db()
    out.occupancy.refresh_from_db()
    assert specimen.occupancy.position.label == "A1"
    assert out.occupancy.position.label == "A2"
