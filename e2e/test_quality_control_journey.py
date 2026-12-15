"""8.4 part 1 on the full demonstration: the manager defines a quality control test, a technician
records a result on a plasma specimen, the manager corrects it with a reason (the record shows the
new value with the earlier version in its history) and then withdraws it. A viewer reads the
results and is refused the forms. The record reads at 390 px in the dark theme too."""

import re

import pytest
from conftest import NARROW
from django.core.management import call_command
from helpers import field, nav, pick, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def dialog(page: Page):
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    return form


def results_panel(page: Page):
    return page.locator("#qc-heading").locator("xpath=ancestor::section[1]")


def test_define_record_correct_and_withdraw_a_result(page: Page, sign_in_as):
    from quality.models import QualityResult, QualityTest
    from specimens.models import Specimen

    call_command("seed_demo", full=True, verbosity=0)
    seeded = set(QualityResult.objects.values_list("pk", flat=True))
    plasma = (
        Specimen.objects.filter(specimen_type__code="PLASMA", status="available")
        .exclude(pk__in=QualityResult.objects.values("specimen_id"))
        .order_by("accession")
        .first()
    )
    record_url = f"/specimens/{plasma.pk}/"

    # The manager defines a numeric test with its unit and decimal places.
    sign_in_as("manager")
    nav(page, "Quality control tests")
    expect(page.locator("main")).to_contain_text("DNA-CONC")
    page.get_by_role("link", name="New quality control test", exact=True).first.click()
    form = dialog(page)
    field(form, "Code").fill("protein")
    field(form, "Name").fill("Total protein (synthetic)")
    pick(field(form, "Result type"), "numeric")
    field(form, "Unit").fill("g/L")
    field(form, "Decimal places").fill("1")
    form.get_by_role("button", name="Create test", exact=True).click()
    expect(page.locator("main")).to_contain_text("PROTEIN")
    test = QualityTest.objects.get(code="PROTEIN")
    sign_out(page)

    # The technician records a result on a plasma specimen; extra decimal places are refused.
    sign_in_as("technician")
    page.goto(record_url)
    expect(results_panel(page)).to_contain_text("No quality control results")
    results_panel(page).get_by_role("link", name="Record result").click()
    form = dialog(page)
    pick(field(form, "Test"), str(test.pk))
    field(form, "Value").fill("68.25")
    field(form, "Method or instrument").fill("Analyzer A-1 (synthetic)")
    form.get_by_role("button", name="Record result", exact=True).click()
    expect(form).to_contain_text("at most 1 decimal place")
    expect(field(form, "Value")).to_have_value("68.25")
    field(form, "Value").fill("68.2")
    form.get_by_role("button", name="Record result", exact=True).click()
    expect(page).to_have_url(re.compile(re.escape(record_url)))
    expect(results_panel(page)).to_contain_text("68.2 g/L")
    expect(results_panel(page).get_by_role("link", name=re.compile("^Correct"))).to_have_count(0)
    result = QualityResult.objects.exclude(pk__in=seeded).get()
    assert result.specimen_id == plasma.pk and str(result.current.value) == "68.200000"
    sign_out(page)

    # The manager corrects it with a reason: the new value shows, the earlier one is in history.
    sign_in_as("manager")
    page.goto(record_url)
    results_panel(page).get_by_role("link", name=re.compile("^Correct")).click()
    form = dialog(page)
    expect(field(form, "Value")).to_have_value("68.2")
    field(form, "Value").fill("62.8")
    field(form, "Reason for the correction").fill("Digits transposed (synthetic)")
    form.get_by_role("button", name="Correct result", exact=True).click()
    expect(results_panel(page)).to_contain_text("62.8 g/L")
    expect(results_panel(page)).to_contain_text("Corrected")
    history = page.locator("#qc-history-heading").locator("xpath=ancestor::*[self::details][1]")
    history.locator("summary").click()
    expect(history).to_contain_text("68.2 g/L")
    expect(history).to_contain_text("Digits transposed (synthetic)")

    # Then withdraws it: no latest result remains, its versions stay.
    results_panel(page).get_by_role("link", name=re.compile("^Withdraw")).click()
    form = dialog(page)
    field(form, "Reason for withdrawal").fill("Recorded on the wrong tube (synthetic)")
    form.get_by_role("button", name="Withdraw result", exact=True).click()
    expect(results_panel(page)).to_contain_text("No current results")
    result.refresh_from_db()
    assert result.is_withdrawn and result.versions.count() == 3
    sign_out(page)

    # A viewer reads the record without actions and is refused the forms on the server.
    sign_in_as("viewer")
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    page.goto(record_url)
    expect(results_panel(page)).to_be_visible()
    expect(results_panel(page).get_by_role("link", name="Record result")).to_have_count(0)
    assert page.request.get(f"/quality/results/record/{plasma.pk}/").status == 403
    assert page.request.get(f"/quality/results/{result.pk}/correct/").status == 403
    assert page.request.get(f"/quality/tests/{test.pk}/edit/").status == 403
    assert page.console_errors == []
