"""Dashboard waiting counts and ages come from current custody, holds and requests."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from specimens import dashboard, services
from specimens.models import CustodyEvent
from storage import services as storage

from .conftest import ago, ask_disposal, check_in, check_out, fresh, hold, release, stored

pytestmark = pytest.mark.django_db


def test_viewer_disposal_counts_cover_all_current_requests_and_separate_the_explicit_grant(
    people, world
):
    technician, reviewer = people["technician"], people["approver"]
    own = ask_disposal(reviewer, stored(technician, world, "A1"))
    other = ask_disposal(technician, stored(technician, world, "A2"))
    stale = stored(technician, world, "A3")
    ask_disposal(technician, stale)
    hold(technician, stale, occurred_at=timezone.now())

    # A former operator keeps the individual permission but now has only the viewer role.
    reviewer.groups.set(people["viewer"].groups.all())
    queues = {row["key"]: row for row in dashboard.status_waiting(reviewer)}
    assert queues["disposal_pending"]["count"] == 2
    assert queues["disposal_pending"]["oldest_at"] == own.recorded_at
    assert queues["disposal_awaiting"]["count"] == 1
    assert queues["disposal_awaiting"]["oldest_at"] == other.recorded_at
    assert dashboard.bench_decisions(reviewer) == []
    assert dashboard.status_waiting(people["nobody"]) == []


def test_held_count_is_per_specimen_and_age_comes_from_the_oldest_still_active_hold(people, world):
    technician = people["technician"]
    specimen = stored(technician, world)
    closed = hold(technician, specimen, "use", occurred_at=ago(250))
    release(people["manager"], closed, occurred_at=ago(240))
    current = hold(technician, specimen, "disposal", occurred_at=ago(230))
    hold(technician, specimen, "use", occurred_at=ago(220))

    queues = {row["key"]: row for row in dashboard.status_waiting(people["viewer"])}
    assert queues["held"]["count"] == 1
    assert queues["held"]["oldest_at"] == current.occurred_at


def test_longest_checkouts_are_bounded_and_keep_the_original_clock_and_actor(
    people, world, monkeypatch, django_assert_num_queries
):
    tech, other, manager = people["technician"], people["technician2"], people["manager"]
    closed = stored(tech, world, "A1")
    check_out(tech, closed, tech)
    check_in(tech, closed, world.position("A1"))

    now = timezone.now()
    corrected = stored(tech, world, "A2")
    check_out(tech, corrected, other, now - timedelta(minutes=40))
    event = fresh(corrected).open_checkout
    services.correct_custody(
        actor=manager,
        event_id=event.pk,
        expected_revision=corrected.revision,
        values={"to_custodian_id": manager.pk},
        reason="Correct recipient",
    )
    still_out = [(event.occurred_at, corrected.pk)]
    for position, minutes in (("A3", 60), ("B1", 60), ("B2", 20), ("B3", 30), ("C1", 10)):
        specimen = stored(tech, world, position)
        checked_out_at = now - timedelta(minutes=minutes)
        check_out(tech, specimen, other, checked_out_at)
        still_out.append((checked_out_at, specimen.pk))

    monkeypatch.setattr(timezone, "now", lambda: now)
    rows = dashboard.longest_checkouts(tech)
    assert [(row.open_checkout.occurred_at, row.pk) for row in rows] == sorted(still_out)[:5]
    with django_assert_num_queries(0):
        assert all(
            row.accession and row.open_checkout.actor.get_username() == tech.username
            for row in rows
        )
        assert all(row.open_checkout.actor.get_full_name() == tech.get_full_name() for row in rows)
        assert [row.out_for for row in rows] == [
            "1 h 0 min",
            "1 h 0 min",
            "40 min",
            "30 min",
            "20 min",
        ]
    assert dashboard.longest_checkouts(people["nobody"]) == []


def test_longest_checkouts_identify_returns_and_use_the_return_recorder_and_time(
    people, world, monkeypatch, django_assert_num_queries
):
    actor, recipient = people["technician"], people["technician2"]
    specimen = stored(actor, world)
    now = timezone.now()
    check_out(actor, specimen, actor, now - timedelta(hours=2))
    with storage.operation():
        storage.lock_gate()
        services.dispatch_specimen(
            actor=actor,
            specimen_id=specimen.pk,
            expected_revision=fresh(specimen).revision,
            destination="Example institution",
            occurred_at=now - timedelta(hours=1),
            reason="Shipment dispatched",
        )
        returned = services.record_return(
            actor=actor,
            specimen_id=specimen.pk,
            expected_revision=fresh(specimen).revision,
            quantity=Decimal("1.5"),
            supplied_text="1.5",
            recipient_id=recipient.pk,
            thaw_count=None,
            source="Example institution",
            occurred_at=now - timedelta(minutes=20),
            reason="Returned unused",
        )

    monkeypatch.setattr(timezone, "now", lambda: now)
    (row,) = dashboard.longest_checkouts(recipient)
    with django_assert_num_queries(0):
        assert row.open_checkout.pk == returned.pk
        assert row.open_checkout.kind == CustodyEvent.Kind.RETURN
        assert row.open_checkout.actor.get_username() == actor.username
        assert row.out_for == "20 min"
