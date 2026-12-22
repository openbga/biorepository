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

from .announcements import announcements_for
from .templatetags.navigation import destination_roles

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueueSection:
    key: str
    title: str
    apps: tuple[str, ...]
    loader: str
    count_only: bool = False


@dataclass(frozen=True)
class Dashboard:
    key: str
    title: str
    route: str
    roles: tuple[str, ...]
    sections: tuple[QueueSection, ...] = ()


BENCH = Dashboard(
    "bench",
    "Bench dashboard",
    "bench-dashboard",
    ("technician", "manager"),
    (
        QueueSection(
            "decisions",
            "Decisions waiting for me",
            ("specimens", "distribution"),
            "bench_decisions",
        ),
        QueueSection("specimens", "Specimen work", ("specimens",), "bench_work"),
        QueueSection("distribution", "Distribution work", ("distribution",), "bench_work"),
        QueueSection("readings", "Temperature readings", ("equipment",), "bench_work"),
        QueueSection("training", "My training", ("quality",), "bench_training"),
        QueueSection("risks", "Equipment to check", ("equipment",), "bench_risks"),
    ),
)
MANAGER = Dashboard(
    "manager",
    "Manager dashboard",
    "manager-dashboard",
    ("manager",),
    (
        QueueSection(
            "decisions",
            "Decisions waiting for me",
            ("specimens", "distribution", "equipment", "quality"),
            "manager_decisions",
        ),
        QueueSection(
            "followups",
            "Follow-ups",
            ("distribution", "specimens"),
            "manager_followups",
            count_only=True,
        ),
        QueueSection(
            "risks",
            "Risk next",
            ("distribution", "quality", "equipment"),
            "repository_risks",
            count_only=True,
        ),
    ),
)
STATUS = Dashboard(
    "status",
    "Repository status",
    "repository-status",
    ("viewer",),
    (
        QueueSection(
            "waiting",
            "Work waiting",
            ("specimens", "distribution", "equipment", "quality"),
            "status_waiting",
        ),
        QueueSection(
            "risks",
            "Risk next",
            ("distribution", "quality", "equipment"),
            "status_risks",
            count_only=True,
        ),
    ),
)
DASHBOARDS = (BENCH, MANAGER, STATUS)


def default_dashboard(roles):
    if "manager" in roles:
        return MANAGER
    if "technician" in roles:
        return BENCH
    return STATUS


def other_dashboards(current, roles):
    return [
        {"title": page.title, "url": reverse(page.route)}
        for page in DASHBOARDS
        if page != current and roles.intersection(page.roles)
    ]


REPORTS = {MANAGER.key: (("Repository indicators", "repository-indicators"),)}


def report_links(current, roles):
    """Report pages linked under a dashboard's title (Repository indicators on the manager's),
    each only for the roles its own view admits (navigation.destination_roles)."""
    links = []
    for title, route in REPORTS.get(current.key, ()):
        admitted = destination_roles(route)
        if admitted is None or roles.intersection(admitted):
            links.append({"title": title, "url": reverse(route)})
    return links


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
        (
            "request_decide",
            "request_unallocated",
            "request_pick",
            "shipment_packed",
            "shipment_dispatched",
        ),
    ),
    ("dispose", "Dispose", "trash3", "in progress", ("disposal_awaiting", "disposal_approved")),
)


