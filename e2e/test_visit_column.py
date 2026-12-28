"""Use the recorded study visit to select labels when every visit label is identical."""

from django.urls import reverse
from helpers import column_headers, column_values, sign_in
from playwright.sync_api import Page, expect

from core.models import UserPreference
from distribution.tests.test_study_visits import specimens_across_studies
from specimens.tests import conftest as fixtures

people = fixtures.people
world = fixtures.world


def test_select_specimens_by_recorded_visit(page: Page, people, world):
    _, _, parent, aliquot, _ = specimens_across_studies(people, world)
    viewer = people["viewer"]
    # A saved layout from before Study visit was available.
    UserPreference.objects.create(
        user=viewer,
        key="grid:specimens.specimens:v2",
        value={
            "order": [
                "status",
                "type",
                "quantity",
                "participant",
                "location",
                "custodian",
                "collected_at",
                "visit_label",
            ],
            "hidden": ["location", "custodian", "collected_at"],
        },
    )
    sign_in(page, viewer.username, fixtures.PASSWORD)
    query = {"participant": world.participant.code, "visit_label": "Month 6", "sort": "accession"}
    page.goto(reverse("specimens:specimen-list", query=query))
    columns = page.get_by_role("button", name="Columns", exact=True)
    expect(columns).to_be_visible()
    assert column_values(page, "Visit label") == ["Month 6"] * 4
    assert "Study visit" not in column_headers(page)

    columns.click()
    dialog = page.get_by_role("dialog", name="Columns")
    dialog.get_by_role("checkbox", name="Study visit", exact=True).check()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    assert column_values(page, "Study visit") == ["—", "SYN-A · M6", "SYN-A · M6", "SYN-B · M6"]
    assert column_values(page, "Visit label") == ["Month 6"] * 4

    for row in page.get_by_role("row").filter(has_text="SYN-A · M6").all():
        row.get_by_role("checkbox").check()
    page.get_by_role("button", name="Print labels").click()
    expect(page.locator("main .vr-id a")).to_have_text([parent.accession, aliquot.accession])
