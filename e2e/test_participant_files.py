"""Import a synthetic cohort as a manager, then register its specimens as a technician."""

import csv
import io

import pytest
from django.core.management import call_command
from django.urls import reverse
from helpers import field, sign_out
from playwright.sync_api import Page, expect

from distribution.models import ParticipantImport
from specimens import importing
from specimens.models import Participant, Specimen

pytestmark = pytest.mark.django_db(transaction=True)


def upload(page, label, name, content):
    page.get_by_role("link", name=label, exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "CSV file").set_input_files(
        {"name": name, "mimeType": "text/csv", "buffer": content.encode()}
    )
    dialog.get_by_role("button", name="Validate file", exact=True).click()
    expect(dialog).to_be_hidden()


def commit(page, label, reason):
    page.get_by_role("button", name=label, exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    field(dialog, "Reason").fill(reason)
    dialog.get_by_role("button", name=label, exact=True).click()
    expect(dialog).to_be_hidden()


def test_new_participants_then_specimens(page: Page, sign_in_as):
    call_command("seed_demo", full=True, verbosity=0)
    existing = Participant.objects.filter(is_active=True).first().code
    codes = [f"SYN-COHORT-{i:02}" for i in range(1, 21)]
    sign_in_as("manager")
    page.goto(reverse("distribution:participant-file-list"))

    def contents(last):
        return "\r\n".join(["participant_code", existing, *codes[:-1], last, ""])

    upload(page, "Upload file", "check.csv", contents("invalid code"))
    expect(page.locator("main")).to_contain_text("Correct the file")
    expect(page.locator("tbody")).to_contain_text("Present")
    assert len(ParticipantImport.objects.get().errors) == 1
    assert not Participant.objects.filter(code__in=codes).exists()
    long_name = "A" * 251 + ".csv"
    upload(page, "Upload file", long_name, contents(codes[-1]))
    expect(page.locator("main")).to_contain_text(long_name)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    commit(page, "Commit file", "Synthetic cohort intake")
    expect(page.locator("main")).to_contain_text("Committed")
    expect(page.locator("tbody a")).to_have_count(21)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator("main")).to_contain_text(long_name)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 800})
    page.get_by_role("link", name="Participants", exact=True).first.click()
    page.goto(reverse("specimens:participant-list", query={"q": "SYN-COHORT"}))
    expect(page.locator("tbody tr")).to_have_count(20)
    sign_out(page)

    sign_in_as("technician")
    page.goto(reverse("specimens:import-list"))
    rows = io.StringIO()
    writer = csv.DictWriter(rows, fieldnames=importing.COLUMNS)
    writer.writeheader()
    for i, code in enumerate(codes):
        writer.writerow(
            {
                "row_key": f"SYN-{i}",
                "specimen_type": "PLASMA",
                "container_type": "CRYOVIAL-2ML",
                "quantity": "1.5",
                "unit": "mL",
                "collected_at": "2026-01-01T09:00:00Z",
                "participant_code": code,
                "collection_code": "DEMO",
                "baseline_thaws": "0",
            }
        )
    upload(page, "Upload CSV", "specimens.csv", rows.getvalue())
    commit(page, "Register 20 specimens", "Synthetic shipment")
    expect(page.locator("main")).to_contain_text("Committed")
    assert Specimen.objects.filter(participant__code__in=codes).count() == 20
