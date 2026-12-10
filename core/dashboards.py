"""Staff dashboards and the queue sections available on each one."""

import logging
from contextlib import nullcontext
from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.module_loading import import_string

from accounts.roles import ROLES

from .announcements import announcements_for

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueueSection:
    key: str
    title: str
    app: str
    loader: str


@dataclass(frozen=True)
class Dashboard:
    key: str
    title: str
    route: str
    roles: tuple[str, ...]
    sections: tuple[QueueSection, ...] = ()


OVERVIEW = Dashboard("overview", "Dashboard", "dashboard-overview", ROLES)
BENCH = Dashboard(
    "bench",
    "Bench dashboard",
    "bench-dashboard",
    ("technician", "manager"),
    (
        QueueSection("specimens", "Specimen work", "specimens", "bench_work"),
        QueueSection("distribution", "Distribution work", "distribution", "bench_work"),
        QueueSection("readings", "Temperature readings", "equipment", "bench_work"),
        QueueSection("training", "My training", "quality", "bench_training"),
        QueueSection("risks", "Equipment to check", "equipment", "bench_risks"),
    ),
)
DASHBOARDS = (OVERVIEW, BENCH)


def default_dashboard(roles):
    if "technician" in roles and "manager" not in roles:
        return BENCH
    return OVERVIEW


def other_dashboards(current, roles):
    return [
        {"title": page.title, "url": reverse(page.route)}
        for page in DASHBOARDS
        if page != current and roles.intersection(page.roles)
    ]


# The specimen journey on the dashboard: (key, label, icon, unit, queue keys). Each stage lists the
# dashboard's own queue objects, so its numbers are the queues' and open the same rows.
JOURNEY = (
    ("receive", "Receive", "box-arrow-in-down", "not stored", ("unstored",)),
    ("store", "Store", "snow", "in storage", ("held",)),
    ("out", "Check out / in", "stopwatch", "out of storage", ("checked_out", "returns_review")),
    (
        "distribute",
        "Distribute",
        "send",
        "in progress",
        ("request_decide", "request_pick", "shipment_packed"),
    ),
    ("dispose", "Dispose", "trash3", "in progress", ("disposal_awaiting", "disposal_approved")),
)


def journey(queues, stored, *, bench=False):
    """[{key, label, icon, count, unit, url, queues}] built from the dashboard queues.

    Receive and Check out / in count their first queue (registered, not stored; checked out) and
    link to it. Store counts the specimens in storage (`stored`, from the specimen list's In
    storage filter it links to). Distribute and Dispose count the sum of their queues and link to
    the first one. The bench shows separate counts for work from different lists.
    A missing stage has no link.
    """
    by_key = {queue["key"]: queue for queue in queues if queue.get("key")}
    stages = []
    for key, label, icon, unit, queue_keys in JOURNEY:
        if bench and key == "distribute":
            queue_keys = ("request_pick", "shipment_packed", "shipment_dispatched")
        shown = [by_key[k] for k in queue_keys if k in by_key]
        if key == "store":
            count, url = (stored["count"], stored["url"]) if stored else (0, None)
        elif key in ("receive", "out"):
            first = by_key.get(queue_keys[0])
            count, url = (first["count"], first["url"]) if first else (0, None)
        else:
            count = sum(queue["count"] for queue in shown)
            url = shown[0]["url"] if shown else None
        if bench and key != "store" and len(shown) != 1:
            # Separate lists have no combined drill-down. An unavailable stage has no count.
            count, url = None, None
        stages.append(
            {
                "key": key,
                "label": label,
                "icon": icon,
                "count": count,
                "unit": unit,
                "url": url,
                "queues": shown,
            }
        )
    return stages


def _read(key, load, *args, **kwargs):
    """A failed section stays unavailable; a database error must not poison sibling reads."""
    try:
        with transaction.atomic() if connection.in_atomic_block else nullcontext():
            return load(*args, **kwargs)
    except PermissionDenied:
        raise
    except Exception as exc:
        logger.error("Dashboard section %s failed (%s)", key, type(exc).__name__)
        return None


def _section_data(section, user):
    rows = import_string(f"{section.app}.dashboard.{section.loader}")(user)
    data = {"rows": rows, "empty": not any(row["count"] for row in rows)}
    if section.key == "specimens":
        from specimens.dashboard import longest_checkouts

        data["longest_checkouts"] = longest_checkouts(user)
    return data


def bench_context(user):
    context = {"calculated_at": timezone.now(), "sections": [], "queues": [], "toc": []}
    context["staff_announcements"] = _read("announcements", lambda: list(announcements_for(user)))
    for section in BENCH.sections:
        if not apps.is_installed(section.app):
            continue
        data = _read(section.key, _section_data, section, user)
        if data is None:
            data = {"rows": [], "error": True}
        elif not data["rows"]:
            continue  # The domain exposes no queues to this role.
        context["sections"].append({"key": section.key, "title": section.title, **data})
        context["queues"].extend(data["rows"])
        context["toc"].append((section.key, section.title))

    if apps.is_installed("storage"):
        from storage.pathbar import census

        context["storage_census"] = _read("storage census", census, actor=user)
        context["census_error"] = context["storage_census"] is None

    if apps.is_installed("specimens"):
        from specimens.dashboard import in_storage, recently_stored

        stored = _read("in storage", in_storage, user)
        context["journey_error"] = stored is None or any(
            s.get("error") for s in context["sections"] if s["key"] in {"specimens", "distribution"}
        )
        if not context["journey_error"]:
            context["journey"] = journey(context["queues"], stored, bench=True)
        context["recently_stored"] = _read("recently stored", recently_stored, user, limit=5)
        context["show_recent"] = True
        context["recent_error"] = context["recently_stored"] is None
        context["toc"].extend(
            [("specimen-journey", "Specimen journey"), ("recent-heading", "Recently stored")]
        )
    return context
