"""Saved specimen searches reuse the register, its current access and its CSV selection."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from specimens import searches
from specimens.models import SavedSearch, SpecimenType

from .conftest import register
from .test_specimen_fields import change, define
from .test_views_records import csv_from_list_action

pytestmark = pytest.mark.django_db
LIST = reverse("specimens:specimen-list")


def test_shared_search_runs_live_and_exports_in_saved_order(client, people, world):
    manager = people["manager"]
    first = register(manager, world, position=world.position("A1"))
    register(manager, world, position=world.position("A2"), specimen_type_id=world.serum.pk)
    register(manager, world)
    filters = {
        "status": "available",
        "storage_unit": str(world.unit.pk),
        "type": str(world.plasma.pk),
        "participant": world.participant.code,
        "sort": "-accession",
    }
    client.force_login(manager)
    page = client.get(LIST, {**filters, "page": 2, "per_page": 100, "unused": "ignore"})
    url = page.context["save_search_url"]
    refs = client.get(url).context["form"]["references"].value()
    data = {"name": "Plasma stock", "shared": "on", "references": refs}
    assert client.post(url, data).status_code == 302
    search = SavedSearch.objects.get()
    assert search.parameters == filters and search.owner == manager and search.shared

    client.force_login(people["technician"])
    menu = client.get(LIST, {"sort": "type", "per_page": 50})
    assert f"?saved={search.pk}" in menu.text and "Plasma stock" in menu.text
    assert reverse("specimens:search-edit", args=[search.pk]) not in menu.text
    page = client.get(LIST, {"saved": search.pk})
    assert page.context["page_obj"].paginator.count == 1
    assert page.context["page_obj"].paginator.per_page == 50
    second = register(manager, world, position=world.position("A3"))
    page = client.get(LIST, {"saved": search.pk, "status": "disposed", "sort": "type"})
    assert list(page.context["page_obj"]) == [second, first]
    rows = csv_from_list_action(client, page, reverse("specimens:export"))
    assert [row[0] for row in rows[1:]] == [second.accession, first.accession]


def test_private_visibility_sharing_stale_edits_and_audit(client, people):
    owner = people["viewer"]
    client.force_login(owner)
    params = {"q": "VP-000", "sort": "accession"}
    create = reverse("specimens:search-create", query=params)
    assert client.post(create, {"name": "My stock"}).status_code == 302
    search = SavedSearch.objects.get()
    edit = reverse("specimens:search-edit", args=[search.pk], query={"sort": "-quantity"})
    remove = edit + "&remove=1"
    data = {"name": "Stock", "shared": "on", "expected_revision": 1}
    for role in ("manager", "admin"):
        client.force_login(people[role])
        assert "My stock" not in client.get(LIST).text
        assert client.get(LIST, {"saved": search.pk}).status_code == 404
        assert client.get(edit).status_code == client.post(edit, data).status_code == 404
    client.force_login(owner)
    assert "My stock" in client.get(edit).text
    assert client.post(edit, data).status_code == 302
    search.refresh_from_db()
    assert search.shared and search.parameters == params
    for url in (edit, remove):
        assert "This search has changed" in client.post(url, data).text
    replacement = {**data, "replace": "on", "expected_revision": 2}
    client.force_login(people["manager"])
    for url in (edit, remove):
        assert client.post(url, replacement).status_code == 404
    client.force_login(people["admin"])
    assert client.post(edit, replacement).status_code == 302
    search.refresh_from_db()
    assert search.owner == owner and search.parameters == {"sort": "-quantity"}
    assert "Remove search" in client.get(remove).text
    assert client.post(remove, {"expected_revision": 3}).status_code == 302
    assert not SavedSearch.objects.exists()
    assert client.get(LIST, {"saved": search.pk}).status_code == 404
    created, shared, replaced, removed = AuditEvent.objects.filter(
        object_type="specimens.savedsearch", object_id=str(search.pk)
    )
    assert created.actor == shared.actor == owner
    assert created.after == shared.before and not created.after["shared"]
    assert shared.after["shared"] and shared.after["name"] == "Stock"
    assert replaced.before == shared.after and replaced.after["parameters"] == search.parameters
    assert removed.before == replaced.after and removed.after == {}
    assert replaced.actor == removed.actor == people["admin"]


def test_filters_checked_again_without_widening_or_affecting_manual_search(client, people, world):
    manager = people["manager"]
    register(manager, world)
    client.force_login(manager)
    params = {"type": str(world.plasma.pk), "sort": "accession"}
    search = searches.save(actor=manager, name="Stock", shared=True, parameters=params)
    SpecimenType.objects.filter(pk=world.plasma.pk).update(is_active=False)
    assert client.get(LIST, params).context["page_obj"].paginator.count == 1
    refused = client.post(reverse("specimens:search-create", query=params), {"name": "Stale"})
    assert refused.context["form"].errors and "Stale" in refused.text
    for invalid in (params, {"obsolete": "yes", "sort": "type"}, {"sort": "obsolete"}):
        SavedSearch.objects.filter(pk=search.pk).update(parameters=invalid)
        page = client.get(LIST, {"saved": search.pk})
        assert page.context["filter_form"].errors
        assert not page.context["page_obj"] and not page.context["export_url"]
        assert "These filters cannot be applied" in page.text
        with pytest.raises(ValidationError):
            searches.save(actor=manager, name="Invalid", shared=False, parameters=invalid)


def test_changed_field_unit_blocks_save_and_replay_but_allows_rename(client, people):
    manager = people["manager"]
    client.force_login(manager)
    definition = define(manager, "WEIGHT", "number", unit="mg", decimal_places=2)
    params = {"field_min_WEIGHT": "1.00", "sort": "type"}
    url = client.get(LIST, params).context["save_search_url"]
    dialog = client.get(url)
    assert "(mg)" in dialog.context["current"]
    data = {"name": "Heavy", "references": dialog.context["form"]["references"].value()}
    assert client.post(url, data).status_code == 302
    search = SavedSearch.objects.get()
    change(manager, definition, unit="g")
    refused = client.post(url, {**data, "name": "Stale"})
    assert refused.context["form"].errors and SavedSearch.objects.count() == 1
    page = client.get(LIST, {"saved": search.pk})
    assert page.context["filter_form"].errors and not page.context["export_url"]
    edit = page.context["saved_searches"][0].edit_url
    assert "replace" not in client.get(edit).context["form"].fields
    renamed = client.post(edit, {"name": "Review weight", "expected_revision": 1}, follow=True)
    assert renamed.context["filter_form"].errors and not renamed.context["export_url"]
    assert SavedSearch.objects.get().name == "Review weight"


def test_exact_field_and_cutoff_and_service_boundaries(people, world, monkeypatch):
    manager = people["manager"]
    define(manager, "SCORE", "number", unit="mg", decimal_places=6)
    params = {
        "field_min_SCORE": "0.000001",
        "event_until": "2026-01-01T00:00:00.123456Z",
        "sort": "type",
    }
    kwargs = {"name": "Readings", "shared": True, "parameters": params}
    with pytest.raises(PermissionDenied):
        searches.save(actor=people["nobody"], **kwargs)
    search = searches.save(actor=manager, **kwargs)
    assert search.parameters == params
    with pytest.raises(PermissionDenied):
        searches.save(actor=people["technician"], pk=search.pk, expected_revision=1, **kwargs)
    manager.is_active = False
    with pytest.raises(PermissionDenied):
        searches.visible_to(manager)
    with pytest.raises(PermissionDenied):
        searches.save(actor=manager, pk=search.pk, expected_revision=1, **kwargs)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(searches, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        searches.save(actor=people["admin"], pk=search.pk, expected_revision=1, **kwargs)
    search.refresh_from_db()
    assert search.revision == 1
