"""A visit belongs to one study. Registration retains the name staff chose."""

import csv
import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from distribution import services
from distribution.models import Study
from specimens import exports, visits
from specimens.models import ImportCommit, SavedSearch, Specimen
from specimens.tests.conftest import child, derive
from specimens.tests.test_api import issue
from specimens.tests.test_import_export import commit
from specimens.tests.test_import_lineage import ALIQUOT, DERIVATIVE, PRIMARY, validate
from specimens.tests.test_views_actions import _derive_data, correction_data, stamp

from .conftest import ago, catalogue, register
from .helpers import govern, make_study

pytestmark = pytest.mark.django_db


def plan(manager, study, world, **changes):
    study.refresh_from_db()
    return services.save_study_visit(
        **{
            "actor": manager,
            "study_id": study.pk,
            "expected_revision": study.revision,
            "name": "Month 6",
            "code": "M6",
            "position": 2,
            "day_offset": None,
            "expected": {world.plasma.pk: 2},
            "reason": "Synthetic plan",
            **changes,
        }
    )


def test_visit_permissions_versions_and_retirement(client, people, dist, world):
    study = dist.study
    url = reverse("distribution:study-visit-add", args=[study.pk])
    for role in ("technician", "viewer", "nobody"):
        client.force_login(people[role])
        assert client.post(url).status_code == 403
        with pytest.raises(PermissionDenied):
            plan(people[role], study, world)
    with pytest.raises(PermissionDenied):
        visits.choices(people["nobody"])
    client.force_login(people["admin"])
    data = {
        "code": "m6",
        "name": "Month 6",
        "position": 2,
        "day_offset": 180,
        "reason": "Synthetic plan",
        "expected_revision": study.revision,
    }
    assert client.post(url, data).status_code == 422
    data[f"count_{world.plasma.pk}"] = 2
    assert client.post(url, data).status_code == 302
    visit = study.visits.get()
    assert (visit.code, visit.day_offset) == ("M6", 180)
    edit = reverse("distribution:study-visit-edit", args=[study.pk, visit.pk])
    client.force_login(people["manager"])
    assert client.post(edit, data).status_code == 422
    data.update(expected_revision=study.revision + 1, reason="Synthetic retirement")
    assert client.post(url, data).status_code == 422
    data["name"] = "Six months"
    data[f"count_{world.plasma.pk}"] = 1
    assert client.post(edit, data).status_code == 302
    visit.refresh_from_db()
    assert not visit.is_active and visit.revision == 2
    event = AuditEvent.objects.get(action="distribution.study_visit_saved", reason=data["reason"])
    assert event.actor == people["manager"] and event.object_id == str(study.pk)
    assert event.before["is_active"] and not event.after["is_active"]
    assert event.before["expected"] == {"PLASMA": 2}
    client.force_login(people["viewer"])
    page = client.get(reverse("distribution:study-detail", args=[study.pk]))
    assert edit not in page.text and url not in page.text
    assert (
        "M6 · Month 6 · Order 2 · Day 180 · 2 PLASMA · Active → "
        "M6 · Six months · Order 2 · Day 180 · 1 PLASMA · Retired"
    ) in page.text


