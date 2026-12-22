"""Personal access to the read-only interface. Never snapshot a credential."""

import hashlib
import secrets
from datetime import timedelta

from allauth.account.adapter import get_adapter
from allauth.mfa.base.forms import ReauthenticateForm
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.audit import record_event

from .models import AccessToken, User
from .roles import has_role, require_role, require_staff

ACTIVE_LIMIT = 5
MAX_DAYS = 365


def _require_private_account(actor):
    require_staff(actor)
    if actor.credentials_locked:
        raise PermissionDenied


def visible_tokens(actor):
    _require_private_account(actor)
    tokens = AccessToken.objects.defer("digest").select_related("owner")
    return tokens if has_role(actor, "admin") else tokens.filter(owner=actor)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@sensitive_variables()
@transaction.atomic
def issue(*, actor, name, days, password="", code=""):
    # Serialize slots on the owner, even when there are no tokens yet.
    owner = User.objects.select_for_update().get(pk=actor.pk)
    _require_private_account(owner)
    if not name.strip() or len(name) > 80 or not 1 <= days <= MAX_DAYS:
        raise ValidationError("Enter a token name and a valid lifetime.")
    if (
        owner.access_tokens.filter(revoked_at=None, expires_at__gt=timezone.now()).count()
        >= ACTIVE_LIMIT
    ):
        raise ValidationError("You have five active tokens. Revoke one before creating another.")
    if code:
        confirmation = ReauthenticateForm({"code": code}, user=owner)
        if not confirmation.is_valid():
            raise ValidationError(confirmation.errors.as_data())
        confirmation.save()
    elif not password or not get_adapter().reauthenticate(owner, password):
        raise ValidationError({"password": "Confirm your current password."})

    value = secrets.token_urlsafe(32)
    now = timezone.now()
    token = AccessToken.objects.create(
        owner=owner,
        name=name.strip(),
        digest=_digest(value),
        created_at=now,
        expires_at=now + timedelta(days=days),
    )
    record_event(
        actor=owner,
        action="token.issue",
        obj=token,
        after={"name": token.name, "owner": owner.pk, "expires_at": token.expires_at.isoformat()},
    )
    return value


@transaction.atomic
def revoke(*, actor, pk, reason):
    token = visible_tokens(actor).select_for_update(of=("self",)).get(pk=pk)
    # The actor may have lost access while waiting for the token lock.
    actor = User.objects.get(pk=actor.pk)
    _require_private_account(actor)
    if actor.pk != token.owner_id:
        require_role(actor, "admin")
        if not reason.strip():
            raise ValidationError({"reason": "Give a reason for revoking another person's token."})
    now = timezone.now()
    if token.revoked_at or token.expires_at <= now:
        raise ValidationError("This token is no longer active. Refresh Access tokens.")
    token.revoked_at = now
    token.save(update_fields=["revoked_at"])
    record_event(
        actor=actor,
        action="token.revoke",
        obj=token,
        before={"revoked_at": None},
        after={"owner": token.owner_id, "revoked_at": now.isoformat()},
        reason=reason.strip(),
    )


@sensitive_variables()
def bearer_token(request):
    """Within the API transaction, serialize use against revocation. Return known tokens
    even when no longer valid so the access log can attribute refused calls."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value:
        return None
    # Load the owner separately after any wait for concurrent use or revocation.
    return AccessToken.objects.select_for_update().filter(digest=_digest(value)).first()
