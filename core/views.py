from django.apps import apps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import NoReverseMatch, reverse

from accounts.roles import effective_roles, has_role, require_staff

from . import changelog, dashboards
from .audit import events_for
from .models import AuditEvent, Repository
from .page_docs import documentation_for_route
from .templatetags.navigation import ITEMS, ROUTE_ITEMS, visible


@login_required
def dashboard(request, page=None):
    """Render the requested staff dashboard or the home for the current roles."""
    roles = effective_roles(request.user)
    page = page or dashboards.default_dashboard(roles)
    if not roles.intersection(page.roles):
        raise PermissionDenied
    links = dashboards.other_dashboards(page, roles)
    if page != dashboards.OVERVIEW:
        if page == dashboards.BENCH:
            template, context = "core/bench_dashboard.html", dashboards.bench_context(request.user)
        else:
            template, context = (
                "core/manager_dashboard.html",
                dashboards.manager_context(request.user),
            )
        return render(
            request,
            template,
            {
                **context,
                "page_title": page.title,
                "dashboard_links": links,
                "page_documentation": documentation_for_route(page.route),
            },
        )

    all_queues = []
    stored = None
    recent = []
    census = None
    if apps.is_installed("specimens"):
        from specimens.dashboard import in_storage, queues, recently_stored

        all_queues.extend(queues(request.user))
        stored = in_storage(request.user)
        recent = recently_stored(request.user)
    if apps.is_installed("equipment"):
        from equipment.dashboard import queues as equipment_queues

        all_queues.extend(equipment_queues(request.user))
    if apps.is_installed("distribution"):
        from distribution.dashboard import queues as distribution_queues

        all_queues.extend(distribution_queues(request.user))
    if apps.is_installed("storage"):
        from storage import pathbar

        census = pathbar.census(actor=request.user)
    return render(
        request,
        "core/dashboard.html",
        {
            "page_title": page.title,
            "dashboard_links": links,
            "queues": all_queues,
            "journey": dashboards.journey(all_queues, stored) if stored is not None else [],
            "recently_stored": recent,
            "show_recent": apps.is_installed("specimens"),
            "storage_census": census,
        },
    )


def health(request):
    return JsonResponse({"status": "ok"})


def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


@login_required
def record_retention(request):
    require_staff(request.user)
    repository = Repository.objects.first()
    events = (
        events_for(repository).filter(action="repository.record_retention_changed")
        if repository
        else AuditEvent.objects.none()
    )
    return render(
        request,
        "core/record_retention.html",
        {
            "page_title": "Record retention",
            "repository": repository,
            "statement": repository.record_retention_statement if repository else "",
            "can_manage_policy": request.user.is_staff
            and request.user.is_superuser
            and has_role(request.user, "admin"),
            "policy_events": Paginator(events, 20).get_page(request.GET.get("page")),
        },
    )


def csrf_failure(request, reason=""):
    """Use the normal error shell without echoing CSRF diagnostics or request values."""
    return render(request, "403.html", {"csrf_failure": True}, status=403)


def _entry_link(entry, user, roles):
    """The menu destination an entry points to, if the user's menus offer it (visible())."""
    key = ROUTE_ITEMS.get(entry.link)
    if not entry.link or key is None or not visible(key, user, roles):
        return None
    try:
        return {"url": reverse(entry.link), "label": ITEMS[key].label}
    except NoReverseMatch:
        return None


@login_required
def whats_new(request):
    """Every change in changelog.d/, grouped like CHANGELOG.md (core.changelog), for any signed-in
    account, with or without a role. static/js/whats-new.js remembers in this browser which entries
    the account has seen, marks the ones that were new and clears the top bar's indicator; a
    browser without a mark for the account has nothing new."""
    entries = changelog.entries()
    roles = effective_roles(request.user)
    groups = [
        {
            "key": group.start.strftime("%Y-%m"),
            "label": group.label,
            "start": group.start,
            "end": group.end,
            "count": group.count,
            "sections": [
                {
                    "impact": impact,
                    "label": label,
                    "entries": [
                        {"entry": entry, "link": _entry_link(entry, request.user, roles)}
                        for entry in items
                    ],
                }
                for impact, label, items in group.sections
            ],
        }
        for group in changelog.group_entries(entries)
    ]
    return render(
        request,
        "core/whats_new.html",
        {
            "page_title": "What's new",
            "groups": groups,
            "total": len(entries),
        },
    )
