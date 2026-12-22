from django.apps import apps
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, resolve_url
from django.urls import include, path
from django.views.decorators.cache import never_cache

from accounts import oidc, token_views
from accounts import views as account_views
from core import announcement_views, dashboards, lookups, preferences, views
from specimens import api


@never_cache
def admin_login(request, extra_context=None):
    """Send admin sign-in to the application's sign-in page.

    Django's own admin login accepts a password alone, so it would skip the sign-in rate limits
    and an enrolled second factor. It is never called: anonymous visitors go to the normal
    sign-in, and a signed-in account either may use the admin or is refused.
    """
    if not request.user.is_authenticated:
        target = request.GET.get("next") or resolve_url("admin:index")
        return redirect_to_login(target, resolve_url(settings.LOGIN_URL))
    if request.user.is_active and request.user.is_staff:
        return redirect("admin:index")
    raise PermissionDenied


admin.site.login = admin_login

urlpatterns = [
    path("accounts/tokens/", token_views.token_list, name="account_tokens"),
    path("accounts/tokens/new/", token_views.token_create, name="account_token_create"),
    path("accounts/tokens/<int:pk>/revoke/", token_views.token_revoke, name="account_token_revoke"),
    path("", views.dashboard, name="dashboard"),
    path(
        "dashboards/manager/",
        views.dashboard,
        {"page": dashboards.MANAGER},
        name="manager-dashboard",
    ),
    path("dashboards/bench/", views.dashboard, {"page": dashboards.BENCH}, name="bench-dashboard"),
    path(
        "dashboards/status/",
        views.dashboard,
        {"page": dashboards.STATUS},
        name="repository-status",
    ),
    path("dashboards/overview/", views.dashboard_overview, name="dashboard-overview"),
    path("dashboards/indicators/", views.repository_indicators, name="repository-indicators"),
    path("api/v1/specimens/", api.specimen_list, name="api-specimens"),
    path("api/v1/specimens/<str:accession>/", api.specimen_lookup, name="api-specimen"),
    path("api/v1/boxes/<str:code>/", api.box_lookup, name="api-box"),
    path("api/v1/openapi.json", api.openapi, name="api-openapi"),
    path("health/", views.health, name="health"),
    path("whats-new/", views.whats_new, name="whats-new"),
    path("repository/record-retention/", views.record_retention, name="record-retention"),
    path(
        "repository/announcements/", announcement_views.announcement_list, name="announcement-list"
    ),
    path(
        "repository/announcements/new/",
        announcement_views.announcement_edit,
        name="announcement-create",
    ),
    path(
        "repository/announcements/<int:pk>/",
        announcement_views.announcement_edit,
        name="announcement-edit",
    ),
    path(
        "repository/announcements/<int:pk>/withdraw/",
        announcement_views.announcement_withdraw,
        name="announcement-withdraw",
    ),
    path("ready/", views.ready, name="ready"),
    path("lookups/<slug:name>/", lookups.lookup, name="lookup"),
    path("preferences/", preferences.preference, name="preference"),
    *(
        path(f"{app}/", include(f"{app}.urls"))
        for app in ("storage", "specimens", "equipment", "distribution", "quality")
        if apps.is_installed(app)
    ),
    path("accounts/daily-summary/", account_views.daily_summary, name="account_daily_summary"),
    path("accounts/password/", account_views.password, name="account_password"),
    # Mount sign-in only. Self-service social signup and connection management stay closed.
    path("accounts/", include("allauth.account.urls")),
    path("accounts/2fa/", include("allauth.mfa.urls")),
    path("accounts/oidc/<slug:provider_id>/login/", oidc.start, name="openid_connect_login"),
    path(
        "accounts/oidc/<slug:provider_id>/login/callback/",
        oidc.callback,
        name="openid_connect_callback",
    ),
    path("admin/", admin.site.urls),
]
