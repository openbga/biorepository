from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse

from accounts.roles import effective_roles, has_role, require_staff, staff_role_required

from . import changelog, dashboards, indicators
from .audit import events_for
from .models import AuditEvent, Repository
from .page_docs import document_for_route, documentation_for_route
from .templatetags.navigation import ITEMS, ROUTE_ITEMS, offered


@login_required
def dashboard(request, page=None):
    """Render the requested staff dashboard or the home for the current roles."""
    roles = effective_roles(request.user)
    page = page or dashboards.default_dashboard(roles)
    if not roles.intersection(page.roles):
        raise PermissionDenied
    return render(
        request,
        "core/role_dashboard.html",
        {
            **dashboards.dashboard_context(page, request.user),
            "page_title": page.title,
            "dashboard_links": dashboards.other_dashboards(page, roles),
            "report_links": dashboards.report_links(page, roles),
            "page_documentation": documentation_for_route(page.route),
        },
    )


@staff_role_required(*indicators.ROLES)
def repository_indicators(request):
    """Monthly figures for managers and administrators (core.indicators)."""
    return render(
        request,
        "core/repository_indicators.html",
        {
            **indicators.indicators_context(request.user),
            "page_title": "Repository indicators",
            "dashboard_links": [
                {"title": dashboards.MANAGER.title, "url": reverse(dashboards.MANAGER.route)}
            ],
            "page_documentation": documentation_for_route("repository-indicators"),
        },
    )


@login_required
def dashboard_overview(request):
    """Take existing bookmarks to the signed-in person's current dashboard."""
    require_staff(request.user)
    return redirect("dashboard")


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
    """The destination an entry points to, if the user may open it (navigation.offered): its
    menu item is visible to them and its own view admits their roles. A page beneath an item
    (not the item's own list) is named by its page title."""
    if not entry.link or not offered(entry.link, user, roles):
        return None
    item = ITEMS[ROUTE_ITEMS[entry.link]]
    label = item.label
    if entry.link != item.url_name:
        page = document_for_route(entry.link)
        label = page["title"] if page else label
    try:
        return {"url": reverse(entry.link), "label": label}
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
