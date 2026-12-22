from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from accounts import summaries
from accounts.models import DailySummary, User
from core.models import AuditEvent
from specimens.models import Participant, Specimen

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def configured(settings):
    settings.DAILY_SUMMARY_ORIGIN = "https://staff.example.invalid"


def verify(user):
    return user.emailaddress_set.create(email=user.email, primary=True, verified=True)


def test_preference_is_personal_requires_verified_primary_and_is_audited(client, make_user):
    user = make_user("summary", "viewer")
    other = make_user("other", "manager")
    url = reverse("account_daily_summary")
    page = reverse("account_email")
    assert client.post(url, {"summary": "on"}).status_code == 302
    client.force_login(user)
    assert client.get(url).status_code == 405
    assert client.post(url, {}).status_code == 400
    assert client.post(url, {"summary": "on"}).status_code == 302
    assert not DailySummary.objects.exists()
    verify(user)
    response = client.get(page)
    assert b"Turn on daily summary" in response.content
    assert not DailySummary.objects.exists()
    saved = client.post(url, {"summary": "on", "user": other.pk}, follow=True)
    assert b"Turn off daily summary" in saved.content
    assert DailySummary.objects.get().user == user
    client.post(url, {"summary": "off"})
    assert not DailySummary.objects.get().enabled
    events = AuditEvent.objects.filter(actor=user, action="summary.preference")
    assert [e.after for e in events] == [{"enabled": True}, {"enabled": False}]


@pytest.mark.parametrize("block", ["dummy", "origin", "role", "locked"])
def test_disabled_or_ineligible_has_no_control_or_direct_access(client, make_user, settings, block):
    user = make_user("ineligible", "manager")
    verify(user)
    if block == "dummy":
        settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
    elif block == "origin":
        settings.DAILY_SUMMARY_ORIGIN = ""
    elif block == "role":
        user.groups.clear()
    else:
        user.credentials_locked = True
        user.save()
    client.force_login(user)
    url = reverse("account_daily_summary")
    assert url.encode() not in client.get(reverse("account_email")).content
    assert client.post(url, {"summary": "on"}).status_code == (302 if block == "locked" else 403)
    with pytest.raises(PermissionDenied):
        summaries.set_summary(actor=user, enabled=True)


def test_summary_matches_home_queues_and_follows_current_permissions(
    client, monkeypatch, mailoutbox, settings
):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo")
    manager = User.objects.get(username="demo_manager")
    address = verify(manager)
    manager.email = manager.email.upper()
    manager.save(update_fields=["email"])
    client.force_login(manager)
    queues = client.get("/").context["queues"]
    assert any(q["key"] == "request_decide" and q["count"] for q in queues)
    call_command("send_daily_summaries")
    assert not mailoutbox
    summaries.set_summary(actor=manager, enabled=True)
    call_command("send_daily_summaries")
    summaries.set_summary(actor=manager, enabled=False)
    summaries.set_summary(actor=manager, enabled=True)
    call_command("send_daily_summaries")
    (message,) = mailoutbox
    assert message.to == [address.email]
    for row in queues:
        line = f"{row['label']}: {row['count']}"
        assert (line in message.body) == bool(row["count"])
        assert (settings.DAILY_SUMMARY_ORIGIN + row["url"] in message.body) == bool(row["count"])
        if row.get("note"):
            assert row["note"] not in message.body
    for value in [
        *Participant.objects.values_list("code", flat=True),
        *Specimen.objects.values_list("accession", flat=True),
    ]:
        assert value not in message.body
    event = AuditEvent.objects.get(action="summary.sent")
    assert event.actor == manager and event.after == {"day": timezone.localdate().isoformat()}

    # No mail after withdrawal of eligibility, even with work waiting on a new day.
    tomorrow = timezone.localdate() + timedelta(days=1)
    monkeypatch.setattr(summaries.timezone, "localdate", lambda: tomorrow)
    manager.is_active = False
    manager.save()
    call_command("send_daily_summaries")
    manager.is_active = True
    manager.save()
    address.verified = False
    address.save()
    call_command("send_daily_summaries")
    address.verified = True
    address.save()
    manager.user_permissions.clear()
    call_command("send_daily_summaries")
    assert len(mailoutbox) == 2
    assert "Requests awaiting my decision" not in mailoutbox[-1].body


