"""The product's first journey in the browser (docs/product.md), from registration to disposal.

Storage is defined through the storage services (its own journey covers those pages). A
technician registers a specimen, prints its label, stores it, finds it from the top bar, checks
it out, splits two stored aliquots, checks it back in with an observed thaw; the box then moves
with its contents; the technician requests disposal and another person holding the disposal
approval permission approves and records it. The record keeps every step in its history.
"""

import csv
import io
import re
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from conftest import NARROW
from django.contrib.auth.models import Permission
from django.utils import timezone
from helpers import (
    field,
    make_user,
    nav,
    pdf_text,
    pick,
    save_download,
    sign_in,
    sign_out,
)
from playwright.sync_api import Page, expect

from core.timezones import format_recorded_time
from specimens import importing
from specimens import services as specimen_services
from specimens.models import (
    Collection,
    Participant,
    QuantityUnit,
    Specimen,
    SpecimenContainerType,
    SpecimenType,
)
from specimens.queries import time_out_of_storage
from storage import services
from storage.models import Box, StorageGate

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "e2e-Specimens-pass-1"


def build_world(manager):
    site = services.create_site(
        actor=manager, code="EXAMPLE", name="Example site", timezone="America/New_York"
    )
    room = services.create_room(actor=manager, site_id=site.pk, code="CRYO", name="Cryo room")
    cls = services.save_storage_catalogue(
        actor=manager,
        kind="class",
        object_id=None,
        expected_revision=None,
        values={"code": "CRYOGENIC", "name": "Cryogenic", "description": ""},
        reason="",
    )
    unit = services.create_unit(
        actor=manager,
        room_id=room.pk,
        code="VP-01",
        name="Tank VP-01",
        storage_class_id=cls.pk,
        technology="ln2_vapor",
        nominal_temperature=Decimal("-160.00"),
    )
    shelves = []
    for number in (1, 2):
        tower = services.create_node(
            actor=manager,
            unit_id=unit.pk,
            parent_id=None,
            code=f"T-0{number}",
            name=f"Tower {number}",
            kind="tower",
            slot=number,
            child_slots=1,
            box_slots=0,
        )
        shelves.append(
            services.create_node(
                actor=manager,
                unit_id=unit.pk,
                parent_id=tower.pk,
                code=f"T-0{number}-S1",
                name="Shelf 1",
                kind="shelf",
                slot=1,
                child_slots=0,
                box_slots=1,
            )
        )
    grid = services.save_storage_catalogue(
        actor=manager,
        kind="container_type",
        object_id=None,
        expected_revision=None,
        values={
            "code": "GRID-9X9",
            "name": "9 x 9",
            "rows": 9,
            "columns": 9,
            "label_scheme": "alpha_numeric",
            "fill_order": "row_major",
        },
        reason="",
    )
    box = services.create_box(
        actor=manager,
        node_id=shelves[0].pk,
        code="BOX-001",
        name="Box 1",
        slot=1,
        container_type_id=grid.pk,
    )

    def catalogue(kind, **values):
        return specimen_services.save_specimen_catalogue(
            actor=manager,
            kind=kind,
            object_id=None,
            expected_revision=None,
            values=values,
            reason="",
        )

    ml = catalogue("unit", code="mL", name="millilitre", dimension="volume", fractional=True)
    catalogue("specimen_type", code="PLASMA", name="Plasma")
    catalogue(
        "container_type",
        code="CRYOVIAL-2ML",
        name="Cryovial 2 mL",
        nominal_capacity="2",
        capacity_unit=ml.pk,
    )
    catalogue("participant", code="P-000123")
    catalogue("collection", code="DEMO", name="Demonstration collection")
    return box, shelves[1]


def dialog(page: Page):
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    return form


def submit(scope, name):
    """Submit a dialog form and wait until it closes (an error keeps it open: show why)."""
    scope.get_by_role("button", name=name, exact=True).click()
    try:
        expect(scope).to_be_hidden()
    except AssertionError:
        raise AssertionError(f"The {name!r} dialog stayed open:\n{scope.inner_text()}") from None


def assert_row_errors_in_view(form):
    """After a refused save at 390 px each row's error wraps in view, light and dark: the entry
    grid does not scroll sideways and no error runs past the screen's edge."""
    page = form.page
    grid = form.locator("#into-box-grid")
    errors = grid.locator(".vr-field-errors")
    expect(errors.first).to_be_visible()
    theme = page.evaluate("document.documentElement.getAttribute('data-bs-theme')")
    try:
        for shown in ("light", "dark"):
            page.evaluate("t => document.documentElement.setAttribute('data-bs-theme', t)", shown)
            assert grid.locator("xpath=..").evaluate("w => w.scrollWidth - w.clientWidth") <= 0
            for index in range(errors.count()):
                bounds = errors.nth(index).bounding_box()
                assert bounds and bounds["x"] >= 0
                assert bounds["x"] + bounds["width"] <= NARROW["width"], errors.nth(
                    index
                ).inner_text()
    finally:
        page.evaluate("t => document.documentElement.setAttribute('data-bs-theme', t)", theme)


def choose_position(scope, box, label, index=None):
    boxes = (
        scope.get_by_label(re.compile(r"^Box\s*\*?$"))
        if index is None
        else scope.locator(f"select[name='children-{index}-box']")
    )
    pick(boxes, value=str(box.pk))
    labels = (
        scope.get_by_label(re.compile(r"^Position\s*\*?$"))
        if index is None
        else (scope.locator(f"input[name='children-{index}-position_label']"))
    )
    labels.fill(label)


def record_action(page: Page, name: str):
    """A record action: a header button, or an item of the header's More menu."""
    header = page.locator(".vr-page-actions")
    direct = header.get_by_role("link", name=name, exact=True)
    if direct.count():
        direct.first.click()
        return
    header.get_by_role("button", name="More").click()
    header.get_by_role("link", name=name, exact=True).click()


