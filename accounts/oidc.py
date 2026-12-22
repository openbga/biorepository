"""Institutional sign-in through allauth, for existing staff only."""

import hashlib

from allauth.account.stages import LoginStage
from allauth.account.utils import get_next_redirect_url
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter, get_adapter
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from allauth.socialaccount.providers.base import AuthProcess, ProviderException
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView
from allauth.socialaccount.providers.openid_connect.provider import OpenIDConnectProvider
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from requests import RequestException

from core.audit import record_event

from .models import User
from .roles import ROLES, has_role


def refused(request):
    messages.error(
        request,
        "Institutional sign-in could not be completed. Try again or contact your administrator.",
    )
    return redirect("account_login")


class InstitutionAdapter(DefaultSocialAccountAdapter):
    def list_apps(self, request, provider=None, client_id=None):
        # Only the operator's environment can designate a trusted issuer.
        return [
            SocialApp(provider="openid_connect", **app)
            for app in settings.SOCIALACCOUNT_PROVIDERS["openid_connect"]["APPS"]
            if provider in (None, app["provider_id"]) and client_id in (None, app["client_id"])
        ]

    def on_authentication_error(self, request, provider, **kwargs):
        raise ImmediateHttpResponse(refused(request))

    def pre_social_login(self, request, sociallogin):
        if (
            request.user.is_authenticated
            or sociallogin.state.get("process") != AuthProcess.LOGIN
            or not eligible(sociallogin.user)
        ):
            raise ImmediateHttpResponse(refused(request))


class InstitutionOAuth(OpenIDConnectOAuth2Adapter):
    @property
    def openid_config(self):
        try:
            config = super().openid_config
            if config["issuer"] != self.get_provider().app.settings["issuer"] or not all(
                config[key].startswith("https://")
                for key in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint")
            ):
                raise ProviderException
        except AttributeError, KeyError, TypeError, ValueError:
            raise ProviderException from None
        return config


class InstitutionProvider(OpenIDConnectProvider):
    oauth2_adapter_class = InstitutionOAuth

    def sociallogin_from_response(self, request, response):
        # allauth has validated the ID token. Bind UserInfo to the same subject before
        # accepting its email. Keep profile claims and tokens out of the link and audit.
        token = response.get("id_token")
        info = response.get("userinfo")
        if not isinstance(token, dict) or not isinstance(info, dict):
            raise ProviderException
        # This deployment trusts only its own client as a token audience.
        client = self.app.client_id
        if token.get("aud") not in (client, [client]) or token.get("azp", client) != client:
            raise ProviderException
        subject = token.get("sub")
        if (
            not isinstance(subject, str)
            or not subject
            or info.get("sub") != subject
            or not token.get("exp")
        ):
            raise ProviderException
        claims = info
        if "email_verified" not in info:
            if "email" in info and info["email"] != token.get("email"):
                raise ProviderException
            claims = token
        email = claims.get("email")
        if not isinstance(email, str) or not email or claims.get("email_verified") is not True:
            raise ProviderException
        # A short provider ID may be reused after a change of issuer. Include the actual
        # issuer in the identity and fit even a 255-character subject in allauth's UID.
        uid = hashlib.sha256(f"{token['iss']}\0{subject}".encode()).hexdigest()
        return InstitutionLogin(
            provider=self,
            account=SocialAccount(provider=self.sub_id, uid=uid),
            email_addresses=self.extract_email_addresses({"userinfo": claims}),
        )


def eligible(user):
    return user and not user.credentials_locked and has_role(user, *ROLES)


class InstitutionLogin(SocialLogin):
    def lookup(self):
        # Default lookup writes the profile before MFA and can replace a local password
        # on an email match. Here the first step is strictly read-only.
        self._did_authenticate_by_email = None
        self.token = None
        link = SocialAccount.objects.filter(provider=self.account.provider, uid=self.account.uid)
        self.user = None
        if existing := link.select_related("user").first():
            self.account = existing
            self.user = existing.user
        else:
            try:
                self.user = User.objects.get(email__iexact=self.email_addresses[0].email)
            except User.DoesNotExist, User.MultipleObjectsReturned:
                pass


class LinkInstitution(LoginStage):
    """Last allauth stage, after any enrolled second factor."""

    key = "institution"

    def handle(self):
        identity = (self.login.signal_kwargs or {}).get("institution")
        if not identity:
            return None, True
        apps = get_adapter().list_apps(self.request, identity["provider"], identity["client_id"])
        if not apps or apps[0].settings["issuer"] != identity["issuer"]:
            return refused(self.request), False
        return self.complete(identity)

    @transaction.atomic
    def complete(self, identity):
        user = User.objects.select_for_update().get(pk=self.login.user.pk)
        links = SocialAccount.objects.select_for_update().filter(provider=identity["provider"])
        if not eligible(user):
            return refused(self.request), False
        if identity["link_id"]:
            # Unlinking while a challenge is pending invalidates that attempt.
            if not links.filter(pk=identity["link_id"], user=user, uid=identity["uid"]).exists():
                return refused(self.request), False
        else:
            matches = User.objects.filter(email__iexact=identity["email"])
            if (
                list(matches.values_list("pk", flat=True)) != [user.pk]
                or links.filter(user=user).exists()
            ):
                return refused(self.request), False
            link, created = links.get_or_create(
                provider=identity["provider"], uid=identity["uid"], defaults={"user": user}
            )
            if not created:
                return refused(self.request), False
            record_event(
                actor=user,
                action="account.institution_linked",
                obj=user,
                after={"provider": link.provider, "link_id": link.pk},
            )
        return None, True


@never_cache
@require_POST
def start(request, provider_id):
    if request.user.is_authenticated:
        return redirect("dashboard")
    try:
        provider = get_adapter().get_provider(request, provider_id)
        response = provider.redirect(
            request, process=AuthProcess.LOGIN, next_url=get_next_redirect_url(request)
        )
    except SocialApp.DoesNotExist:
        raise Http404 from None
    except ProviderException, OAuth2Error, RequestException, KeyError, ValueError:
        return refused(request)
    # A direct cross-origin redirect from the POST is blocked by form-action 'self'.
    return render(
        request,
        "socialaccount/login_redirect.html",
        {"provider": provider, "redirect_to": response.url},
    )


@never_cache
@require_GET
def callback(request, provider_id):
    try:
        return OAuth2CallbackView.adapter_view(InstitutionOAuth(request, provider_id))(request)
    except SocialApp.DoesNotExist:
        raise Http404 from None
    except ProviderException, OAuth2Error, RequestException, KeyError, ValueError:
        return refused(request)