def journey(queues, stored):
    """A stage count links to its register. Stages spanning several registers link each queue."""
    by_key = {queue["key"]: queue for queue in queues}
    stages = []
    for key, label, icon, unit, queue_keys in JOURNEY:
        shown = [by_key[k] for k in queue_keys if k in by_key]
        if key == "store":
            primary = stored
        else:
            primary = shown[0] if len(shown) == 1 else None
        stages.append(
            {
                "key": key,
                "label": label,
                "icon": icon,
                "count": primary["count"] if primary else None,
                "unit": unit,
                "url": primary["url"] if primary else None,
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


def _section_rows(section, user):
    rows = []
    for app in section.apps:
        if apps.is_installed(app):
            rows.extend(import_string(f"{app}.dashboard.{section.loader}")(user))
    return rows


def _section_data(section, user):
    rows = _section_rows(section, user)
    data = {"rows": rows, "empty": not any(row["count"] for row in rows)}
    if section.key == "specimens" and rows:
        from specimens.dashboard import longest_checkouts

        data["longest_checkouts"] = longest_checkouts(user)
    return data


def _queue_context(page, user):
    context = {"calculated_at": timezone.now(), "sections": [], "queues": [], "toc": []}
    context["staff_announcements"] = _read("announcements", lambda: list(announcements_for(user)))
    for section in page.sections:
        data = _read(section.key, _section_data, section, user)
        if data is None:
            data = {"rows": [], "error": True}
        elif not data["rows"]:
            continue  # The domain exposes no queues to this role.
        context["sections"].append(
            {"key": section.key, "title": section.title, "count_only": section.count_only, **data}
        )
        context["queues"].extend(data["rows"])
        context["toc"].append((section.key, section.title))

    return context


def _add_bench_details(context, user):
    if apps.is_installed("storage"):
        from storage.pathbar import census

        context["storage_census"] = _read("storage census", census, actor=user)
        context["census_error"] = context["storage_census"] is None

    if apps.is_installed("specimens"):
        from specimens.dashboard import in_storage, recently_stored

        stored = _read("in storage", in_storage, user)
        context["journey_error"] = stored is None or any(
            s.get("error")
            for s in context["sections"]
            if s["key"] in {"specimens", "distribution", "decisions"}
        )
        if not context["journey_error"]:
            context["journey"] = journey(context["queues"], stored)
        context["recently_stored"] = _read("recently stored", recently_stored, user, limit=5)
        context["show_recent"] = True
        context["recent_error"] = context["recently_stored"] is None
        context["toc"].extend(
            [("specimen-journey", "Specimen journey"), ("recent-heading", "Recently stored")]
        )


def _manager_work(user):
    from specimens.dashboard import journey_work

    work = journey_work(user)
    if apps.is_installed("distribution"):
        from distribution.dashboard import bench_work

        work.extend(bench_work(user))
    return work


def _manager_journey(user, section_rows):
    from specimens.dashboard import in_storage

    work = _manager_work(user)
    return work, journey(section_rows + work, in_storage(user))


def home_queues(user):
    """The home page's queues only. Fail the whole summary if any calculation fails."""
    from accounts.roles import effective_roles

    roles = effective_roles(user)
    page = default_dashboard(roles)
    if not roles.intersection(page.roles):
        raise PermissionDenied
    rows = [row for section in page.sections for row in _section_rows(section, user)]
    if page == MANAGER and apps.is_installed("specimens"):
        rows.extend(_manager_work(user))
    return rows


def dashboard_context(page, user):
    context = _queue_context(page, user)
    if page == BENCH:
        _add_bench_details(context, user)
        return context

    if apps.is_installed("storage"):
        from storage.dashboard import storage_capacity

        storage = _read("storage capacity", storage_capacity, user)
        context["show_capacity"] = True
        context["capacity_error"] = storage is None
        if storage is not None:
            context.update(storage)
        context["toc"].append(("capacity", "Storage capacity"))
    if page == MANAGER and apps.is_installed("specimens"):
        # Decisions and follow-ups also feed the journey. A partial total would misstate the work.
        upstream_failed = any(
            section.get("error")
            for section in context["sections"]
            if section["key"] in {"decisions", "followups"}
        )
        result = (
            None
            if upstream_failed
            else _read("specimen journey", _manager_journey, user, context["queues"])
        )
        context["journey_error"] = result is None
        if result is not None:
            work, context["journey"] = result
            context["queues"].extend(work)
        context["toc"].append(("specimen-journey", "Specimen journey"))
    return context
