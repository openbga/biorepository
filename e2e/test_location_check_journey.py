"""8.3 Done means, on the full demonstration: a manager draws ten specimens from the combined
pool of two units, a technician completes the check with one specimen not found and explained,
the manager links a deviation to the check and the check shows it. Completing changes no
location. A viewer reads the results and cannot complete or cancel."""

import re

import pytest
from django.core.management import call_command
from helpers import field, nav, pick, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def dialog(page: Page):
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    return form


def two_units():
    """Two active units whose combined stored pool holds at least ten specimens."""
    from quality import location_check_services as services
    from storage.models import StorageUnit

    units = list(StorageUnit.objects.filter(is_active=True).order_by("code"))
    sized = sorted(units, key=lambda u: -services.stored_pool([u], None).count())
    chosen = sized[:2]
    assert services.stored_pool(chosen, None).count() >= 10
    return chosen


def test_location_check_done_means(page: Page, sign_in_as):
    from quality.models import LocationCheck
    from specimens.models import Specimen

    call_command("seed_demo", full=True, verbosity=0)
    units = two_units()
    seeded = set(LocationCheck.objects.values_list("pk", flat=True))

    # The manager draws ten specimens from the combined pool of two units.
    sign_in_as("manager")
    nav(page, "Location checks")
    page.get_by_role("link", name="New location check", exact=True).first.click()
    form = dialog(page)
    field(form, "Specimens to check").fill("10")
    pick(field(form, "Storage units"), label=[f"{u.code} · {u.name}" for u in units])
    field(form, "Reason for the check").fill("Synthetic quarterly check of two units")
    form.get_by_role("button", name="Draw specimens", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(re.compile(r"LCK-\d+"))
    check = LocationCheck.objects.exclude(pk__in=seeded).get()
    assert check.requested == 10 and len(check.specimens) == 10
    assert {u["code"] for u in check.scope["units"]} == {u.code for u in units}
    check_url = page.url
    positions = {
        row["accession"]: Specimen.objects.get(pk=row["specimen_id"]).occupancy.position_id
        for row in check.specimens
    }
    sign_out(page)

    # The technician records every specimen, one not found; the explanation is required.
    sign_in_as("technician")
    page.goto(check_url)
    page.get_by_role("link", name="Complete check", exact=True).click()
    form = dialog(page)
    missing = check.specimens[-1]["accession"]
    for row in check.specimens:
        result = "not_found" if row["accession"] == missing else "found"
        pick(field(form, f"{row['accession']}: what was found"), result)
    field(form, "Completion reason").fill("Synthetic check at the freezers")
    form.get_by_role("button", name="Complete check", exact=True).click()
    expect(form).to_contain_text("Explain the discrepancy.")
    expect(field(form, "Completion reason")).to_have_value("Synthetic check at the freezers")
    field(form, f"{missing}: explanation").fill("Searched the box and its neighbours (synthetic).")
    form.get_by_role("button", name="Complete check", exact=True).click()
    expect(page).to_have_url(check_url)
    main = page.locator("main")
    expect(main).to_contain_text("Completed")
    expect(main).to_contain_text("Not found")
    expect(main).to_contain_text("Searched the box and its neighbours (synthetic).")
    expect(page.locator(".vr-page-meta")).to_contain_text("Discrepancies")
    check.refresh_from_db()
    assert check.finalization.counts == {"found": 9, "elsewhere": 0, "not_found": 1, "label": 0}
    assert {
        accession: Specimen.objects.get(accession=accession).occupancy.position_id
        for accession in positions
    } == positions  # completing changed no location
    sign_out(page)

    # The manager links a deviation from the check's record; the check shows the link.
    sign_in_as("manager")
    page.goto(check_url)
    page.get_by_role("link", name="New deviation", exact=True).click()
    form = dialog(page)
    expect(form.locator("select[name='location_check']")).to_have_value(str(check.pk))
    field(form, "Title").fill("Synthetic specimen not found at location check")
    field(form, "Description").fill(f"{missing} was not at its recorded position (synthetic).")
    field(form, "Reason").fill("Raised from the location check")
    form.get_by_role("button", name="Create deviation", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(re.compile(r"DEV-\d+"))
    deviation_number = page.get_by_role("heading", level=1).text_content().strip().split()[0]
    expect(page.locator(".vr-page-meta")).to_contain_text(check.number)
    page.get_by_role("link", name=check.number).first.click()
    expect(page).to_have_url(check_url)
    deviations = page.locator("#deviations-heading").locator("xpath=ancestor::section[1]")
    expect(deviations).to_contain_text(deviation_number)
    sign_out(page)

    # A viewer reads the results and the link, with no way to complete or cancel.
    sign_in_as("viewer")
    page.goto(check_url)
    expect(page.locator("main")).to_contain_text("Not found")
    expect(page.locator("main")).to_contain_text(deviation_number)
    expect(page.get_by_role("link", name="Complete check", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="New deviation", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Cancel check", exact=True)).to_have_count(0)
    assert page.request.get(check_url + "complete/").status == 403
    assert page.console_errors == []
