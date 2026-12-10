"""Distribution work queues for the staff dashboard (core.views).

Each queue counts the rows its linked list shows: the count runs the list's own filter
(`request_lists.filtered` / `governance_lists.filtered`) with the same parameters as the link,
so the two cannot drift. Request decisions use the list's "Awaiting my decision" filter
(requests the user neither created nor submitted). The 60-day agreement horizon is a display
choice, not a rule. Empty tables give zero counts.
"""

from django.db.models import Count, F, Min, Q
from django.urls import reverse

from accounts.roles import can_decide_requests, has_role

from . import governance_lists, request_lists
from .models import Allocation
from .request_lists import awaiting_decision  # noqa: F401 (the decision rule, used by tests)
from .services import MANAGE_ROLES, OPERATE_ROLES, READ_ROLES


def _url(name, params):
    return reverse(name) + "?" + "&".join(f"{k}={v}" for k, v in params.items())


def _rows(lists, key, params, user):
    """The rows the list at `key` shows for `params` (no search, any sort)."""
    return lists.filtered(lists.SPECS[key], params, user)[1]


AREA = "Distribution"  # the dashboard row group (templates/core/dashboard.html)


def bench_work(user):
    """Queues for picking, dispatch and receipt that bench operators can act on."""
    if not has_role(user, *OPERATE_ROLES):
        return []
    pick_params = {"status": "approved", "to_pick": "1"}
    picking = _rows(request_lists, "request", pick_params, user)
    packed_params = {"state": "packed"}
    packed = _rows(request_lists, "shipment", packed_params, user)
    dispatched_params = {"state": "dispatched"}
    dispatched = _rows(request_lists, "shipment", dispatched_params, user)
    return [
        {
            "area": AREA,
            "key": "request_pick",
            "label": "Approved requests with allocations to pick",
            "count": picking.count(),
            "url": _url("distribution:request-list", pick_params),
            "oldest_at": Allocation.objects.filter(
                request__in=picking.values("pk"), state=Allocation.State.ALLOCATED
            ).aggregate(at=Min("allocated_at"))["at"],
            "note": "",
            "tone": "info",
        },
        {
            "area": AREA,
            "key": "shipment_packed",
            "label": "Shipments packed, awaiting dispatch",
            "url": _url("distribution:shipment-list", packed_params),
            "note": "",
            "tone": "progress",
            **packed.aggregate(count=Count("pk"), oldest_at=Min("packed_at")),
        },
        {
            "area": AREA,
            "key": "shipment_dispatched",
            "label": "Dispatched shipments without a recorded receipt",
            "url": _url("distribution:shipment-list", dispatched_params),
            "note": "Record the recipient's confirmation when it arrives.",
            "tone": "info",
            **dispatched.aggregate(count=Count("pk"), oldest_at=Min("dispatched_at")),
        },
    ]


def _request_decision(user):
    params = {"awaiting_me": "on"}
    awaiting = _rows(request_lists, "request", params, user)
    return {
        "area": AREA,
        "key": "request_decide",
        "label": "Requests awaiting my decision",
        "url": _url("distribution:request-list", params),
        "note": "Requests created and last submitted by other people.",
        "tone": "progress",
        **awaiting.aggregate(
            count=Count("pk", distinct=True),
            oldest_at=Min(
                "submissions__submitted_at", filter=Q(submissions__number=F("latest_submission"))
            ),
        ),
    }


def _returns_review(user):
    params = {"review": "awaiting"}
    returns = _rows(request_lists, "return", params, user)
    return {
        "area": AREA,
        "key": "returns_review",
        "label": "Returns awaiting review",
        "url": _url("distribution:return-list", params),
        "note": "Returned specimens stay on a use hold until a manager reviews them.",
        "tone": "hold",
        **returns.aggregate(count=Count("pk"), oldest_at=Min("occurred_at")),
    }


def _withdrawals(user):
    params = {"attention": "1"}
    attention = _rows(governance_lists, "withdrawal", params, user)
    return {
        "area": AREA,
        "key": "withdrawal_followup",
        "label": "Withdrawals needing follow-up",
        "url": _url("distribution:withdrawal-list", params),
        "note": "Specimens in custody without a withdrawal hold, or distributed material "
        "without recorded follow-up.",
        "tone": "danger",
        **attention.aggregate(count=Count("pk"), oldest_at=Min("recorded_at")),
    }


def _agreements(user):
    params = {"horizon": "1"}
    return {
        "area": AREA,
        "key": "agreement_horizon",
        "label": "Agreements expiring or with reporting due within "
        f"{governance_lists.HORIZON_DAYS} days",
        "count": _rows(governance_lists, "agreement", params, user).count(),
        "url": _url("distribution:agreement-list", params),
        "oldest_at": None,
        "note": "Executed agreements with an upcoming expiry or a past or upcoming reporting date.",
        "tone": "warning",
    }


def manager_decisions(user):
    if not has_role(user, *MANAGE_ROLES) or not can_decide_requests(user):
        return []
    return [_request_decision(user)]


def manager_followups(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    params = {"unallocated": "1"}
    return [
        {
            "area": AREA,
            "key": "request_unallocated",
            "label": "Approved requests with nothing allocated",
            "count": _rows(request_lists, "request", params, user).count(),
            "url": _url("distribution:request-list", params),
            "tone": "info",
        },
        _returns_review(user),
        _withdrawals(user),
    ]


def manager_risks(user):
    if not has_role(user, *MANAGE_ROLES):
        return []
    params = {"expiring": "1"}
    return [
        _agreements(user),
        {
            "area": AREA,
            "key": "consent_expiring",
            "label": f"Consents expired or expiring within {governance_lists.HORIZON_DAYS} days",
            "count": _rows(governance_lists, "consent", params, user).count(),
            "url": _url("distribution:consent-list", params),
            "tone": "warning",
        },
    ]


def queues(user):
    """Queues for the combined staff overview."""
    if not has_role(user, *READ_ROLES):
        return []
    result = []
    if can_decide_requests(user) and has_role(user, *OPERATE_ROLES):
        result.append(_request_decision(user))
    result.extend(bench_work(user))
    if has_role(user, *MANAGE_ROLES):
        result.extend((_returns_review(user), _withdrawals(user), _agreements(user)))
    return result
