from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_safe

from core.grids import GridRequest

from . import tokens
from .roles import ROLES, has_role, staff_role_required
from .token_forms import RevokeForm, TokenForm

COLUMNS = {
    "name": "name",
    "owner": "owner__username",
    "created": "created_at",
    "expires": "expires_at",
    "used": "last_used_at",
}


@staff_role_required(*ROLES)
@require_safe
def token_list(request):
    queryset = tokens.visible_tokens(request.user)
    invalid = False
    try:
        grid = GridRequest.parse(request.GET, COLUMNS, "-created")
    except ValueError as error:
        messages.error(request, str(error))
        invalid = True
        grid = GridRequest.parse({}, COLUMNS, "-created")
        queryset = queryset.none()
    if grid.query:
        queryset = queryset.filter(
            Q(name__icontains=grid.query) | Q(owner__username__icontains=grid.query)
        )
    return render(
        request,
        "account/tokens.html",
        {
            "page_title": "Access tokens",
            "admin": has_role(request.user, "admin"),
            "page_obj": grid.page(queryset, COLUMNS),
            "invalid": invalid,
            "q": request.GET.get("q", "").strip(),
            "sort": grid.sort,
            "now": timezone.now(),
        },
    )


@staff_role_required(*ROLES)
@sensitive_post_parameters("password", "code")
@sensitive_variables()
@never_cache
def token_create(request):
    form = TokenForm(request.POST if request.method == "POST" else None, user=request.user)
    value = None
    if form.is_valid():
        try:
            value = tokens.issue(actor=request.user, **form.cleaned_data)
        except ValidationError as error:
            form.add_error(None, error)
    return render(
        request,
        "account/token_form.html",
        {
            "page_title": "Access token created" if value else "New access token",
            "form": form,
            "value": value,
        },
    )


@staff_role_required(*ROLES)
def token_revoke(request, pk):
    token = get_object_or_404(tokens.visible_tokens(request.user), pk=pk)
    form = RevokeForm(request.POST if request.method == "POST" else None)
    form.fields["reason"].required = token.owner_id != request.user.pk
    if form.is_valid():
        try:
            tokens.revoke(actor=request.user, pk=pk, reason=form.cleaned_data["reason"])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Access token revoked.")
            return redirect("account_tokens")
    return render(
        request,
        "account/token_form.html",
        {
            "page_title": "Revoke access token",
            "form": form,
            "token": token,
            "not_required": not form.fields["reason"].required,
        },
    )
