"""Transfer a demo freezer's contents, including a held item, and return them."""

import csv

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick
from playwright.sync_api import Page, expect

from accounts.models import User
from equipment.models import Excursion
from specimens import services
from specimens.models import Hold, Specimen
from storage.models import StorageUnit, Transfer
from storage.transfers import top_level

pytestmark = pytest.mark.django_db(transaction=True)


def test_empty_a_freezer_and_return_its_contents(page: Page, sign_in_as):
    call_command("seed_demo", full=True, verbosity=0)
    source = StorageUnit.objects.get(code="MF-01")
    destination = StorageUnit.objects.get(code="MF-02")
    assert Excursion.objects.filter(storage_unit=source, status="open").exists()
    originals = dict(top_level(source).values_list("pk", "slot"))
    specimens = Specimen.objects.filter(occupancy__position__box__node__unit=source)

    def paths():
        return {
            s.pk: s.occupancy.position.code_path
            for s in specimens.select_related("occupancy__position__box__node__unit")
        }

    before = paths()
    assert originals and before
    specimen = specimens.first()
    held = services.place_hold(
        actor=User.objects.get(username="demo_technician"),
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        scope=Hold.Scope.ALL_USE,
        occurred_at=timezone.now(),
        reason="Synthetic review in progress",
    )
    sign_in_as("technician")
    page.goto(reverse("storage:unit-detail", args=[source.pk]))
    page.get_by_role("link", name="Transfer contents", exact=True).click()
    form = page.locator("#vr-form-dialog")
    expect(form).to_be_visible()
    form.locator("[data-vr-documentation-toggle]").click()
    help_panel = page.locator("#vr-documentation")
    expect(help_panel).to_contain_text("Transfer contents")
    help_panel.get_by_role("button", name="Close documentation").click()
    expect(form.locator('input[name="nodes"]:checked')).to_have_count(len(originals))
    pick(field(form, "Destination unit"), str(destination.pk))
    form.get_by_role("button", name="Review slots").click()
    expect(form.locator('input[name^="take_"]:checked')).to_have_count(len(originals))
    assert not Transfer.objects.exists()
    field(form, "Reason for the move").fill("Synthetic freezer excursion")
    form.get_by_role("button", name="Transfer contents", exact=True).click()
    expect(form).to_be_hidden()
    transfer = Transfer.objects.get()
    expect(page.get_by_role("heading", level=1)).to_have_text(transfer.number)
    assert transfer.items.count() == len(originals) and not top_level(source).exists()
    assert Specimen.objects.filter(
        pk__in=before, occupancy__position__box__node__unit=destination
    ).count() == len(before)
    for node_id in originals:
        page.goto(reverse("storage:node-detail", args=[node_id]))
        expect(page.get_by_role("link", name=transfer.number, exact=True)).to_be_visible()
    page.goto(reverse("specimens:specimen-detail", args=[specimen.pk]))
    expect(page.locator("main")).to_contain_text(destination.code)
    page.goto(reverse("storage:transfer-list"))
    page.get_by_role("link", name=transfer.number, exact=True).click()
    page.get_by_role("link", name="Return contents", exact=True).click()
    expect(form).to_be_visible()
    for node_id, slot in originals.items():
        expect(form.locator(f'input[name="slot_{node_id}"]')).to_have_value(str(slot))
    field(form, "Reason for the move").fill("Synthetic unit back in service")
    form.get_by_role("button", name="Return contents", exact=True).click()
    expect(form).to_be_hidden()
    expect(page.locator("main")).to_contain_text("All returned")
    page.get_by_role("button", name="Page documentation", exact=True).click()
    expect(help_panel).to_contain_text("Download moves CSV")
    help_panel.get_by_role("button", name="Close documentation").click()
    with page.expect_download() as download:
        page.get_by_role("link", name="Download moves CSV", exact=True).click()
    with download.value.path().open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [int(row["Original slot"]) for row in rows] == sorted(originals.values())
    assert all(row["Transfer"] == transfer.number and row["Returned"] == "yes" for row in rows)
    assert dict(top_level(source).values_list("pk", "slot")) == originals
    assert paths() == before
    assert Hold.objects.filter(pk=held.pk, release__isnull=True).exists()
