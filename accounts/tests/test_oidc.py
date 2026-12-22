"""Exercise real allauth redirects, callbacks and MFA with synthetic HTTP responses."""

import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
import requests
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.totp.internal import auth as totp_auth
from allauth.mfa.totp.internal.auth import TOTP, format_hotp_value, generate_totp_secret, hotp_value
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.contrib.auth.models import Permission
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import can_approve_disposal, can_decide_requests, effective_roles
from config.oidc import provider_apps
from core.models import AuditEvent

pytestmark = pytest.mark.django_db
ISSUER = "https://campus.example.invalid"
START = "/accounts/oidc/campus/login/"
CALLBACK = START + "callback/"
APP = {"name": "Test campus", "issuer": ISSUER, "client_id": "demo", "secret": "synthetic"}


@pytest.fixture
def institution(settings, monkeypatch):
    second = dict(APP, name="Other campus", issuer="https://other.example.invalid")
    settings.SOCIALACCOUNT_PROVIDERS = {
        "openid_connect": {
            **settings.SOCIALACCOUNT_PROVIDERS["openid_connect"],
            "APPS": provider_apps(json.dumps({"campus": APP, "other": second})),
        }
    }
    claims = {"sub": "subject", "email": "BENCH@example.invalid", "email_verified": True}
    token = {"iss": ISSUER, "sub": "subject", "aud": "demo", "exp": int(time.time()) + 300}
    config = {
        "issuer": ISSUER,
        "authorization_endpoint": ISSUER + "/authorize",
        "token_endpoint": ISSUER + "/token",
        "userinfo_endpoint": ISSUER + "/userinfo",
        "jwks_uri": ISSUER + "/jwks",
    }

    def respond(self, method, url, **kwargs):
        if url == ISSUER + "/.well-known/openid-configuration":
            data = config
        elif url == config["token_endpoint"]:
            assert method == "POST" and kwargs["data"]["code_verifier"]
            data = {"access_token": "stub-access", "id_token": jwt.encode(token, "x" * 32)}
        else:
            assert url == config["userinfo_endpoint"]
            data = claims
        response = requests.Response()
        response.status_code = 200
        response.headers["content-type"] = "application/json"
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(requests.Session, "request", respond)
    return claims, token, config


def start(client):
    response = client.post(START, {"next": "/accounts/password/", "process": "connect"})
    url = urlsplit(response.context["redirect_to"])
    assert url.netloc == "campus.example.invalid"
    query = parse_qs(url.query)
    assert query["redirect_uri"] == ["http://testserver" + CALLBACK]
    assert query["code_challenge_method"] == ["S256"]
    assert set(query["scope"][0].split()) == {"openid", "email"}
    return {"state": query["state"][0], "code": "synthetic"}


def sign_in(client):
    return client.get(CALLBACK, start(client))


def test_unconfigured_and_invalid_settings(client, settings):
    settings.SOCIALACCOUNT_PROVIDERS = {"openid_connect": {"APPS": []}}
    assert b"/accounts/oidc/" not in client.get(reverse("account_login")).content
    assert client.post(START).status_code == client.get(CALLBACK).status_code == 404
    assert client.get("/accounts/3rdparty/connections/").status_code == 404
    for raw in ("bad json", "[]", json.dumps({"a": dict(APP, issuer="http://example.invalid")})):
        with pytest.raises(ImproperlyConfigured, match="OIDC_PROVIDERS"):
            provider_apps(raw)


def test_login_offers_each_institution_and_requires_csrf_and_state(client, institution):
    page = client.get(reverse("account_login")).content.decode()
    assert "Sign in with Test campus" in page and "Sign in with Other campus" in page
    assert APP["secret"] not in page
    assert client.get(START).status_code == 405
    assert Client(enforce_csrf_checks=True).post(START).status_code == 403
    params = start(client)
    assert Client().get(CALLBACK, params).url == reverse("account_login")
    assert client.get(CALLBACK, {**params, "error": "access_denied"}).url == reverse(
        "account_login"
    )
    assert client.get(CALLBACK, params).url == reverse("account_login")
    assert "_auth_user_id" not in client.session


