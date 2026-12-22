from django.contrib.auth.models import AnonymousUser

from accounts import summaries
from accounts.roles import ROLES, effective_roles

from .form_surfaces import form_route_patterns, is_dialog_request, surface_for_request
from .models import Repository
from .page_docs import documentation_for_request


def form_presentation(request):
    surface = surface_for_request(request)
    form_dialog = bool(surface and is_dialog_request(request))
    return {
        "form_surface": surface,
        "form_route_patterns": form_route_patterns(),
        # A fetched dialog: components that never show in a dialog (history_panel) read it.
        "form_dialog": form_dialog,
        "form_surface_layout": (
            "layouts/form_fragment.html" if form_dialog else "layouts/document.html"
        ),
    }


def workspace(request):
    user = getattr(request, "user", AnonymousUser())
    roles = effective_roles(user)
    offer_summary = (
        bool(roles.intersection(ROLES)) and not user.credentials_locked and summaries.available()
    )
    return {
        "repository": Repository.objects.first(),
        "user_roles": roles,
        "offer_summary": offer_summary,
        "summary_address": (
            offer_summary
            and getattr(request.resolver_match, "view_name", None) == "account_email"
            and summaries.verified_primary(user)
        ),
        "page_documentation": documentation_for_request(request),
    }
