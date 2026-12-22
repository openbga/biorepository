from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .roles import ROLES, staff_role_required
from .summaries import set_summary


@login_required
def password(request):
    """The signed-in person's password state; the change opens in the form dialog."""
    usable = request.user.has_usable_password()
    return render(
        request,
        "account/password_status.html",
        {"page_title": "Password", "usable_password": usable},
    )


@staff_role_required(*ROLES)
@require_POST
def daily_summary(request):
    value = request.POST.get("summary")
    if value not in {"on", "off"}:
        return HttpResponseBadRequest("Choose whether to receive a daily summary.")
    try:
        set_summary(actor=request.user, enabled=value == "on")
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(request, f"Daily summary turned {value}.")
    return redirect("account_email")