def test_verified_email_links_once_and_preserves_local_access(client, institution, make_user):
    user = make_user("bench", "technician")
    user.user_permissions.add(Permission.objects.get(codename="approve_disposal"))
    # Unrelated profile data must not override the verified claim.
    institution[0]["userinfo"] = {"email": "unrelated@example.invalid"}
    password = user.password
    assert sign_in(client).url == "/accounts/password/"
    assert client.session["_auth_user_id"] == str(user.pk)
    user.refresh_from_db()
    assert user.password == password
    assert effective_roles(user) == {"technician"}
    assert can_approve_disposal(user) and not can_decide_requests(user)
    link = SocialAccount.objects.get()
    assert link.user == user and not link.extra_data and not SocialToken.objects.exists()
    assert User.objects.count() == 1
    client.logout()
    # A new email on the same subject must never switch the local identity.
    other = make_user("other", "admin")
    institution[0]["email"] = other.email
    assert sign_in(client).url == "/accounts/password/"
    assert client.session["_auth_user_id"] == str(user.pk)
    event = AuditEvent.objects.get(action="account.institution_linked")
    assert event.actor == user and event.object_id == str(user.pk)
    assert event.after == {"provider": "campus", "link_id": link.pk}
    client.logout()
    user.is_active = False
    user.save()
    assert sign_in(client).url == reverse("account_login")
    assert "_auth_user_id" not in client.session


def test_verified_token_email_must_agree_with_userinfo(client, make_user, institution):
    user = make_user("bench", "manager")
    info, token, _ = institution
    del info["email_verified"]
    token.update(email="different@example.invalid", email_verified=True)
    assert sign_in(client).url == reverse("account_login")
    assert not SocialAccount.objects.exists()
    token["email"] = info["email"]
    assert sign_in(client).url == "/accounts/password/"
    assert SocialAccount.objects.get().user == user


@pytest.mark.parametrize(
    "problem",
    [
        "absent",
        "inactive",
        "locked",
        "roleless",
        "ambiguous",
        "unverified",
        "string",
        "subject",
        "audience",
        "additional_audience",
        "authorized_party",
        "discovery",
        "endpoint",
    ],
)
def test_refusal_creates_nothing(client, make_user, institution, problem):
    info, token, config = institution
    if problem != "absent":
        roles = [] if problem == "roleless" else ["viewer"]
        make_user(
            "bench", *roles, is_active=problem != "inactive", credentials_locked=problem == "locked"
        )
    if problem == "ambiguous":
        make_user("BENCH", "manager")
    if problem in {"unverified", "string"}:
        info["email_verified"] = False if problem == "unverified" else "false"
    if problem == "subject":
        info["sub"] = "other"
    if problem == "audience":
        token["aud"] = "someone-else"
    if problem == "additional_audience":
        token["aud"] = ["demo", "other"]
    if problem == "authorized_party":
        token["azp"] = "other"
    before = User.objects.count()
    if problem in {"discovery", "endpoint"}:
        if problem == "discovery":
            config["issuer"] = "https://wrong.example.invalid"
        else:
            config["token_endpoint"] = None
        response = client.post(START)
    else:
        response = sign_in(client)
    assert response.url == reverse("account_login")
    assert "_auth_user_id" not in client.session and User.objects.count() == before
    assert not SocialAccount.objects.exists() and not AuditEvent.objects.exists()


