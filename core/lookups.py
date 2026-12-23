"""Remote option lookups for large or growing choice lists (the remote select).

The same pattern as Django admin's autocomplete: a `RemoteSelect` renders only the selected
option(s); static/js/controls.js loads the rest page by page from `lookup` as the user types.
Each registered `Lookup` builds its queryset from the request, so every read is authorized on
the server (AGENTS.md rule 4). The form's ModelChoiceField stays the validator: a lookup only
offers options, and a value the field's own queryset rejects is still rejected on submit.

Opt in per field: `forms.ModelChoiceField(queryset=…, widget=RemoteSelect("active-participants"))`.
Short configuration lists stay inline.
"""

from dataclasses import dataclass, field
from functools import reduce
from operator import or_

from django import forms
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.roles import ROLES, require_staff

MAX_QUERY = 100  # characters of search text considered by default
# A unit and box code, a four-level rack path and a record name fit in one search.
STORAGE_QUERY_LENGTH = 512


@dataclass(frozen=True)
class Lookup:
    """One remote option list.

    queryset: callable(request) -> QuerySet of the records this user may choose from; it raises
        PermissionDenied for a user who may not read them.
    search_fields: ORM paths matched with icontains; every typed word must match one of them.
    label: callable(obj) -> option text (the model's str by default).
    """

    name: str
    queryset: object
    search_fields: tuple
    ordering: tuple
    label: object = str
    page_size: int = 20
    value: object = field(default=lambda obj: str(obj.pk))
    max_query_length: int = MAX_QUERY


LOOKUPS = {}


def register(lookup):
    if lookup.name in LOOKUPS:
        raise ValueError(f"Lookup {lookup.name!r} is already registered.")
    LOOKUPS[lookup.name] = lookup
    return lookup


def model(label):
    return apps.get_model(label)


def staff(build):
    """Lookup for users with an application role: inactive and role-less users are refused."""

    def queryset(request):
        require_staff(request.user)
        return build(request)

    return queryset


def staff_label(user):
    full_name = user.get_full_name()
    return f"{full_name} ({user.username})" if full_name else user.username


register(
    Lookup(
        "staff",
        staff(
            lambda request: (
                get_user_model().objects.filter(is_active=True, groups__name__in=ROLES).distinct()
            )
        ),
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)
register(
    Lookup(
        "active-participants",
        staff(lambda request: model("specimens.Participant").objects.filter(is_active=True)),
        ("code",),
        ("code",),
    )
)


def study_visits():
    return model("distribution.StudyVisit").objects.select_related("study")


if apps.is_installed("distribution"):
    register(
        Lookup(
            "study-visits",
            staff(lambda request: study_visits()),
            ("study__code", "name", "code"),
            ("study__code", "position", "code"),
        )
    )


def box_location_label(node):
    return node.code if node.is_active else f"{node.code} (retired)"


register(
    Lookup(
        "box-locations",
        staff(lambda request: model("storage.LayoutNode").objects.all()),
        ("code", "name", "unit__code"),
        ("unit__code", "path"),
        label=box_location_label,
    )
)

register(
    Lookup(
        "active-storage-nodes",
        staff(lambda request: model("storage.LayoutNode").objects.filter(is_active=True)),
        ("path", "name", "unit__code"),
        ("unit__code", "path"),
        max_query_length=STORAGE_QUERY_LENGTH,
    )
)
register(
    Lookup(
        "active-storage-boxes",
        staff(lambda request: model("storage.Box").objects.filter(is_active=True)),
        ("code", "name", "node__path", "node__unit__code"),
        ("code",),
        max_query_length=STORAGE_QUERY_LENGTH,
    )
)


def audit_boxes(request):
    from quality.services import available_boxes  # app services load after this module

    return available_boxes(actor=request.user).select_related("node__unit")


register(
    Lookup(
        "audit-boxes",
        staff(audit_boxes),
        ("code", "node__code", "node__unit__code"),
        ("code",),
    )
)


def search(queryset, fields, text):
    for term in text.split():
        queryset = queryset.filter(reduce(or_, (Q(**{f"{f}__icontains": term}) for f in fields)))
    return queryset


@login_required
@require_GET
def lookup(request, name):
    """JSON page of options: {"results": [{"value", "text"}], "more": bool}."""
    entry = LOOKUPS.get(name)
    if entry is None:
        raise Http404("No such lookup.")
    queryset = entry.queryset(request)
    queryset = search(
        queryset, entry.search_fields, request.GET.get("q", "")[: entry.max_query_length]
    )
    paginator = Paginator(queryset.order_by(*entry.ordering), entry.page_size)
    try:
        page = paginator.page(request.GET.get("page") or 1)
    except EmptyPage:
        return JsonResponse({"results": [], "more": False})
    except PageNotAnInteger:  # not a number: the first page, as a list does
        page = paginator.page(1)
    results = [{"value": entry.value(obj), "text": entry.label(obj)} for obj in page]
    return JsonResponse({"results": results, "more": page.has_next()})


class RemoteSelect(forms.Select):
    """A select whose options load from a registered lookup as the user types.

    Renders the empty choice and the selected option(s) only, taken from the form field's own
    queryset, so an edit form shows its current value even when the lookup would no longer
    offer it (a deactivated participant code, a retired box).
    """

    def __init__(self, lookup, attrs=None):
        if lookup not in LOOKUPS:
            raise ValueError(f"Unknown lookup {lookup!r}.")
        super().__init__(attrs)
        self.lookup = lookup

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] = reverse("lookup", args=[self.lookup])
        return attrs

    def optgroups(self, name, value, attrs=None):
        field = self.choices.field
        selected = {str(v) for v in value if str(v) not in field.empty_values}
        options = []
        if not self.allow_multiple_selected and field.empty_label is not None:
            options.append(self.create_option(name, "", field.empty_label, not selected, 0))
        # Invalid submitted keys already have field errors. Keep the valid selections renderable.
        opts = field.queryset.model._meta
        key = (
            opts.pk if field.to_field_name in (None, "pk") else opts.get_field(field.to_field_name)
        )
        valid_keys = []
        for raw in selected:
            try:
                valid_keys.append(key.to_python(raw))
            except ValidationError:
                continue
        chosen = field.queryset.filter(**{f"{key.name}__in": valid_keys})
        for obj in chosen:
            option_value = field.prepare_value(obj)
            options.append(
                self.create_option(
                    name, option_value, field.label_from_instance(obj), True, len(options)
                )
            )
        return [(None, options, 0)]


class RemoteSelectMultiple(RemoteSelect, forms.SelectMultiple):
    """Multiple choice from a lookup (ModelMultipleChoiceField)."""

    allow_multiple_selected = True