def test_first_journey_from_registration_to_disposal(page: Page, tmp_path, transactional_db):
    manager = make_user("specimens_manager", PASSWORD, "manager")
    tech = make_user("specimens_tech", PASSWORD, "technician")
    approver = make_user("specimens_approver", PASSWORD, "technician")
    approver.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="approve_disposal")
    )
    box, other_shelf = build_world(manager)

    # Register.
    sign_in(page, tech.username, PASSWORD)
    nav(page, "Specimens")
    expect(page.get_by_role("heading", level=1, name="Specimens")).to_be_visible()
    page.locator(".vr-page-actions").get_by_role("link", name="Register specimen").click()
    form = dialog(page)
    pick(field(form, "Specimen type"), label="PLASMA · Plasma")
    pick(field(form, "Specimen container"), label="CRYOVIAL-2ML · Cryovial 2 mL")
    field(form, "Amount").fill("2.000000")
    pick(field(form, "Unit"), label="mL")
    pick(field(form, "Participant"), label="P-000123")
    pick(field(form, "Collection"), label="DEMO")
    collected_at = "2025-11-02T01:30:00.123456-04:00"
    field(form, "Collected").fill(collected_at)
    field(form, "Registered").fill(collected_at)
    submit(form, "Register specimen")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text(re.compile(r"^VP-\d{6,}$"))
    accession = heading.inner_text().strip()
    specimen = Specimen.objects.get(accession=accession)
    assert specimen.collected_at == datetime.fromisoformat(collected_at)
    assert specimen.quantity_on_hand == Decimal("2") and specimen.participant.code == "P-000123"

    # Label: preview, then the PDF carries the ID.
    record_action(page, "Print label")
    expect(page.get_by_role("heading", level=1)).to_contain_text("label", ignore_case=True)
    href = page.get_by_role("link", name="Download PDF").get_attribute("href")
    response = page.request.get(href)
    assert response.ok and response.body().startswith(b"%PDF")
    target = tmp_path / "labels.pdf"
    target.write_bytes(response.body())
    assert accession in pdf_text(target)
    page.go_back()

    # Store it, then find it by scanning (typing) the ID in the top bar.
    record_action(page, "Place in storage")
    form = dialog(page)
    choose_position(form, box, "A1")
    field(form, "Placed at").fill("2025-11-02T01:35:00.123456-04:00")
    submit(form, "Place in storage")
    expect(page.locator(".alert-success")).to_contain_text(accession)
    page.goto("/")
    page.locator("#vr-lookup-q").fill(f"  {accession.lower()} ")
    page.locator("#vr-lookup-q").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(accession)

    # Check out (time out of storage starts), split two stored aliquots, check back in.
    record_action(page, "Record check-out")
    form = dialog(page)
    field(form, "Destination").fill("Processing bench 2")
    field(form, "Reason").fill("Aliquoting")
    out_field = field(form, "Checked out at")
    too_early = "2025-11-02T01:35:00.123455-04:00"
    out_field.fill(too_early)
    form.get_by_role("button", name="Record check-out", exact=True).click()
    expect(out_field).to_have_attribute("aria-invalid", "true")
    expect(out_field).to_have_value(too_early)
    expect(form.locator("#id_occurred_at_error")).to_contain_text("earlier")
    expect(field(form, "Destination")).to_have_value("Processing bench 2")
    checked_out = "2025-11-02T01:35:00.123457-04:00"
    out_field.fill(checked_out)
    submit(form, "Record check-out")
    expect(page.locator(".vr-page-meta .is-warm")).to_contain_text("Out of storage")
    expect(page.locator('.vr-page-meta .vr-clock[data-state="running"]')).to_be_visible()

    record_action(page, "Make aliquots or derivatives")
    form = dialog(page)
    field(form, "Taken from the parent").fill("1")
    form.locator("input[name='children-0-quantity']").fill("0.5")
    form.locator("input[name='children-1-quantity']").fill("0.5")
    choose_position(form, box, "B1", index=0)
    choose_position(form, box, "B2", index=1)
    field(form, "Reason").fill("Aliquoting")
    field(form, "Made at").fill("2025-11-02T01:45:00-04:00")
    submit(form, "Record split")
    expect(page.get_by_role("heading", level=1)).to_have_text(accession)
    children = list(specimen.children.order_by("accession"))
    assert len(children) == 2 and all(c.occupancy.position_id for c in children)

    record_action(page, "Record check-in")
    form = dialog(page)
    choose_position(form, box, "A1")
    form.get_by_label("Yes, a thaw was observed").check()
    checked_in = "2025-11-02T01:35:00.123458-05:00"
    field(form, "Checked in at").fill(checked_in)
    field(form, "Reason").fill("Returned after aliquoting")
    submit(form, "Record check-in")
    facts = page.locator("dl.vr-facts")
    expect(facts).to_contain_text("1 mL")
    specimen.refresh_from_db()
    assert specimen.open_checkout_id is None
    custody = page.get_by_role("region", name="Custody events")
    for instant in (checked_out, checked_in):
        label = format_recorded_time(
            datetime.fromisoformat(instant), timezone.get_default_timezone()
        )
        expect(custody.get_by_text(label, exact=True)).to_be_visible()
    assert time_out_of_storage(specimen).total == timedelta(hours=1, microseconds=1)

    # The box moves to the other tower with its three specimens in one event.
    box.refresh_from_db()
    services.move_container(
        actor=tech,
        kind="box",
        object_id=box.pk,
        expected_revision=box.revision,
        expected_gate_revision=StorageGate.objects.get(pk=1).revision,
        target_kind="node",
        target_id=other_shelf.pk,
        target_slot=1,
        occurred_at=timezone.now(),
        reason="Consolidating towers",
    )
    page.reload()
    expect(facts).to_contain_text("T-02")

    # Disposal: requested by the technician, approved and recorded by another person.
    record_action(page, "Request disposal")
    form = dialog(page)
    field(form, "Method").fill("Autoclave, then clinical waste")
    field(form, "Destination").fill("Biohazard waste stream")
    field(form, "Reason").fill("Study closed (synthetic)")
    submit(form, "Request disposal")
    sign_out(page, r"specimens_tech")

    sign_in(page, approver.username, PASSWORD)
    expect(page.get_by_role("heading", level=1, name="Bench dashboard")).to_be_visible()
    page.get_by_role("link", name="Disposal requests awaiting my approval", exact=True).click()
    export = page.get_by_role("link", name="Export CSV", exact=True)
    expect(page.get_by_label("Awaiting my approval", exact=True)).to_be_checked()
    data = save_download(page, export.click, tmp_path / "disposal-requests.csv")
    rows = list(csv.DictReader(io.StringIO(data.decode(), newline="")))
    assert [(row["Specimen"], row["State"], row["Decided by"]) for row in rows] == [
        (accession, "Awaiting approval", "")
    ]
    page.get_by_role("link", name=re.compile(r"^Request \d{4}-")).first.click()
    page.locator(".vr-page-actions").get_by_role("link", name="Approve disposal").click()
    form = dialog(page)
    field(form, "Reason").fill("Checked against the closure notice")
    submit(form, "Approve disposal")
    page.locator(".vr-page-actions").get_by_role("link", name="Record disposal").click()
    form = dialog(page)
    field(form, "Reason").fill("Autoclaved and discarded")
    submit(form, "Record disposal")

    page.goto(f"/specimens/{specimen.pk}/")
    expect(page.locator(".vr-page-meta")).to_contain_text("Disposed")
    history = page.locator(".vr-timeline").last
    for step in (
        "Registered",
        "Placed in storage",
        "Checked out",
        "Aliquots made",
        "Checked in",
        "Container moved",
        "Disposal requested",
        "Disposal approved",
        "Disposed",
    ):
        expect(history).to_contain_text(step)
    specimen.refresh_from_db()
    assert specimen.status == "disposed" and specimen.occupancy.position_id is None
    assert specimen.disposal.request.requested_by == tech
    assert specimen.disposal.decision.actor == approver
    assert Box.objects.get(pk=box.pk).node_id == other_shelf.pk


