import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from allauth.mfa.totp.internal import auth as totp
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import tokens
from accounts.models import AccessToken, User
from core.audit import events_for

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db
DATA = {"name": "Inventory script", "days": 90, "password": PASSWORD}


def test_confirm_each_time_and_only_return_secret_once(client, make_user):
    user = make_user("demo-token", "technician")
    client.force_login(user)
    url = reverse("account_token_create")
    assert client.get(url).context["form"]["days"].value() == 90
    for change, field in (
        ({"password": ""}, "password"),
        ({"password": "wrong"}, "password"),
        ({"days": 0}, "days"),
        ({"days": 366}, "days"),
        ({"name": "  "}, "name"),
    ):
        assert field in client.post(url, DATA | change).context["form"].errors
    assert not AccessToken.objects.exists()
    response = client.post(url, DATA, headers={"X-VR-Form": "1"})
    value = response.context["value"]
    assert value and response.content.count(value.encode()) == 1
    assert "no-store" in response["Cache-Control"]
    token = user.access_tokens.get()
    assert token.expires_at - token.created_at == timedelta(days=90)
    assert token.digest == hashlib.sha256(value.encode()).hexdigest()
    assert value not in str(vars(token)) and value not in str(dict(client.session))
    event = events_for(token).get()
    assert event.action == "token.issue" and event.actor == user
    listing = client.get(reverse("account_tokens")).content.decode()
    assert token.name in listing
    for secret in (value, token.digest, PASSWORD):
        assert secret not in listing and secret not in str(event.after)
    assert not client.post(url, DATA | {"password": ""}).context["value"]
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(user)
    assert strict.post(url, DATA).status_code == 403


def test_second_factor_alternative_uses_allauth_and_requires_a_fresh_code(client, make_user):
    user = make_user("demo-mfa", "viewer")
    secret = totp.generate_totp_secret()
    totp.TOTP.activate(user, secret)
    client.force_login(user)
    url = reverse("account_token_create")
    counters = list(totp.yield_hotp_counters_from_time())
    code = totp.format_hotp_value(totp.hotp_value(secret, counters[len(counters) // 2]))
    data = DATA | {"password": "", "code": code, "days": 365}
    assert client.post(url, data).context["value"]
    assert "code" in client.post(url, data).context["form"].errors
    assert user.access_tokens.count() == 1


def test_only_owner_or_admin_and_reason_checked_under_lock(client, make_user):
    owner = make_user("demo-owner", "viewer")
    stranger = make_user("demo-other", "manager", is_superuser=True)
    admin = make_user("demo-admin", "admin")
    client.force_login(owner)
    client.post(reverse("account_token_create"), DATA)
    token = owner.access_tokens.get()
    url = reverse("account_token_revoke", args=[token.pk])
    client.force_login(stranger)
    assert token.name not in client.get(reverse("account_tokens")).content.decode()
    assert (
        client.get(url).status_code
        == client.post(url, {"reason": "Wrong owner"}).status_code
        == 404
    )
    with pytest.raises(AccessToken.DoesNotExist):
        tokens.revoke(actor=stranger, pk=token.pk, reason="Wrong owner")
    client.force_login(admin)
    assert token.name in client.get(reverse("account_tokens")).content.decode()
    assert "reason" in client.post(url, {"reason": " "}).context["form"].errors
    with pytest.raises(ValidationError):
        tokens.revoke(actor=admin, pk=token.pk, reason=" ")
    assert client.post(url, {"reason": "Script retired"}).status_code == 302
    assert client.post(url, {"reason": "Again"}).context["form"].errors
    event = events_for(token).get(action="token.revoke")
    assert (event.actor, event.reason) == (admin, "Script retired")


def test_revoke_rechecks_account_after_locking_token(client, make_user):
    owner = make_user("demo-stale", "viewer")
    client.force_login(owner)
    client.post(reverse("account_token_create"), DATA)
    token = owner.access_tokens.get()
    User.objects.filter(pk=owner.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        tokens.revoke(actor=owner, pk=token.pk, reason="")
    assert owner.access_tokens.get().revoked_at is None


def test_staff_role_and_private_account_required(client, make_user):
    for user, expected in (
        (make_user("demo-unassigned", is_superuser=True), 403),
        (make_user("demo-public", "admin", credentials_locked=True), 302),
    ):
        client.force_login(user)
        assert client.get(reverse("account_tokens")).status_code == expected
        assert client.post(reverse("account_token_create"), DATA).status_code == expected
        with pytest.raises(PermissionDenied):
            tokens.issue(actor=user, **DATA)
    assert not AccessToken.objects.exists()


def test_audit_failure_rolls_back_creation_and_revocation(client, make_user, monkeypatch):
    user = make_user("demo-rollback", "manager")
    client.force_login(user)
    url = reverse("account_token_create")
    client.post(url, DATA)
    token = user.access_tokens.get()

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(tokens, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        client.post(url, DATA)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        tokens.revoke(actor=user, pk=token.pk, reason="")
    assert user.access_tokens.get().revoked_at is None


@pytest.mark.django_db(transaction=True)
def test_two_issues_compete_for_last_active_slot(make_user):
    user = make_user("demo-cap", "technician")
    now = timezone.now()
    for i in range(6):
        user.access_tokens.create(
            name=f"Script {i}",
            digest=hashlib.sha256(str(i).encode()).hexdigest(),
            created_at=now - timedelta(days=1),
            expires_at=now if i == 0 else now + timedelta(days=1),
            revoked_at=now if i == 1 else None,
        )

    def attempt(_):
        try:
            client = Client()
            client.force_login(user)
            result = client.post(reverse("account_token_create"), DATA)
            # Django's template capture signal is shared by both test clients.
            assert result.status_code == 200
            return b"data-vr-form-done" in result.content
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, range(2))) == [False, True]
    assert user.access_tokens.count() == 7
