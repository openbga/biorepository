"""8.4 on the full demonstration: the manager defines a quality control test, a technician
records a result on a plasma specimen, the manager corrects it with a reason (the record shows the
new value with the earlier version in its history) and then withdraws it. A viewer reads the
results and is refused the forms. The record reads at 390 px in the dark theme too, and its
quality control tables fit their card at desktop widths."""

import csv
import io
import re
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import NARROW
from django.core.management import call_command
from django.db.models import Count
from helpers import field, nav, pick, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

QC_TABLES = "table[aria-labelledby='qc-heading'], table[aria-labelledby='qc-history-heading']"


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


def qc_fit(page: Page):
    """How far each quality control table on the record scrolls sideways (measured as
    e2e/table_fit.js does), and the Correct and Withdraw buttons that lie outside its card."""
    page.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
    hidden = page.evaluate(
        """selector => [...document.querySelectorAll(selector)].flatMap(table => {
            const card = table.closest('.vr-table-wrap').getBoundingClientRect();
            return [...table.querySelectorAll('a.btn')].filter(b => {
                const r = b.getBoundingClientRect();
                return r.left < card.left - 1 || r.right > card.right + 1;
            }).map(b => b.textContent.trim());
        })""",
        QC_TABLES,
    )
    widths = page.evaluate(
        "selector => [...document.querySelectorAll(selector)].map(t => t.closest('.vr-table-wrap')"
        ".scrollWidth - t.closest('.vr-table-wrap').clientWidth)",
        QC_TABLES,
    )
    return widths, hidden


