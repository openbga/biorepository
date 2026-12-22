"""Password and two-factor settings show their state as a page; each change opens in the form
dialog over it and keeps allauth's checks (core/form_surfaces.py)."""

import re
from types import SimpleNamespace

import pytest
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal import auth as totp_auth
from django.contrib.auth.models import Group
from helpers import field, sign_in, sign_out
from playwright.sync_api import Page, expect

from accounts.models import User

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "Synthetic-account-dialog-2026!"
NEW_PASSWORD = "Synthetic-account-changed-2026!"


@pytest.fixture
def person(transactional_db):
    user = User.objects.create_user(
        "e2e_account_manager", password=PASSWORD, first_name="E2E", last_name="Account"
    )
    user.groups.add(Group.objects.get_or_create(name="manager")[0])
    return user


def open_from_menu(page: Page, item: str):
    page.get_by_role("button", name="E2E Account").click()
    page.get_by_role("link", name=item, exact=True).click()


@pytest.mark.parametrize(
    "step_offset",
    [
        pytest.param(-0.001, id="before-totp-rollover"),
        pytest.param(0.001, id="after-totp-rollover"),
    ],
)
def test_password_and_two_factor_change_in_the_dialog(page: Page, person, monkeypatch, step_offset):
    sign_in(page, person.username, PASSWORD)
    dialog = page.locator("#vr-form-dialog")
    title = page.locator("#vr-form-title")

    open_from_menu(page, "Password")
    expect(page.get_by_role("heading", level=1, name="Password")).to_be_visible()
    password_page = page.url
    page.get_by_role("link", name="Change password", exact=True).click()
    expect(dialog).to_be_visible()
    expect(title).to_have_text("Change password")
    expect(dialog.get_by_role("heading", level=1)).to_have_count(0)
    expect(field(dialog, "Current password")).to_be_focused()
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    assert page.url == password_page

    page.get_by_role("link", name="Change password", exact=True).click()
    field(dialog, "Current password").fill("not-the-password")
    field(dialog, "New password").fill(NEW_PASSWORD)
    field(dialog, "New password (again)").fill(NEW_PASSWORD)
    dialog.get_by_role("button", name="Change password", exact=True).click()
    expect(field(dialog, "Current password")).to_have_attribute("aria-invalid", "true")
    field(dialog, "Current password").fill(PASSWORD)
    field(dialog, "New password").fill(NEW_PASSWORD)
    field(dialog, "New password (again)").fill(NEW_PASSWORD)
    dialog.get_by_role("button", name="Change password", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Password successfully changed.")).to_be_visible()
    person.refresh_from_db()
    assert person.check_password(NEW_PASSWORD)

    open_from_menu(page, "Two-factor authentication")
    expect(page.get_by_role("heading", level=1, name="Two-factor authentication")).to_be_visible()
    page.get_by_role("link", name="Activate", exact=True).click()
    # allauth asks to confirm access on its own page first (a sign-in step), then the setup
    # opens by its address, in the dialog over Two-factor authentication.
    expect(page.get_by_role("heading", level=1, name="Confirm access")).to_be_visible()
    field(page, "Password").fill(NEW_PASSWORD)
    page.get_by_role("button", name="Confirm", exact=True).click()
    expect(dialog).to_be_visible()
    expect(title).to_have_text("Activate authenticator app")
    # allauth's own field markup (label text padded with whitespace): read it by its id.
    secret = dialog.locator("#authenticator_secret").input_value()
    period = mfa_settings.TOTP_PERIOD
    timestamp = 1_000_000 * period + step_offset
    code = totp_auth.format_hotp_value(totp_auth.hotp_value(secret, int(timestamp) // period))
    wrong_code = code[:-1] + ("1" if code.endswith("0") else "0")
    # The live-server thread uses this module's clock during real TOTP validation.
    with monkeypatch.context() as clock:
        clock.setattr(totp_auth, "time", SimpleNamespace(time=lambda: timestamp))
        field(dialog, "Authenticator code").fill(wrong_code)
        dialog.get_by_role("button", name="Activate", exact=True).click()
        expect(field(dialog, "Authenticator code")).to_have_attribute("aria-invalid", "true")
        field(dialog, "Authenticator code").fill(code)
        dialog.get_by_role("button", name="Activate", exact=True).click()
        expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1, name="Recovery codes")).to_be_visible()
    assert Authenticator.objects.filter(user=person, type=Authenticator.Type.TOTP).exists()

    open_from_menu(page, "Two-factor authentication")
    page.get_by_role("link", name="Generate", exact=True).click()
    expect(title).to_have_text("Recovery codes")
    expect(dialog.get_by_role("button", name="Generate", exact=True)).to_be_visible()
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name="Deactivate", exact=True).click()
    expect(title).to_have_text("Deactivate authenticator app")
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    assert Authenticator.objects.filter(user=person, type=Authenticator.Type.TOTP).exists()
    page.get_by_role("link", name="Deactivate", exact=True).click()
    dialog.get_by_role("button", name="Deactivate", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("An authenticator app is not active.")).to_be_visible()
    assert not Authenticator.objects.filter(user=person, type=Authenticator.Type.TOTP).exists()

    sign_out(page)
    sign_in(page, person.username, NEW_PASSWORD)
    expect(page.get_by_role("button", name="E2E Account")).to_be_visible()
    assert page.console_errors == []


