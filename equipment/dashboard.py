"""Equipment work and risk queues for staff dashboards.

Each queue counts the rows its linked list shows: the count runs the list's own filter
(`lists.filtered`) with the same parameters as the link, so the two cannot drift. The 30-day
horizon is a display choice for the queue, not a maintenance policy.
"""

from django.db.models import Count, Min
from django.urls import reverse

from accounts.roles import has_role

from . import lists, queries
from .services import MANAGE_ROLES, OPERATE_ROLES, READ_ROLES


def _queue(user, list_key, params, *, key, label, tone, note="", **dates):
    _, rows = lists.filtered(lists.SPECS[list_key], params, user)
    return {
        "key": key,
        "label": label,
        "url": reverse(f"equipment:{list_key}-list", query=params),
        "oldest_at": None,
        "note": note,
        "tone": tone,
        **rows.aggregate(count=Count("pk"), **dates),
    }


def bench_work(user):
    """Readings that an operator can address by recording an excursion or a correction."""
    if not has_role(user, *OPERATE_ROLES):
        return []
    return [
        _queue(
            user,
            "reading",
            {"outside": "uncovered"},
            key="uncovered_readings",
            label="Readings outside limits without an excursion",
            tone="danger",
            note="Outside the limits your repository set; record an excursion or correct "
            "the reading.",
            oldest_at=Min("measured_at"),
        )
    ]


def _open_excursions(user):
    return _queue(
        user,
        "excursion",
        {"status": "active"},
        key="open_excursions",
        label="Open temperature excursions",
        tone="warning",
        note="Open or awaiting review.",
        oldest_at=Min("started_at"),
    )


def _overdue_maintenance(user):
    return _queue(
        user,
        "due",
        {"state": "overdue"},
        key="maintenance_overdue",
        label="Maintenance and calibration overdue",
        tone="danger",
        note="Past the next due date recorded on the latest event.",
        due_on=Min("next_due_on"),
    )


def _level_and_maintenance_risks(user, *, show_dates):
    levels = {"oldest_at": Min("latest_level_at")} if show_dates else {}
    maintenance = {"due_on": Min("next_due_on")} if show_dates else {}
    return [
        _queue(
            user,
            "equipment",
            {"low_level": "on"},
            key="low_ln2",
            label="LN2 vessels below their low level",
            tone="warning",
            note="Latest recorded level is below the level your repository set.",
            **levels,
        ),
        _overdue_maintenance(user),
        _queue(
            user,
            "due",
            {"state": "upcoming", "within": queries.DASHBOARD_HORIZON},
            key="maintenance_upcoming",
            label=f"Maintenance and calibration due in {queries.DASHBOARD_HORIZON} days",
            tone="info",
            **maintenance,
        ),
    ]


def bench_risks(user):
    """Current equipment risks, with the age of measurements and the recorded due dates."""
    if not has_role(user, *READ_ROLES):
        return []
    return [_open_excursions(user), *_level_and_maintenance_risks(user, show_dates=True)]


def manager_decisions(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    return [
        _queue(
            user,
            "excursion",
            {"awaiting_me": "on"},
            key="excursion_review",
            label="Excursions awaiting my review",
            tone="progress",
            note="Submitted by other people; you cannot close your own.",
            oldest_at=Min("submitted_at"),
        )
    ]


def manager_risks(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    return [_overdue_maintenance(user)]


def queues(user):
    """[{label, count, url, oldest_at, note, tone}] for the user's roles; [] without a read role."""
    if not has_role(user, *READ_ROLES):
        return []
    result = bench_work(user)
    result.append(_open_excursions(user))
    result.extend(manager_decisions(user))
    result.extend(_level_and_maintenance_risks(user, show_dates=False))
    return result