def test_the_records_quality_control_tables_fit_their_card(page: Page, sign_in_as):
    """The seeded DNA extracts with the widest rows: an earlier measurement with its own actions,
    and an external laboratory with its reference. A later measurement makes the external
    laboratory's result an earlier measurement with actions, beside another earlier one from a
    laboratory with a long name, so its "by" line must wrap (#167). At 1440 and 1280 neither
    table scrolls and every action shows, for a manager and a viewer; at 390 the Test cell wraps
    so the result and its unit stay on the first screen."""
    from accounts.models import User
    from quality import qc_services
    from quality.models import QualityResult, QualityResultVersion

    call_command("seed_demo", full=True, verbosity=0)
    seeded = QualityResultVersion.objects.exclude(external_lab="").order_by("pk").first()
    technician = User.objects.get(username="demo_technician")
    for when, lab, value in (
        (seeded.measured_at + timedelta(hours=2), "", "37.1"),
        (
            seeded.measured_at - timedelta(hours=1),
            "Example Regional Nucleic Acid Quality Reference Laboratory (synthetic) North",
            "35.9",
        ),
    ):
        qc_services.record_result(
            actor=technician,
            specimen_id=seeded.result.specimen_id,
            test_id=seeded.result.test_id,
            values={
                "value": value,
                "measured_at": when,
                "performed_by": None if lab else technician,
                "external_lab": lab,
                "external_reference": "EXT-SYN-0099" if lab else "",
                "method": "Fluorometric assay",
            },
        )
    remeasured = (
        QualityResult.objects.values("specimen_id", "test_id")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
        .order_by("specimen_id")
        .first()["specimen_id"]
    )
    external = (
        QualityResultVersion.objects.exclude(external_lab="")
        .order_by("pk")
        .first()
        .result.specimen_id
    )
    for role in ("manager", "viewer"):
        sign_in_as(role)
        for specimen in (remeasured, external):
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"/specimens/{specimen}/")
            for width in (1440, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_timeout(100)
                widths, hidden = qc_fit(page)
                assert len(widths) == 2, widths
                assert max(widths) <= 1, f"{role} @{width}: QC tables scroll {widths}"
                assert hidden == [], f"{role} @{width}: actions off the card: {hidden}"
            page.set_viewport_size(NARROW)
            page.wait_for_timeout(100)
            result_right = page.evaluate(
                "() => document.querySelector(\"table[aria-labelledby='qc-heading'] tbody "
                'td.text-end").getBoundingClientRect().right'
            )
            assert result_right <= NARROW["width"], f"{role} @390: result ends at {result_right}"
        sign_out(page)
    assert page.console_errors == []


def test_results_show_when_allocating_and_the_register_filters_and_exports(page: Page, sign_in_as):
    """8.4 part 2 (#136): on the full demonstration the manager opens the approved request
    awaiting allocation; its plasma candidate shows its recorded result beside the stock and is
    allocated as before. In the register the manager filters one numeric test by a value range
    within its unit and exports the CSV."""
    from distribution.models import Allocation, SpecimenRequest
    from specimens.models import Specimen

    call_command("seed_demo", full=True, verbosity=0)
    awaiting = SpecimenRequest.objects.get(title="Cohort A reference specimens (synthetic)")
    sign_in_as("manager")
    page.goto(f"/distribution/requests/{awaiting.pk}/")
    page.get_by_role("link", name="Allocate", exact=True).first.click()
    form = dialog(page)
    expect(form).to_contain_text("Latest quality control")
    row = form.locator("#candidates-grid tbody tr", has_text="Hemolysis grade").first
    expect(row).to_contain_text("None visible")
    expect(row).to_contain_text("1 mL")
    accession = row.locator("th a").inner_text()
    reference = Specimen.objects.get(accession=accession).procedure_reference
    assert reference
    for detail in ("VENOUS", "EDTA", "SYN-A", reference, "Baseline"):
        expect(row).to_contain_text(detail)
    choose = row.get_by_role("checkbox")
    expect(choose).to_be_enabled()
    choose.check()
    field(form, "Reason").fill("Allocated for the reference request (synthetic)")
    form.get_by_role("button", name="Allocate", exact=True).click()
    expect(page.locator("main")).to_contain_text("Allocated 1 specimen")
    allocated = Allocation.objects.get(item__request=awaiting)
    assert allocated.specimen.accession == accession

    nav(page, "Quality control results")
    expect(page.locator("main")).to_contain_text("Hemolysis grade")
    pick(field(page, "Test"), label="DNA concentration DNA-CONC")
    page.get_by_role("button", name="More filters").click()
    pick(field(page, "Unit"), label="ng/µL")
    field(page, "Value from").fill("40")
    field(page, "Value to").fill("100")
    page.get_by_role("button", name="Apply", exact=True).click()
    table = page.locator("table[data-vr-grid='quality.qc_results'] tbody")
    expect(table.locator("tr")).to_have_count(3)  # 48.2, 74.9 and 95.6 ng/µL
    expect(table).not_to_contain_text("112.0")
    expect(table).not_to_contain_text("A260")
    with page.expect_download() as info:
        page.get_by_role("link", name="Export CSV").click()
    text = Path(info.value.path()).read_text(encoding="utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert sorted(row["Result"] for row in rows) == ["48.2", "74.9", "95.6"]
    assert {row["Unit"] for row in rows} == {"ng/µL"}
    assert page.console_errors == []


TABLE_FIT = (Path(__file__).parent / "table_fit.js").read_text()
# How much of the "Cannot be allocated" column the candidates grid shows inside its card.
REASON_SHOWN = """() => {
  const wrap = document.querySelector('#candidates-grid').closest('.vr-table-wrap');
  const box = wrap.getBoundingClientRect();
  const th = [...wrap.querySelectorAll('thead th')]
    .find(h => h.textContent.trim() === 'Cannot be allocated');
  const r = th.getBoundingClientRect();
  return {
    scroll: wrap.scrollWidth - wrap.clientWidth,
    shown: Math.min(r.right, box.right) - Math.max(r.left, box.left),
    width: r.width,
  };
}"""


def register_fits(page: Page, path: str, widths, text: str):
    page.set_viewport_size({"width": widths[0], "height": 900})
    page.goto(path)
    expect(page.locator("main")).to_contain_text(text)
    for width in widths:
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(100)
        if width >= 1366:
            headers = page.locator("table[data-vr-grid='quality.qc_results'] thead th:visible")
            expect(headers).to_have_count(9)
        for table in page.evaluate(TABLE_FIT):
            assert table["scroll"] <= 1 and table["lines"] <= 2, f"{path} @{width}: {table}"


def test_long_test_names_and_listed_values_wrap_in_the_register_and_when_allocating(
    page: Page, sign_in_as
):
    """#171 review: a listed value wraps in the register, where a number keeps its unit on one
    line, so the register stays within the list rule (no sideways scroll, at most two lines a row)
    at 1440, 1366 and 1280 beside the seeded rows, even with all nine columns visible at the
    two wider sizes. When allocating, a long test name and listed value (66 and 41 characters)
    wrap in their cell, so the reason a candidate cannot be allocated stays in view: at least the
    134 px it showed before the column was added at the dialog's default size, and the whole grid
    without scrolling maximized."""
    from django.utils import timezone

    from accounts.models import User
    from distribution import queries as distribution_queries
    from distribution.models import SpecimenRequest
    from quality import qc_services

    call_command("seed_demo", full=True, verbosity=0)
    manager = User.objects.get(username="demo_manager")
    technician = User.objects.get(username="demo_technician")
    awaiting = SpecimenRequest.objects.get(title="Cohort A reference specimens (synthetic)")
    item = awaiting.items.order_by("line").first()
    candidates, _ = distribution_queries.candidates(
        actor=manager, request_id=awaiting.pk, item_id=item.pk, limit=50
    )
    candidate = next(c.specimen for c in candidates if not c.blockers)
    for code, name, value in (
        ("TUBE-INSP", "Tube and cap seal inspection", "Seal intact, label faded"),
        (
            "TUBE-LONG",
            "Visual inspection of tube integrity, label and cap seal (sample 1)",
            "Cap seal intact, label legible (sample 1)",
        ),
    ):
        test = qc_services.save_test(
            actor=manager,
            values={"code": code, "name": name, "kind": "choice", "choices": value},
        )
        qc_services.record_result(
            actor=technician,
            specimen_id=candidate.pk,
            test_id=test.pk,
            values={
                "choice": value,
                "measured_at": timezone.now() - timedelta(hours=1),
                "performed_by": technician,
            },
        )
        if code == "TUBE-INSP":
            # The register beside every seeded row, before the 66-character name joins it.
            sign_in_as("manager")
            register_fits(page, "/quality/results/", (1440, 1366, 1280), "Seal intact, label faded")
    # The long label and the seeded external laboratory share the full register.
    register_fits(page, "/quality/results/", (1440, 1366, 1280), "Cap seal intact, label legible")
    filtered = f"/quality/results/?q={candidate.accession}"
    register_fits(page, filtered, (1440, 1280), "Cap seal intact, label legible")

    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"/distribution/requests/{awaiting.pk}/")
    page.get_by_role("link", name="Allocate", exact=True).first.click()
    form = dialog(page)
    expect(form.locator("#candidates-grid")).to_contain_text("Cap seal intact, label legible")
    for width in (1440, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(150)
        reason = page.evaluate(REASON_SHOWN)
        assert reason["shown"] >= 134, f"default @{width}: {reason}"
    page.set_viewport_size({"width": 1440, "height": 900})
    form.locator("[data-vr-form-maximize]").click()
    for width in (1440, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(150)
        reason = page.evaluate(REASON_SHOWN)
        assert reason["scroll"] <= 1, f"maximized @{width}: {reason}"
    assert page.console_errors == []