def test_register_split_and_correct_retired_visit(client, people, dist, world):
    manager, tech = people["manager"], people["technician"]
    visit = plan(manager, dist.study, world)
    client.force_login(tech)
    url = reverse("specimens:specimen-create")
    token = f"{visit.pk}:1"
    assert token in client.get(url).text
    response = client.post(
        url,
        {
            "specimen_type": world.plasma.pk,
            "container_type": world.cryovial.pk,
            "quantity": "3",
            "unit": world.ml.pk,
            "collection": world.collection.pk,
            "collected_at": stamp(ago(180)),
            "occurred_at": stamp(ago(60)),
            "baseline_unknown": "on",
            "custodian": tech.pk,
            "reason": "Synthetic intake",
            "visit_id": token,
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    parent = Specimen.objects.get(visit_id=visit.pk)
    assert parent.visit_label == "Month 6" and "Month 6" in client.get(response.url).text
    plan(manager, dist.study, world, visit_id=visit.pk, name="Six months", is_active=False)
    assert token not in client.get(url).text
    split = reverse("specimens:derive", args=[parent.pk])
    assert client.post(split, _derive_data(client.get(split), world, [{}, {}])).status_code == 302
    next_visit = plan(manager, dist.study, world, code="M12", name="Month 12", position=3)
    url = reverse("specimens:correct", args=[parent.pk])
    assert client.post(url).status_code == 403
    client.force_login(manager)
    data = correction_data(client.get(url))
    data.update(visit_id=f"{next_visit.pk}:1", visit_label="", reason="Synthetic correction")
    assert client.post(url, data).status_code == 302
    parent.refresh_from_db()
    assert (parent.visit_id, parent.visit_label) == (next_visit.pk, "Month 12")
    correction = parent.corrections.get()
    assert correction.before == {"visit_id": str(visit.pk), "visit_label": "Month 6"}
    assert correction.after["visit_label"] == "Month 12"
    assert (
        Specimen.objects.filter(parent=parent, visit_id=visit.pk, visit_label="Month 6").count()
        == 2
    )


def test_import_resolves_visit_in_collection_and_rechecks_before_commit(people, dist, world):
    manager, tech = people["manager"], people["technician"]
    visit = plan(manager, dist.study, world)
    row = dict(PRIMARY, visit_code="M6")
    batch = validate(tech, DERIVATIVE, ALIQUOT, row)
    assert not batch.errors
    result = commit(tech, batch)
    assert (
        Specimen.objects.filter(
            pk__in=result.specimen_ids, visit_id=visit.pk, visit_label="Month 6"
        ).count()
        == 3
    )

    invalid = validate(tech, dict(row, visit_code="M99"), dict(ALIQUOT, visit_code="M6"))
    assert [(e["line"], e["column"]) for e in invalid.errors if e["column"] == "visit_code"] == [
        (2, "visit_code"),
        (3, "visit_code"),
    ]
    assert "M99" in invalid.errors[0]["message"]
    assert validate(tech, dict(row, visit_label="Month 6")).errors[0]["column"] == "visit_label"
    batch = validate(tech, dict(PRIMARY, row_key="FIRST"), row)
    plan(manager, dist.study, world, visit_id=visit.pk, is_active=False)
    with pytest.raises(ValidationError, match="File line 3 .*visit_code"):
        commit(tech, batch)
    assert not ImportCommit.objects.filter(batch=batch).exists()
    assert Specimen.objects.filter(visit_id=visit.pk).count() == 3


def test_stale_visit_choice_requires_reopening_and_reselection(client, people, dist, world):
    manager = people["manager"]
    visit = plan(manager, dist.study, world)
    specimen = register(
        people["technician"], world, visit_id=visit.pk, detail_revisions={"visit_id": 1}
    )
    other = catalogue(manager, "collection", code="SYN-B", name="Synthetic B")
    dist.study.refresh_from_db()
    services.link_collection(
        actor=manager,
        study_id=dist.study.pk,
        collection_id=other.pk,
        expected_revision=dist.study.revision,
        reason="Synthetic second collection",
    )
    client.force_login(manager)
    url = reverse("specimens:correct", args=[specimen.pk])
    data = correction_data(client.get(url))
    data.update(collection=other.pk, visit_id=f"{visit.pk}:1", reason="Synthetic correction")
    plan(manager, dist.study, world, visit_id=visit.pk, name="Six months")
    for target in (url, reverse("specimens:specimen-create")):
        response = client.post(target, data)
        assert response.status_code == 409
        assert "Nothing was saved" in response.text
        assert "<form" not in response.text.partition("<main")[2].partition("</main>")[0]
    assert client.post(url, dict(data, visit_id="keep")).status_code == 422
    assert client.post(url, dict(data, visit_id=f"{visit.pk}:2")).status_code == 302
    specimen.refresh_from_db()
    assert (specimen.collection_id, specimen.visit_id, specimen.visit_label) == (
        other.pk,
        visit.pk,
        "Six months",
    )
    assert specimen.corrections.get().before["visit_label"] == "Month 6"


def test_governance_change_does_not_reassign_a_code(people, dist, world):
    manager, tech = people["manager"], people["technician"]
    old = plan(manager, dist.study, world)
    batch = validate(tech, dict(PRIMARY, visit_code="M6"))
    other = services.save_study(
        actor=manager,
        study_id=None,
        expected_revision=None,
        values={"code": "SYN-OTHER", "title": "Synthetic study"},
    )
    replacement = plan(manager, other, world)
    with pytest.raises(ValidationError, match="current visit"):
        register(tech, world, visit_id=replacement.pk, detail_revisions={"visit_id": 1})
    with pytest.raises(ValidationError, match="Choose a study visit"):
        register(tech, world, visit_label="Month 6")
    dist.study.refresh_from_db()
    services.end_collection_link(
        actor=manager,
        link_id=dist.study.collection_links.get().pk,
        expected_revision=dist.study.revision,
        reason="Synthetic link ended",
    )
    assert register(tech, world, visit_label="Free text").visit_id is None
    other.refresh_from_db()
    services.link_collection(
        actor=manager,
        study_id=other.pk,
        collection_id=world.collection.pk,
        expected_revision=other.revision,
        reason="Synthetic relink",
    )
    with pytest.raises(ValidationError, match="visit_code"):
        commit(tech, batch)
    assert not Specimen.objects.filter(visit_id__in=[old.pk, replacement.pk]).exists()


def specimens_across_studies(people, world):
    """A baseline and four Month 6 labels across two studies and one unlinked specimen."""
    manager = people["manager"]
    typed = register(manager, world, visit_label="Month 6")
    first = make_study(people, "SYN-A")
    link = govern(people, first, world.collection)
    base = plan(manager, first, world, code="BASE", name="Baseline", position=1)
    baseline = register(manager, world, visit_id=base.pk, detail_revisions={"visit_id": 1})
    old = plan(manager, first, world)
    parent = register(manager, world, visit_id=old.pk, detail_revisions={"visit_id": 1})
    (aliquot,) = derive(manager, parent, [child(world, "1")], "1")
    plan(manager, first, world, visit_id=old.pk, name="Six months", is_active=False)
    first.refresh_from_db()
    services.end_collection_link(
        actor=manager,
        link_id=link.pk,
        expected_revision=first.revision,
        reason="Synthetic study change",
    )
    second = make_study(people, "SYN-B")
    govern(people, second, world.collection)
    new = plan(manager, second, world)
    latest = register(manager, world, visit_id=new.pk, detail_revisions={"visit_id": 1})
    return typed, baseline, parent, aliquot, latest


def test_specimen_csv_uses_the_recorded_visit_after_a_study_change(client, people, world):
    typed, baseline, parent, aliquot, latest = specimens_across_studies(people, world)
    viewer = people["viewer"]
    client.force_login(viewer)
    page = client.get(
        reverse("specimens:specimen-list"),
        {"participant": world.participant.code, "sort": "accession"},
    )
    assert list(page.context["page_obj"]) == [typed, baseline, parent, aliquot, latest]
    url = page.context["export_url"]
    rows = list(csv.DictReader(io.StringIO(client.get(url).content.decode())))
    assert [row["accession"] for row in rows] == [s.accession for s in page.context["page_obj"]]
    assert [(r["visit_label"], r["visit_study_code"], r["visit_code"]) for r in rows] == [
        ("Month 6", "", ""),
        ("Baseline", "SYN-A", "BASE"),
        ("Month 6", "SYN-A", "M6"),
        ("Month 6", "SYN-A", "M6"),
        ("Month 6", "SYN-B", "M6"),
    ]
    audit = AuditEvent.objects.get(action="specimens.export")
    assert audit.actor == viewer and audit.after["count"] == 5
    assert audit.after["filters"] == {"participant": str(world.participant.pk)}
    client.force_login(people["nobody"])
    assert client.get(reverse("specimens:specimen-list")).status_code == 403
    assert client.get(url).status_code == 403


def test_visits_in_study_follow_recorded_links_across_a_study_change(client, people, world):
    _, baseline, parent, aliquot, latest = specimens_across_studies(people, world)
    viewer = people["viewer"]
    client.force_login(viewer)
    register_url = reverse("specimens:specimen-list")
    study = str(Study.objects.get(code="SYN-A").pk)
    filters = {"visit_study": study, "sort": "accession"}
    expected = [baseline, parent, aliquot]
    for extra, matches in [
        ({"lineage": "primary"}, [baseline, parent]),
        ({"visit": str(parent.visit_id)}, [parent, aliquot]),
        ({}, expected),
    ]:
        page = client.get(register_url, {**filters, **extra})
        assert list(page.context["page_obj"]) == matches
        export = client.get(page.context["export_url"])
        rows = csv.DictReader(io.StringIO(export.content.decode()))
        assert [row["accession"] for row in rows] == [s.accession for s in matches]
        audit = AuditEvent.objects.filter(actor=viewer, action="specimens.export").last()
        assert audit.after["filters"] == {"visit_study": study, **extra}
        assert audit.after["count"] == len(matches)

    url = page.context["save_search_url"]
    refs = client.get(url).context["form"]["references"].value()
    assert client.post(url, {"name": "SYN-A visits", "references": refs}).status_code == 302
    saved = SavedSearch.objects.get(owner=viewer)
    assert saved.parameters == filters
    assert list(client.get(register_url, {"saved": saved.pk}).context["page_obj"]) == expected
    headers = {"Authorization": f"Bearer {issue(viewer)}"}
    api = reverse("api-specimens")
    results = client.get(api, filters, headers=headers).json()["results"]
    assert [row["specimen_id"] for row in results] == [s.accession for s in expected]

    for field, conflict in [
        ("visit", {"visit_study": study, "visit": latest.visit_id}),
        ("visit_link", {"visit_study": study, "visit_link": "none"}),
        ("visit_link", {"visit_study": study, "visit_link": "label_only"}),
        ("visit_link", {"visit_study": study, "visit_link": "blank"}),
        ("visit_link", {"visit": parent.visit_id, "visit_link": "blank"}),
        ("visit_link", {"visit_label": "Month 6", "visit_link": "blank"}),
    ]:
        page = client.get(register_url, {**conflict, "sort": "accession"})
        assert field in page.context["filter_form"].errors
        assert not page.context["page_obj"] and not page.context["export_url"]
        assert client.get(reverse("specimens:export"), conflict).status_code == 302
        assert client.get(api, conflict, headers=headers).status_code == 400
        with pytest.raises(ValidationError, match="Invalid study visit filters"):
            exports.export_specimens(actor=viewer, filters=conflict)

    viewer.groups.clear()
    assert client.get(register_url, filters).status_code == 403
    assert client.get(reverse("specimens:export"), filters).status_code == 403
    assert client.get(api, filters, headers=headers).status_code == 403