@pytest.mark.parametrize("changed", [None, "email", "disabled", "issuer"])
def test_mfa_precedes_link_and_rechecks_account_and_provider(
    client, make_user, institution, settings, changed, monkeypatch
):
    user = make_user("bench", "viewer")
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    assert sign_in(client).url == reverse("mfa_authenticate")
    assert "_auth_user_id" not in client.session and not SocialAccount.objects.exists()
    assert "stub-access" not in str(dict(client.session))
    apps = settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"]
    if changed == "disabled":
        apps.clear()
    if changed == "issuer":
        apps[0]["settings"]["issuer"] += "/new"
    if changed == "email":
        user.email = "changed@example.invalid"
        user.save()
    # Pin only the authenticator clock so a real period rollover cannot change the code.
    now = int(time.time())
    monkeypatch.setattr(totp_auth, "time", SimpleNamespace(time=lambda: now))
    code = format_hotp_value(hotp_value(secret, now // mfa_settings.TOTP_PERIOD))
    response = client.post(reverse("mfa_authenticate"), {"code": code})
    if changed:
        assert response.url == reverse("account_login")
        assert "_auth_user_id" not in client.session and not SocialAccount.objects.exists()
    else:
        assert client.session["_auth_user_id"] == str(user.pk)
        assert SocialAccount.objects.get().user == user


def unlink_form(user, link):
    joined = timezone.localtime(user.date_joined)
    return {
        "username": user.username,
        "email": user.email,
        "is_active": "on",
        "groups": [user.groups.get().pk],
        "date_joined_0": joined.date(),
        "date_joined_1": joined.time().strftime("%H:%M:%S"),
        "socialaccount_set-TOTAL_FORMS": "1",
        "socialaccount_set-INITIAL_FORMS": "1",
        "socialaccount_set-0-id": link.pk,
        "socialaccount_set-0-user": user.pk,
        "socialaccount_set-0-DELETE": "on",
    }


def test_superuser_can_only_unlink_and_audit_is_atomic(make_user, client, monkeypatch):
    user = make_user("bench", "viewer")
    link = SocialAccount.objects.create(user=user, provider="campus", uid="hidden-subject")
    url = reverse("admin:accounts_user_change", args=[user.pk])
    form = unlink_form(user, link)
    client.force_login(make_user("admin", "admin", is_staff=True))
    assert client.post(url, form).status_code == 403
    owner = make_user("owner", is_staff=True, is_superuser=True)
    client.force_login(owner)
    page = client.get(url).content
    assert b"campus" in page and b"hidden-subject" not in page
    assert b"socialaccount_set-0-DELETE" in page
    for model in ("socialaccount", "socialtoken", "socialapp"):
        assert client.get(f"/admin/socialaccount/{model}/").status_code == 404

    def broken(**kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("accounts.admin.record_event", broken)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(url, form)
    assert SocialAccount.objects.get() == link
    assert client.post(url, form).status_code == 302
    assert not SocialAccount.objects.exists()
    event = AuditEvent.objects.get(action="account.institution_unlinked")
    assert event.actor == owner and event.object_id == str(user.pk)
    assert event.before == {"provider": "campus", "link_id": link.pk}


def test_failed_audit_cannot_link_or_sign_in(make_user, client, institution, monkeypatch):
    make_user("bench", "viewer")

    def broken(**kwargs):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr("accounts.oidc.record_event", broken)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        sign_in(client)
    assert not SocialAccount.objects.exists()
    assert "_auth_user_id" not in client.session


def test_stale_removal_is_not_a_second_unlink(make_user, client, monkeypatch):
    from accounts.admin import AccountAdmin

    user = make_user("bench", "viewer")
    link = SocialAccount.objects.create(user=user, provider="campus", uid="old-link")
    owner = make_user("owner", is_staff=True, is_superuser=True)
    client.force_login(owner)
    original = AccountAdmin.save_formset

    def concurrent_removal(self, request, form, formset, change):
        SocialAccount.objects.filter(pk=link.pk).delete()
        original(self, request, form, formset, change)

    monkeypatch.setattr(AccountAdmin, "save_formset", concurrent_removal)
    response = client.post(
        reverse("admin:accounts_user_change", args=[user.pk]), unlink_form(user, link)
    )
    assert response.status_code == 302 and not SocialAccount.objects.exists()
    assert not AuditEvent.objects.filter(action="account.institution_unlinked").exists()