def test_change_opened_by_its_address_opens_over_its_state_page(page: Page, person):
    sign_in(page, person.username, PASSWORD)
    page.goto("/accounts/password/change/")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#vr-form-title")).to_have_text("Change password")
    # It opens over the page it belongs to, the Password state page, at that page's address.
    expect(page).to_have_url(re.compile(r"/accounts/password/$"))
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("heading", level=1, name="Password")).to_be_visible()
    assert page.console_errors == []


def test_email_addresses_page_opens_add_email_in_the_dialog(page: Page, person):
    sign_in(page, person.username, PASSWORD)
    dialog = page.locator("#vr-form-dialog")
    page.goto("/accounts/email/")
    expect(page.get_by_role("heading", level=1, name="Email addresses")).to_be_visible()
    expect(dialog).to_be_hidden()
    page.get_by_role("button", name="Add email", exact=True).click()
    expect(page.locator("#vr-form-title")).to_have_text("Add email address")
    field(dialog, "Email").fill("not-an-address")
    dialog.get_by_role("button", name="Add email", exact=True).click()
    expect(dialog).to_be_visible()
    expect(field(dialog, "Email")).to_have_attribute("aria-invalid", "true")
    field(dialog, "Email").fill("e2e.account@example.invalid")
    dialog.get_by_role("button", name="Add email", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("e2e.account@example.invalid", exact=False).first).to_be_visible()
    assert person.emailaddress_set.filter(email="e2e.account@example.invalid").exists()
    assert page.console_errors == []


def test_personal_token_shown_once_then_revoked(page: Page, person):
    sign_in(page, person.username, PASSWORD)
    open_from_menu(page, "Access tokens")
    dialog = page.locator("#vr-form-dialog")
    page.locator(".vr-page-actions").get_by_role("link", name="New access token").press("Enter")
    expect(field(dialog, "Name")).to_be_focused()
    field(dialog, "Name").fill("Test script")
    field(dialog, "Current password").fill(PASSWORD)
    dialog.get_by_role("button", name="Create token").press("Enter")
    expect(dialog.get_by_text("Copy your token now")).to_be_visible()
    # Check the one-time result without exposing it in assertion output.
    expect(dialog.locator("#vr-form-title")).to_be_focused()
    secret = dialog.locator("[data-vr-one-time]")
    assert secret.evaluate("element => element.textContent.length") == 43
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))")
    assert secret.evaluate("element => element.textContent.length") == 0
    page.keyboard.press("Escape")
    row = page.get_by_role("row").filter(has_text="Test script")
    expect(row).to_contain_text("Active")
    row.get_by_role("link", name=re.compile("Revoke")).press("Enter")
    expect(field(dialog, "Reason")).to_be_focused()
    dialog.get_by_role("button", name="Revoke access token").press("Enter")
    expect(row).to_contain_text("Revoked")
    expect(row.get_by_role("link")).to_have_count(0)


def test_daily_summary_from_account_menu(page: Page, person, settings):
    settings.DAILY_SUMMARY_ORIGIN = "https://staff.example.invalid"
    person.email = "summary@example.invalid"
    person.save()
    person.emailaddress_set.create(email=person.email, verified=True, primary=True)
    sign_in(page, person.username, PASSWORD)
    open_from_menu(page, "Email addresses")
    page.get_by_role("button", name="Turn on daily summary").press("Enter")
    expect(page.get_by_text("Daily summary turned on.")).to_be_visible()
    page.get_by_role("button", name="Turn off daily summary").press("Enter")
    expect(page.get_by_text("Daily summary turned off.")).to_be_visible()
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.locator("#vr-documentation")).to_contain_text("Turn on daily summary")