def test_nothing_waiting_leaves_today_available(make_user, mailoutbox):
    user = make_user("empty", "technician")
    verify(user)
    summaries.set_summary(actor=user, enabled=True)
    call_command("send_daily_summaries")
    assert not mailoutbox
    assert DailySummary.objects.get().last_attempt_on is None
    assert not AuditEvent.objects.filter(action="summary.sent").exists()


def waiting(user):
    return [
        {
            "key": "test",
            "label": "Waiting",
            "url": "/list/",
            "count": 2,
            "oldest_at": timezone.now() - timedelta(hours=2),
            "note": "Private text",
        }
    ]


def test_backend_failure_is_isolated_and_does_not_leak_or_duplicate(
    make_user, mailoutbox, monkeypatch, capsys
):
    monkeypatch.setattr(summaries, "home_queues", waiting)
    first = make_user("first", "viewer")
    second = make_user("second", "manager")
    for user in (first, second):
        verify(user)
        summaries.set_summary(actor=user, enabled=True)
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    send = summaries.send_mail

    def fail_one(subject, body, sender, recipients, **kwargs):
        if recipients == [first.email]:
            raise OSError(first.email)
        return send(subject, body, sender, recipients, **kwargs)

    monkeypatch.setattr(summaries, "send_mail", fail_one)
    with pytest.raises(CommandError):
        call_command("send_daily_summaries")
    assert first.email not in capsys.readouterr().err
    assert AuditEvent.objects.get(action="summary.sent").actor == second
    assert "2 hours ago" in mailoutbox[0].body.replace("\xa0", " ")
    call_command("send_daily_summaries")
    assert len(mailoutbox) == 1


@pytest.mark.django_db(transaction=True)
def test_overlapping_commands_reserve_one_send(make_user, monkeypatch, mailoutbox):
    user = make_user("overlap", "viewer")
    verify(user)
    summaries.set_summary(actor=user, enabled=True)
    monkeypatch.setattr(summaries, "home_queues", waiting)
    start = Barrier(2)

    def run():
        try:
            start.wait(timeout=5)
            return summaries.send_summary(user.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(run) for _ in range(2)]
        assert sorted(r.result(timeout=10) for r in results) == [False, True]
    assert len(mailoutbox) == 1
    assert AuditEvent.objects.filter(action="summary.sent").count() == 1


def test_recipient_must_still_be_verified_after_calculation(make_user, monkeypatch, mailoutbox):
    user = make_user("changed", "viewer")
    address = verify(user)
    summaries.set_summary(actor=user, enabled=True)

    def change_address(actor):
        address.verified = False
        address.save()
        return waiting(actor)

    monkeypatch.setattr(summaries, "home_queues", change_address)
    call_command("send_daily_summaries")
    assert not mailoutbox
    assert DailySummary.objects.get().last_attempt_on is None


def test_calculation_crossing_midnight_reserves_the_new_day(make_user, monkeypatch, mailoutbox):
    user = make_user("overnight", "viewer")
    verify(user)
    summaries.set_summary(actor=user, enabled=True)
    tomorrow = timezone.localdate() + timedelta(days=1)

    def cross_midnight(actor):
        monkeypatch.setattr(timezone, "localdate", lambda: tomorrow)
        return waiting(actor)

    monkeypatch.setattr(summaries, "home_queues", cross_midnight)
    call_command("send_daily_summaries")
    call_command("send_daily_summaries")
    assert len(mailoutbox) == 1
    assert DailySummary.objects.get().last_attempt_on == tomorrow


def test_stalled_smtp_connection_has_a_timeout(make_user, monkeypatch, settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    user = make_user("timeout", "viewer")
    verify(user)
    summaries.set_summary(actor=user, enabled=True)
    monkeypatch.setattr(summaries, "home_queues", waiting)
    timeouts = []

    def stalled(*args, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        raise TimeoutError

    monkeypatch.setattr("smtplib.SMTP", stalled)
    with pytest.raises(CommandError):
        call_command("send_daily_summaries")
    assert timeouts == [30]
    assert not AuditEvent.objects.filter(action="summary.sent").exists()
