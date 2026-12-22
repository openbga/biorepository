"""Daily staff mail, scoped to the recipient's home dashboard."""

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import get_connection, send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.timesince import timesince

from core.audit import record_event
from core.dashboards import home_queues

from .models import DailySummary, User
from .roles import ROLES, has_role, require_staff


def available():
    return bool(settings.DAILY_SUMMARY_ORIGIN) and (
        settings.EMAIL_BACKEND != "django.core.mail.backends.dummy.EmailBackend"
    )


def verified_primary(user):
    return (
        user.emailaddress_set.filter(email__iexact=user.email, primary=True, verified=True)
        .values_list("email", flat=True)
        .first()
    )


@transaction.atomic
def set_summary(*, actor, enabled):
    user = User.objects.select_for_update().get(pk=actor.pk)
    require_staff(user)
    if user.credentials_locked or not available():
        raise PermissionDenied
    if enabled and not verified_primary(user):
        raise ValidationError("Verify your primary email address first.")
    choice, _ = DailySummary.objects.get_or_create(user=user)
    if choice.enabled == enabled:
        return
    choice.enabled = enabled
    choice.save(update_fields=["enabled"])
    record_event(
        actor=user,
        action="summary.preference",
        obj=choice,
        before={"enabled": not enabled},
        after={"enabled": enabled},
    )


def _body(user):
    now = timezone.now()
    lines = []
    for row in home_queues(user):
        if not row["count"]:
            continue
        # End-of-use rows include an agreement number. Keep it in the filter link only.
        label = (
            "Shipments missing end of use"
            if row["key"].startswith("shipment_end_use_")
            else row["label"]
        )
        line = f"{label}: {row['count']}"
        if oldest := row.get("oldest_at"):
            age = timesince(oldest, now)
            line += " (just now)" if age.startswith("0") else f" (oldest {age} ago)"
        lines.append(f"{line}\n{settings.DAILY_SUMMARY_ORIGIN}{row['url']}")
    return "\n\n".join(lines)


@transaction.atomic(durable=True)
def _prepare(user_id):
    # Both preference edits and competing schedulers serialize on this account.
    user = User.objects.select_for_update().get(pk=user_id)
    if user.credentials_locked or not has_role(user, *ROLES):
        return None
    choice = user.daily_summary
    if not choice.enabled or choice.last_attempt_on == timezone.localdate():
        return None
    body = _body(user)
    if not body:
        return None
    # Verification belongs to allauth's address row. Use that exact address, and
    # reserve the day at dispatch even if the query crossed local midnight.
    recipient = verified_primary(user)
    today = timezone.localdate()
    if not recipient or choice.last_attempt_on == today:
        return None
    # Commit the day before contacting the mail server. Even if it accepts mail and
    # then disconnects, a second run must not send another copy.
    choice.last_attempt_on = today
    choice.save(update_fields=["last_attempt_on"])
    record_event(actor=user, action="summary.attempt", obj=choice, after={"day": today.isoformat()})
    return choice, recipient, body


def send_summary(user_id):
    if not available() or not (prepared := _prepare(user_id)):
        return False
    choice, recipient, body = prepared
    sent = send_mail(
        "OpenBGA Biorepository · Waiting work",
        body,
        None,
        [recipient],
        connection=get_connection(timeout=30),
    )
    if not sent:
        raise RuntimeError("The mail backend did not accept the summary.")
    with transaction.atomic():
        record_event(
            actor=choice.user,
            action="summary.sent",
            obj=choice,
            after={"day": choice.last_attempt_on.isoformat()},
        )
    return True
