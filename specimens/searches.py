"""Staff can run their own searches and shared searches under their own permissions."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from accounts.roles import has_role, require_staff
from core.audit import record_event, snapshot

from .list_forms import SavedSpecimenFilter
from .models import SavedSearch


def visible_to(actor):
    require_staff(actor)
    return SavedSearch.objects.filter(Q(owner=actor) | Q(shared=True))


def editable_by(actor):
    searches = visible_to(actor)
    return searches if has_role(actor, "admin") else searches.filter(owner=actor)


def _lock(actor, pk, expected_revision):
    try:
        search = editable_by(actor).select_for_update().get(pk=pk)
    except SavedSearch.DoesNotExist:
        raise PermissionDenied from None
    if search.revision != expected_revision:
        raise ValidationError("This search has changed. Reopen it before saving or removing it.")
    return search


@transaction.atomic
def remove(*, actor, pk, expected_revision):
    search = _lock(actor, pk, expected_revision)
    record_event(actor=actor, action="saved_search.removed", obj=search, before=snapshot(search))
    search.delete()


@transaction.atomic
def save(*, actor, name, shared, parameters, references=None, pk=None, expected_revision=None):
    """None for parameters keeps the existing filters and sort on a rename or sharing change."""
    if pk is None:
        require_staff(actor)
        search = SavedSearch(owner=actor)
        before = None
    else:
        search = _lock(actor, pk, expected_revision)
        before = snapshot(search)
        search.revision += 1

    if parameters is not None:
        filters = SavedSpecimenFilter(parameters, references=references)
        if not filters.is_valid():
            raise ValidationError("Correct the filters on Specimens and apply them before saving.")
        search.parameters = filters.parameters(filters.cleaned_data["sort"])
        search.references = filters.references()
    search.name = name.strip()
    search.shared = shared
    search.full_clean()
    search.save()
    record_event(
        actor=actor,
        action="saved_search.created" if before is None else "saved_search.changed",
        obj=search,
        before=before,
        after=snapshot(search),
    )
    return search
