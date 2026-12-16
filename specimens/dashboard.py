"""Specimen work queues and recently stored specimens for the staff dashboard (core.views).

Each queue's count is computed with the same query its linked list runs, so the number on the
dashboard equals the number of rows the link shows.
"""

from django.db.models import Count, Min, Q
from django.urls import reverse
from django.utils import timezone

from accounts.roles import can_approve_disposal, effective_roles, has_role

from .models import CustodyEvent
from .queries import (
    REVIEW_HORIZON_DAYS,
    catalogue_queryset,
    disposal_queryset,
    format_duration,
    specimen_queryset,
)
from .services import MANAGE_ROLES, OPERATE_ROLES, READ_ROLES

UNSTORED = {"status": "available", "placed": "no", "checked_out": "no"}
CHECKED_OUT = {"checked_out": "yes"}
STORED = {"placed": "yes"}


def _url(name, params):
    return reverse(name) + "?" + "&".join(f"{k}={v}" for k, v in params.items())


def _checked_out():
    return {
        "key": "checked_out",
        "label": "Checked out",
        "url": _url("specimens:specimen-list", CHECKED_OUT),
        "note": "Out of storage now; time out of storage is running.",
        "tone": "warning",
        **specimen_queryset(CHECKED_OUT).aggregate(
            count=Count("pk"), oldest_at=Min("open_checkout__occurred_at")
        ),
    }


def _unstored():
    return {
        "key": "unstored",
        "label": "Registered, not stored",
        "url": _url("specimens:specimen-list", UNSTORED),
        "note": "Available specimens without a storage position.",
        "tone": "progress",
        **specimen_queryset(UNSTORED).aggregate(count=Count("pk"), oldest_at=Min("registered_at")),
    }


def _held():
    params = {"held": "yes"}
    return {
        "key": "held",
        "label": "On hold",
        "url": _url("specimens:specimen-list", params),
        "note": "",
        "tone": "hold",
        **specimen_queryset(params).aggregate(
            count=Count("pk", distinct=True),
            oldest_at=Min("holds__occurred_at", filter=Q(holds__release__isnull=True)),
        ),
    }


def _approved_disposals():
    params = {"state": "approved"}
    return {
        "key": "disposal_approved",
        "label": "Approved disposals to record",
        "url": _url("specimens:disposal-list", params),
        "note": "Dispose of the material, then record the disposal.",
        "tone": "info",
        **disposal_queryset(params).aggregate(
            count=Count("pk"), oldest_at=Min("decision__recorded_at")
        ),
    }


def _awaiting_approval(user):
    awaiting = disposal_queryset({"awaiting_me": True, "actor": user})
    return {
        "key": "disposal_awaiting",
        "label": "Disposal requests awaiting my approval",
        "url": _url("specimens:disposal-list", {"awaiting_me": "on"}),
        "note": "Requests by other people; you cannot approve your own.",
        "tone": "progress",
        **awaiting.aggregate(count=Count("pk"), oldest_at=Min("recorded_at")),
    }


def manager_followups(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    return [
        {
            "key": "collection_reviews",
            "label": f"Collection reviews due within {REVIEW_HORIZON_DAYS} days",
            "count": catalogue_queryset("collection", {"review_due": True}).count(),
            "url": _url("specimens:collection-list", {"review_due": "on"}),
            "tone": "info",
            "note": "Includes past dates recorded on the latest review.",
        }
    ]


def manager_decisions(user):
    if has_role(user, *MANAGE_ROLES) and can_approve_disposal(user):
        return [_awaiting_approval(user)]
    return []


def bench_decisions(user):
    roles = effective_roles(user)
    if "technician" in roles and "manager" not in roles and can_approve_disposal(user):
        return [_awaiting_approval(user)]
    return []


def status_waiting(user):
    if not has_role(user, *READ_ROLES):
        return []
    params = {"state": "pending"}
    pending = {
        "key": "disposal_pending",
        "label": "Disposal requests awaiting approval",
        "url": _url("specimens:disposal-list", params),
        "tone": "progress",
        **disposal_queryset(params).aggregate(count=Count("pk"), oldest_at=Min("recorded_at")),
    }
    rows = [pending, _checked_out(), _held()]
    if can_approve_disposal(user):
        rows.append(_awaiting_approval(user))
    return rows


def journey_work(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    return [_unstored(), _checked_out(), _held(), _approved_disposals()]


def bench_work(user):
    """Specimen queues shown on the bench dashboard, in bench work order."""
    if not has_role(user, *READ_ROLES):
        return []
    result = [_unstored(), _checked_out()]
    if has_role(user, *OPERATE_ROLES):
        result.append(_approved_disposals())
    return result


def longest_checkouts(user):
    """Up to five specimens in hand, with the actor and duration of the current interval."""
    if not has_role(user, *READ_ROLES):
        return []
    # Custody corrections change the handover details, not when the interval began or its actor.
    rows = list(
        specimen_queryset(CHECKED_OUT)
        .select_related(None)
        .select_related("open_checkout__actor")
        .only(
            "accession",
            "open_checkout__kind",
            "open_checkout__occurred_at",
            "open_checkout__actor__username",
            "open_checkout__actor__first_name",
            "open_checkout__actor__last_name",
        )
        .order_by("open_checkout__occurred_at", "pk")[:5]
    )
    now = timezone.now()
    for row in rows:
        row.out_for = format_duration(now - row.open_checkout.occurred_at)
    return rows


def in_storage(user):
    """{count, url}: specimens that occupy a storage position, counted with the specimen list's
    "In storage: Yes" filter that the url opens; None without a read role."""
    if not has_role(user, *READ_ROLES):
        return None
    return {
        "count": specimen_queryset(STORED).count(),
        "url": _url("specimens:specimen-list", STORED),
    }


def recently_stored(user, limit=10):
    """The newest placements and check-ins, with the path recorded at the time."""
    if not has_role(user, *READ_ROLES):
        return []
    return list(
        CustodyEvent.objects.filter(kind__in=(CustodyEvent.Kind.PLACE, CustodyEvent.Kind.CHECK_IN))
        .select_related("specimen", "actor", "move_event")
        .order_by("-occurred_at", "-recorded_at")[:limit]
    )