def test_download_filtered_specimen_import_register(page: Page, tmp_path):
    tech = make_user("specimen_import_tech", PASSWORD, "technician")
    importing.validate_import(actor=tech, filename="Synthetic Monday.csv", csv_bytes=b"")
    sign_in(page, tech.username, PASSWORD)
    page.goto("/specimens/imports/")
    page.get_by_role("link", name="Upload CSV", exact=True).first.click()
    form = dialog(page)
    filename = "Synthetic Tuesday.csv"
    field(form, "CSV file").set_input_files(
        {
            "name": filename,
            "mimeType": "text/csv",
            "buffer": b"unrecognized_header\nSYNTHETIC-ROW\n",
        }
    )
    form.get_by_role("button", name="Validate file", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(filename)
    page.get_by_role("link", name="Imports", exact=True).first.click()

    toolbar = page.get_by_role("search", name="Filter imports")
    search = toolbar.get_by_role("searchbox")
    search.fill("tuesday")
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    page.get_by_role("link", name="Import", exact=True).click()
    expect(page.get_by_role("link", name=filename)).to_be_visible()
    expect(page.get_by_role("link", name="Synthetic Monday.csv")).to_have_count(0)
    search.fill("unapplied change")
    export = page.get_by_role("link", name="Export CSV", exact=True)
    content = save_download(page, export.click, tmp_path / "specimen-imports.csv")
    rows = list(csv.DictReader(io.StringIO(content.decode(), newline="")))
    assert [(row["Import"], row["State"], row["Validated by"]) for row in rows] == [
        (filename, "Has errors", tech.get_full_name()),
    ]
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    # Reference sections are closed groups under the friendly help: the group names the export.
    expect(page.locator("#vr-documentation summary", has_text="Export CSV").first).to_be_visible()
    assert page.console_errors == []


def test_store_specimens_in_a_box_from_the_register_at_390_px(page: Page):
    """Select waiting specimens, propose positions in one box, switch boxes, store at 390 px."""
    manager = make_user("store_manager", PASSWORD, "manager")
    tech = make_user("store_tech", PASSWORD, "technician")
    box, other_shelf = build_world(manager)
    other = services.create_box(
        actor=manager,
        node_id=other_shelf.pk,
        code="BOX-002",
        name="Box 2",
        slot=1,
        container_type_id=box.container_type_id,
    )
    header = ",".join(importing.COLUMNS)
    rows = [
        f"R{n},PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,,,0"
        for n in (1, 2, 3)
    ]
    batch = importing.validate_import(
        actor=tech, csv_bytes=("\n".join([header, *rows]) + "\n").encode()
    )
    importing.commit_import(
        actor=tech, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Shipment 7"
    )

    sign_in(page, tech.username, PASSWORD)
    page.goto("/specimens/")
    page.get_by_label("Select all specimens on this page").check()
    page.get_by_role("button", name="Store specimens in a box", exact=True).click()
    form = dialog(page)
    page.set_viewport_size(NARROW)
    pick(field(form, "Box"), value=str(box.pk))
    form.get_by_role("button", name="Propose positions", exact=True).click()
    expect(form.locator(".alert", has_text="Proposed")).to_be_visible()
    positions = form.locator("#into-box-grid input[name$='-position_label']")
    expect(positions).to_have_count(3)
    expect(positions.nth(0)).to_have_value("A1")
    # At 390 px every position field is fully in view: the grid does not scroll sideways.
    wrap = form.locator("#into-box-grid").locator("xpath=..")
    assert wrap.evaluate("w => w.scrollWidth - w.clientWidth") <= 0
    for index in range(3):
        bounds = positions.nth(index).bounding_box()
        assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= NARROW["width"]
    expect(form.locator("#into-box-grid")).to_contain_text("Plasma · 1.5")

    # A position the box does not have is refused on its row, and the error stays in view.
    positions.nth(0).fill("Z99")
    form.get_by_role("button", name="Store specimens", exact=True).click()
    expect(form.locator("#into-box-grid")).to_contain_text("BOX-001 has no position Z99")
    assert_row_errors_in_view(form)

    # Switch to another box and type its positions: the first save stops once, the next stores.
    pick(field(form, "Box"), value=str(other.pk))
    for index, label in enumerate(("C1", "C2", "C3")):
        positions.nth(index).fill(label)
    form.get_by_role("button", name="Store specimens", exact=True).click()
    expect(form.get_by_text("proposed for BOX-001, not BOX-002").first).to_be_visible()
    expect(positions.nth(2)).to_have_value("C3")
    submit(form, "Store specimens")
    expect(page.locator(".alert-success")).to_contain_text("Stored 3 specimens in BOX-002")
    stored = Specimen.objects.filter(occupancy__position__box=other)
    assert sorted(stored.values_list("occupancy__position__label", flat=True)) == ["C1", "C2", "C3"]
    # The refused save is a 422 response, which the browser logs as a failed load.
    assert [e for e in page.console_errors if "status of 422" not in e] == []


def test_pull_list_then_check_out_the_confirmed_specimens_at_390_px(page: Page, tmp_path):
    """Print a pull list in walking order, then check out the specimens confirmed as taken."""
    manager = make_user("pull_manager", PASSWORD, "manager")
    tech = make_user("pull_tech", PASSWORD, "technician")
    box, _ = build_world(manager)
    specimens = []
    for label in ("C3", "A1", "B2"):  # registered out of walking order
        specimens.append(
            specimen_services.register_specimen(
                actor=tech,
                data=specimen_services.Registration(
                    specimen_type_id=SpecimenType.objects.get(code="PLASMA").pk,
                    container_type_id=SpecimenContainerType.objects.get(code="CRYOVIAL-2ML").pk,
                    quantity=Decimal("1.5"),
                    supplied_text="1.5",
                    unit_id=QuantityUnit.objects.get(code="mL").pk,
                    collected_at=timezone.now() - timedelta(hours=5),
                    processing_started_at=None,
                    processing_completed_at=None,
                    participant_id=Participant.objects.get(code="P-000123").pk,
                    collection_id=Collection.objects.get(code="DEMO").pk,
                    baseline_thaws=0,
                    position_id=box.positions.get(label=label).pk,
                ),
                occurred_at=timezone.now() - timedelta(hours=4),
                reason="Received from collection site",
            )
        )
    walking = [specimens[1].accession, specimens[2].accession, specimens[0].accession]

    sign_in(page, tech.username, PASSWORD)
    page.goto("/specimens/")
    page.get_by_label("Select all specimens on this page").check()
    page.get_by_role("button", name="Print pull list", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Pull list")
    rows = page.locator("#pull-list tbody th[scope=row] > a")
    expect(rows).to_have_text(walking)
    href = page.get_by_role("link", name="Download PDF").get_attribute("href")
    response = page.request.get(href)
    assert response.ok and response.body().startswith(b"%PDF")
    target = tmp_path / "pull-list.pdf"
    target.write_bytes(response.body())
    text = pdf_text(target)
    assert [text.index(a) for a in walking] == sorted(text.index(a) for a in walking)

    page.set_viewport_size(NARROW)
    page.get_by_role("link", name="Record check-out", exact=True).click()
    form = dialog(page)
    field(form, "Destination").fill("Processing bench 2")
    form.get_by_label("Reason").fill("Aliquoting for the assay run")
    taken = form.locator("#check-out-grid input[name$='-confirmed']")
    expect(taken).to_have_count(3)
    # At 390 px every Taken box is in view: the grid does not scroll sideways.
    wrap = form.locator("#check-out-grid").locator("xpath=..")
    assert wrap.evaluate("w => w.scrollWidth - w.clientWidth") <= 0
    taken.nth(0).check()
    taken.nth(2).check()
    form.get_by_role("button", name="Record check-out", exact=True).click()
    expect(form.get_by_text(f"Not confirmed as taken: {walking[1]}.")).to_be_visible()
    assert not Specimen.objects.filter(open_checkout__isnull=False).exists()
    form.get_by_role("button", name="Remove unconfirmed specimens", exact=True).click()
    expect(taken).to_have_count(2)
    submit(form, "Record check-out")
    expect(page.locator(".alert-success")).to_contain_text("Recorded check-out of 2 specimens")
    out = Specimen.objects.filter(open_checkout__isnull=False)
    assert sorted(out.values_list("accession", flat=True)) == sorted([walking[0], walking[2]])
    assert [e for e in page.console_errors if "status of 422" not in e] == []


def test_store_pull_check_out_check_in_and_relocate_several_specimens(page: Page):
    """8.1 end to end: store a delivery in one box, pull and check out the confirmed specimens,
    check them back in with a thaw answer each, then consolidate them into a second box."""
    manager = make_user("batch_manager", PASSWORD, "manager")
    tech = make_user("batch_tech", PASSWORD, "technician")
    box, other_shelf = build_world(manager)
    other = services.create_box(
        actor=manager,
        node_id=other_shelf.pk,
        code="BOX-002",
        name="Box 2",
        slot=1,
        container_type_id=box.container_type_id,
    )
    specimens = [
        specimen_services.register_specimen(
            actor=tech,
            data=specimen_services.Registration(
                specimen_type_id=SpecimenType.objects.get(code="PLASMA").pk,
                container_type_id=SpecimenContainerType.objects.get(code="CRYOVIAL-2ML").pk,
                quantity=Decimal("1.5"),
                supplied_text="1.5",
                unit_id=QuantityUnit.objects.get(code="mL").pk,
                collected_at=timezone.now() - timedelta(hours=5),
                processing_started_at=None,
                processing_completed_at=None,
                participant_id=Participant.objects.get(code="P-000123").pk,
                collection_id=Collection.objects.get(code="DEMO").pk,
                baseline_thaws=0,
                position_id=None,
            ),
            occurred_at=timezone.now() - timedelta(hours=4),
            reason="Received from collection site",
        )
        for _ in range(3)
    ]
    accessions = [s.accession for s in specimens]

    def select_all_and(name):
        page.goto("/specimens/")
        page.get_by_label("Select all specimens on this page").check()
        page.get_by_role("button", name=name, exact=True).click()
        return dialog(page)

    sign_in(page, tech.username, PASSWORD)
    # Store: one box, proposed positions in its fill order, one save.
    form = select_all_and("Store specimens in a box")
    pick(field(form, "Box"), value=str(box.pk))
    form.get_by_role("button", name="Propose positions", exact=True).click()
    expect(form.locator("#into-box-grid input[name$='-position_label']").nth(2)).to_have_value("A3")
    submit(form, "Store specimens")
    expect(page.locator(".alert-success")).to_contain_text("Stored 3 specimens in BOX-001")

    # Pull list, then check out the three confirmed as taken.
    page.goto("/specimens/")
    page.get_by_label("Select all specimens on this page").check()
    page.get_by_role("button", name="Print pull list", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Pull list")
    page.get_by_role("link", name="Record check-out", exact=True).click()
    form = dialog(page)
    field(form, "Destination").fill("Processing bench 2")
    form.get_by_label("Reason").fill("Aliquoting for the assay run")
    for box_input in form.locator("#check-out-grid input[name$='-confirmed']").all():
        box_input.check()
    submit(form, "Record check-out")
    expect(page.locator(".alert-success")).to_contain_text("Recorded check-out of 3 specimens")

    # Back on the pull list: check them in at 390 px, the same thaw answer for all, one changed.
    page.set_viewport_size(NARROW)
    page.get_by_role("link", name="Check in specimens to a box", exact=True).click()
    form = dialog(page)
    pick(field(form, "Box"), value=str(box.pk))
    form.get_by_role("button", name="Propose positions", exact=True).click()
    expect(form.locator(".alert", has_text="Proposed")).to_be_visible()
    # At 390 px the position and the thaw answer of each row are in view without scrolling.
    wrap = form.locator("#into-box-grid").locator("xpath=..")
    assert wrap.evaluate("w => w.scrollWidth - w.clientWidth") <= 0
    # Saving without the thaw answers is refused on every row, each error in view.
    form.get_by_label("Reason").fill("Returned after aliquoting")
    form.get_by_role("button", name="Record check-in", exact=True).click()
    expect(form.get_by_text("Say whether a thaw was observed").first).to_be_visible()
    assert_row_errors_in_view(form)
    pick(field(form, "Same answer for all"), value="no")
    form.get_by_role("button", name="Give every specimen this answer", exact=True).click()
    answers = form.locator("#into-box-grid select[name$='-thaw_observed']")
    expect(answers).to_have_count(3)
    for index in range(3):
        expect(answers.nth(index)).to_have_value("no")
    pick(form.get_by_label(f"Thaw observed for {accessions[1]}"), value="yes")
    submit(form, "Record check-in")
    expect(page.locator(".alert-success")).to_contain_text("Recorded check-in of 3 specimens")

    # Relocate all three into the second box to consolidate, at 390 px.
    form = select_all_and("Relocate specimens to a box")
    expect(form.locator("#into-box-grid")).to_contain_text("BOX-001")
    pick(field(form, "Box"), value=str(other.pk))
    form.get_by_role("button", name="Propose positions", exact=True).click()
    form.get_by_label("Reason").fill("Consolidating part-empty boxes")
    # One position given to two rows is refused on both rows, each error in view.
    positions = form.locator("#into-box-grid input[name$='-position_label']")
    second = positions.nth(1).input_value()
    positions.nth(1).fill(positions.nth(0).input_value())
    form.get_by_role("button", name="Relocate specimens", exact=True).click()
    expect(form.get_by_text("is given to more than one specimen").first).to_be_visible()
    assert_row_errors_in_view(form)
    positions.nth(1).fill(second)
    submit(form, "Relocate specimens")
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(page.locator(".alert-success")).to_contain_text("Relocated 3 specimens to BOX-002")

    for specimen, thaw in zip(specimens, (False, True, False), strict=True):
        specimen.refresh_from_db()
        assert specimen.occupancy.position.box_id == other.pk
        kinds = list(specimen.custody.values_list("kind", flat=True))
        for kind in ("place", "check_out", "check_in", "relocate"):
            assert kinds.count(kind) == 1, (specimen.accession, kinds)
        assert specimen.custody.get(kind="check_in").thaw_observed is thaw
    # The record's history shows each step as its own entry.
    page.goto(f"/specimens/{specimens[1].pk}/")
    for text in ("Placed in storage", "Checked out", "Checked in", "Relocated"):
        expect(page.locator("main")).to_contain_text(text)
    # Refused saves are 422 responses, which the browser logs as failed loads.
    assert [e for e in page.console_errors if "status of 422" not in e] == []


def test_exact_identifier_scan_and_end(page: Page, sign_in_as, tmp_path):
    from django.core.management import call_command
    from django.urls import reverse

    from specimens.models import IdentifierKind

    call_command("seed_demo", full=True, verbosity=0)
    kind = IdentifierKind.objects.get(code="CONTAINER-BARCODE")
    seeded = kind.identifiers.filter(ended__isnull=True).select_related("specimen").first()
    sign_in_as("technician")
    scan = page.locator("#vr-lookup-q")
    heading = page.get_by_role("heading", level=1)
    scan.fill(seeded.value)
    scan.press("Enter")
    expect(heading).to_have_text(seeded.specimen.accession)

    page.goto(reverse("specimens:specimen-list"))
    page.locator(".vr-page-actions").get_by_role("link", name="Register specimen").click()
    form = dialog(page)
    pick(field(form, "Specimen type"), str(SpecimenType.objects.get(code="PLASMA").pk))
    pick(
        field(form, "Specimen container"),
        str(SpecimenContainerType.objects.get(code="CRYOVIAL-2ML").pk),
    )
    field(form, "Amount").fill("1.250000")
    pick(field(form, "Unit"), label="mL")
    field(form, "Collected").fill("2026-01-02T09:00:00Z")
    pick(field(form, "Collection method"), label="VENOUS · Venous collection")
    pick(field(form, "Additive or preservative"), label="EDTA · EDTA")
    pick(field(form, "Processing method"), label="SYN-A · Example method A")
    field(form, "Processing started").fill("2026-01-02T09:35:00Z")
    field(form, "Procedure reference").fill("SYN-PROC v2")
    expect(field(form, "Visit label")).to_be_visible()
    pick(field(form, "Collection"), label="DEMO")
    expect(field(form, "Visit label")).to_be_hidden()
    pick(field(form, "Study visit"), label="Month 6 (M6) · DEMO-STUDY")
    field(form, "Sender's identifier (SENDER-ID)").fill("SYN-Site-0007")
    submit(form, "Register specimen")
    expect(page.locator("main .vr-identifier-value")).to_have_text("SYN-Site-0007")
    for detail in ("EDTA", "SYN-PROC v2", "Month 6", "35 min"):
        expect(page.locator("main")).to_contain_text(detail)
    registered = heading.inner_text().strip()

    page.goto(reverse("specimens:import-list"))
    page.get_by_role("link", name="Upload CSV", exact=True).first.click()
    form = dialog(page)
    template = save_download(
        page,
        form.get_by_role("link", name="Download the CSV template").click,
        tmp_path / "template.csv",
    )
    header = template.decode("utf-8-sig").splitlines()[0]
    assert header.endswith(
        ",identifier_CONTAINER-BARCODE,identifier_SENDER-ID,field_FILL,field_ICE"
    )
    values = ("BC-SYN-Import-11", "SYN-Partner-11")
    assert (
        ",collection_method,additive,processing_method,procedure_reference,visit_label," in header
    )
    row = (
        "SYN-11,PLASMA,CRYOVIAL-2ML,1.50,mL,2026-01-02T09:00:00Z,,,,DEMO,,,0,"
        "VENOUS,EDTA,SYN-A,SYN-IMPORT v3,,M6,,," + ",".join((*values, "LOW", "0"))
    )
    filename = "synthetic-identifiers.csv"
    field(form, "CSV file").set_input_files(
        {"name": filename, "mimeType": "text/csv", "buffer": f"{header}\n{row}\n".encode()}
    )
    form.get_by_role("button", name="Validate file", exact=True).click()
    expect(heading).to_have_text(filename)
    expect(page.locator("main .vr-identifier-value")).to_have_text(list(values))
    expect(page.locator("main")).to_contain_text("Month 6 (M6)")
    expect(page.locator("main")).to_contain_text("SYN-IMPORT v3")
    expect(page.locator("main")).to_contain_text("Register these specimens")
    page.get_by_role("button", name="Register 1 specimen", exact=True).click()
    form = dialog(page)
    field(form, "Reason").fill("Synthetic sender delivery")
    submit(form, "Register 1 specimen")
    accession = page.locator("main .vr-row-link").first
    expect(accession).to_have_text(re.compile(r"^VP-\d+$"))
    imported = accession.inner_text()
    for value in values:
        page.goto(reverse("specimens:specimen-list"))
        scan.fill(value)
        scan.press("Enter")
        expect(heading).to_have_text(imported)

    page.goto(reverse("specimens:specimen-list"))
    toolbar = page.get_by_role("search", name="Filter specimens")
    toolbar.get_by_role("button", name="More filters").click()
    pick(field(toolbar, "Specimen type"), str(SpecimenType.objects.get(code="PLASMA").pk))
    pick(field(toolbar, "Tube fill level (FILL)"), "LOW")
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    expect(page.locator("main .vr-row-link")).to_have_text([imported])
    export = page.get_by_role("link", name="Export CSV", exact=True)
    saved = save_download(page, export.click, tmp_path / "synthetic-fields.csv")
    (match,) = csv.DictReader(io.StringIO(saved.decode("utf-8-sig")))
    assert (match["accession"], match["field_FILL"], match["field_ICE"]) == (imported, "LOW", "0")
    sign_out(page)

    specimen = Specimen.objects.filter(status="available", identifiers__isnull=True).first()
    sign_in_as("manager")
    page.goto(reverse("specimens:specimen-list"))
    toolbar = page.get_by_role("search", name="Filter specimens")
    toolbar.get_by_role("button", name="More filters").click()
    pick(field(toolbar, "Additive or preservative"), label="EDTA · EDTA")
    field(toolbar, "Visit label").fill("Month 6")
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("link", name=imported, exact=True)).to_be_visible()
    export = page.get_by_role("link", name="Export CSV", exact=True)
    saved = save_download(page, export.click, tmp_path / "synthetic-details.csv")
    rows = list(csv.DictReader(io.StringIO(saved.decode("utf-8-sig"))))
    assert {row["accession"] for row in rows} == {registered, imported}
    assert {row["procedure_reference"] for row in rows} == {"SYN-PROC v2", "SYN-IMPORT v3"}
    assert all(row["additive"] == "EDTA" and row["visit_label"] == "Month 6" for row in rows)
    page.get_by_role("link", name=registered, exact=True).click()
    record_action(page, "Correct specimen")
    form = dialog(page)
    pick(field(form, "Additive or preservative"), label="CITRATE · Sodium citrate")
    field(form, "Reason").fill("Checked synthetic source")
    submit(form, "Correct specimen")
    expect(page.locator("main")).to_contain_text("Sodium citrate")
    planned = Specimen.objects.filter(accession__in=(registered, imported))
    assert planned.count() == 2
    assert len(set(planned.values_list("visit_id", flat=True))) == 1
    assert not planned.filter(visit_id=None).exists()
    expect(page.locator(".vr-specimen-history")).to_contain_text("EDTA")

    page.goto(reverse("specimens:specimen-detail", args=[specimen.pk]))
    page.get_by_role("link", name="Add identifier", exact=True).first.click()
    form = dialog(page)
    form.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("pending or approved disposal")
    help_panel.get_by_role("button", name="Close documentation").click()
    pick(field(form, "Kind"), str(kind.pk))
    value = "SYN  " + "S" * 74 + "1"
    scan = field(form, "Identifier")
    scan.fill(value + "2")
    form.get_by_role("button", name="Add identifier", exact=True).click()
    expect(form).to_contain_text("80 characters")
    expect(scan).to_have_value(value + "2")
    scan.fill(" " + value)
    submit(form, "Add identifier")
    printed = page.locator("main .vr-identifier-value").first
    expect(printed).to_be_visible()
    assert printed.inner_text() == value
    page.goto(reverse("specimens:specimen-list", query={"identifier": value}))
    expect(page.locator("main")).to_contain_text(specimen.accession)
    exact = page.locator('input[type="text"][name="identifier"]')
    expect(exact).to_have_value(value)
    assert exact.get_attribute("maxlength") is None
    page.locator("#vr-lookup-q").fill(value)
    page.locator("#vr-lookup-q").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(specimen.accession)
    page.locator("tr").filter(has=page.locator(".vr-identifier-value")).get_by_role(
        "link", name="End"
    ).click()
    form = dialog(page)
    assert form.locator(".vr-identifier-value").inner_text() == value
    field(form, "Reason").fill("Synthetic label replaced")
    submit(form, "End identifier")
    assert specimen.identifiers.get().ended_id is not None


def test_split_waiting_specimens_from_bench_and_print_labels(page: Page, tmp_path):
    manager = make_user("split_manager", PASSWORD, "manager")
    tech = make_user("split_tech", PASSWORD, "technician")
    box, _ = build_world(manager)
    header = ",".join(importing.COLUMNS)
    rows = [
        f"R{n},PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,,,0" for n in (1, 2)
    ]
    batch = importing.validate_import(
        actor=tech, csv_bytes=("\n".join([header, *rows]) + "\n").encode()
    )
    importing.commit_import(
        actor=tech, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Synthetic delivery"
    )
    sign_in(page, tech.username, PASSWORD)
    queue = page.get_by_role("main").get_by_role("link", name="Registered, not stored", exact=True)
    queue.focus()
    queue.press("Enter")
    page.get_by_label("Select all specimens on this page").check()
    page.screenshot(path=tmp_path / "register-desktop.png", full_page=True)
    page.get_by_role("button", name="Split specimens", exact=True).press("Enter")
    form = dialog(page)
    expect(form.get_by_role("heading", name="Split specimens", exact=True)).to_be_visible()
    form.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("Make aliquots or derivatives from up to 50 parents")
    help_panel.get_by_role("button", name="Close documentation").click()
    field(form, "Children per parent").fill("2")
    pick(field(form, "Child container"), label="CRYOVIAL-2ML · Cryovial 2 mL")
    field(form, "Amount per child").fill("0.25")
    pick(field(form, "Box"), label=str(box))
    field(form, "Reason").fill("Synthetic processing")
    form.get_by_role("button", name="Review splits", exact=True).press("Enter")
    positions = form.locator("input[name^='positions-'][name$='-position_label']")
    expect(positions).to_have_count(4)
    for index, label in enumerate(("A1", "A2", "A3", "A4")):
        expect(positions.nth(index)).to_have_value(label)
    page.screenshot(path=tmp_path / "review-desktop.png", full_page=True)
    page.set_viewport_size(NARROW)
    page.emulate_media(color_scheme="dark")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", "dark")
    expect(positions.first).to_be_visible()
    positions.last.fill("B2")
    page.screenshot(path=tmp_path / "review-narrow.png")
    form.get_by_role("button", name="Record splits", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name="Labels", exact=True)).to_be_visible()
    expect(page.locator(".alert-success")).to_contain_text("Made 4 specimens from 2 parents.")
    children = list(Specimen.objects.filter(parent__isnull=False).order_by("accession"))
    assert [child.occupancy.position.label for child in children] == ["A1", "A2", "A3", "B2"]
    expect(page.locator("main li .vr-id a")).to_have_text([c.accession for c in children])
    page.screenshot(path=tmp_path / "labels-narrow.png", full_page=True)
    href = page.get_by_role("link", name="Download PDF", exact=True).get_attribute("href")
    response = page.request.get(href)
    assert response.ok and response.body().startswith(b"%PDF")
    target = tmp_path / "split-labels.pdf"
    target.write_bytes(response.body())
    text = pdf_text(target)
    assert [text.index(c.accession) for c in children] == sorted(
        text.index(c.accession) for c in children
    )
    assert page.console_errors == []


def test_import_existing_inventory_with_lineage(page: Page, tmp_path):
    manager = make_user("lineage_manager", PASSWORD, "manager")
    technician = make_user("lineage_tech", PASSWORD, "technician")
    build_world(manager)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, (*importing.COLUMNS, *importing.LINEAGE_COLUMNS))
    writer.writeheader()
    common = {
        "specimen_type": "PLASMA",
        "container_type": "CRYOVIAL-2ML",
        "quantity": "1.125001",
        "unit": "mL",
    }
    writer.writerow(dict(common, row_key="CHILD", parent_row_key="ROOT", derivation="aliquot"))
    writer.writerow(
        dict(common, row_key="ROOT", collected_at="2026-01-01T09:00:00Z", collection_code="DEMO")
    )

    sign_in(page, technician.username, PASSWORD)
    page.goto("/specimens/imports/")
    page.get_by_role("link", name="Upload CSV", exact=True).first.click()
    form = dialog(page)
    form.get_by_text("Column guide", exact=True).click()
    expect(form.get_by_text("parent_row_key", exact=True)).to_be_visible()
    form.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("Upload CSV")
    help_panel.get_by_role("button", name="Close documentation").click()
    filename = "Synthetic existing inventory.csv"
    field(form, "CSV file").set_input_files(
        {"name": filename, "mimeType": "text/csv", "buffer": buffer.getvalue().encode()}
    )
    form.get_by_role("button", name="Validate file", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text(filename)
    expect(page.get_by_role("row", name=re.compile("CHILD.*ROOT.*Aliquot"))).to_be_visible()
    expect(
        page.get_by_role("row", name=re.compile("Amount by type and unit.*2.250002"))
    ).to_be_visible()
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(help_panel).to_contain_text("Download rows CSV")
    help_panel.get_by_role("button", name="Close documentation").click()
    rows = page.get_by_role("link", name="Download rows CSV")
    saved = save_download(page, rows.click, tmp_path / "inventory-rows.csv")
    first, second = list(csv.DictReader(io.StringIO(saved.decode())))
    assert (first["file_line"], first["row_key"], first["parent_row_key"]) == ("2", "CHILD", "ROOT")
    assert (first["quantity"], first["unit"], first["collection_code"]) == (
        "1.125001",
        "mL",
        "DEMO",
    )
    assert (second["file_line"], second["row_key"], second["parent_row_key"]) == ("3", "ROOT", "")
    totals = page.get_by_role("link", name="Download totals CSV")
    saved = save_download(page, totals.click, tmp_path / "inventory-totals.csv")
    assert b"Amount by type and unit,PLASMA,mL,,2.250002" in saved

    receipt = page.get_by_role("link", name="Download receipt CSV")
    expect(receipt).to_have_count(0)
    page.get_by_role("button", name="Register 2 specimens", exact=True).click()
    form = dialog(page)
    field(form, "Reason").fill("Synthetic inventory transfer")
    submit(form, "Register 2 specimens")
    expect(rows).to_have_count(0)
    expect(totals).to_be_visible()
    child_row = page.get_by_role("row", name=re.compile(r"^VP-\d+ CHILD"))
    parent_row = page.get_by_role("row", name=re.compile(r"^VP-\d+ ROOT"))
    saved = save_download(page, receipt.click, tmp_path / "inventory-receipt.csv")
    assert list(csv.reader(io.StringIO(saved.decode()))) == [
        ["file_line", "row_key", "accession"],
        ["2", "CHILD", child_row.get_by_role("link").inner_text()],
        ["3", "ROOT", parent_row.get_by_role("link").inner_text()],
    ]
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(help_panel).to_contain_text("Download receipt CSV")
    help_panel.get_by_role("button", name="Close documentation").click()
    child_row.get_by_role("link").click()
    parent = page.get_by_text("Derived from", exact=True).locator("..").get_by_role("link")
    expect(parent).to_have_text(re.compile(r"^VP-\d+$"))
    parent.click()
    expect(page.locator(".vr-specimen-history")).to_contain_text("No amount taken")
    assert page.console_errors == []


def test_share_run_and_remove_specimen_search(page: Page, sign_in_as, tmp_path):
    sign_in_as("manager")
    page.goto("/specimens/")
    toolbar = page.get_by_role("search", name="Filter specimens")
    pick(field(toolbar, "Status"), "available")
    pick(field(toolbar, "Specimen type"), str(SpecimenType.objects.get(code="PLASMA").pk))
    toolbar.get_by_role("button", name="Apply", exact=True).click()
    rows = page.locator("main .vr-row-link")
    expected = rows.all_text_contents()
    assert expected
    page.get_by_role("link", name="Save search", exact=True).click()
    form = dialog(page)
    field(form, "Search name").fill("Plasma stock")
    field(form, "Share with all staff").check()
    submit(form, "Save search")
    sign_out(page)

    sign_in_as("technician")
    page.goto("/specimens/")
    menu = page.get_by_role("button", name="Saved searches")
    menu.click()
    page.get_by_role("link", name=re.compile("^Plasma stock")).click()
    expect(rows).to_have_text(expected)
    export = page.get_by_role("link", name="Export CSV")
    saved = save_download(page, export.click, tmp_path / "plasma.csv")
    assert [r["accession"] for r in csv.DictReader(io.StringIO(saved.decode()))] == expected
    sign_out(page)

    sign_in_as("manager")
    page.set_viewport_size(NARROW)
    page.goto("/specimens/")
    menu.click()
    page.get_by_role("link", name="Edit Plasma stock").click()
    form = dialog(page)
    form.get_by_role("link", name="Remove search").click()
    submit(form, "Remove search")
    menu.click()
    expect(page.get_by_text("No saved searches yet.")).to_be_visible()
    assert page.console_errors == []
