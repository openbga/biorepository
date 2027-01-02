"""Study visits count registered primaries, including when a plan changes."""

import csv
import io
import re
from html import unescape
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import strip_tags

from core.models import AuditEvent
from distribution import governance_views, services
from distribution.models import OutputRecord, Study
from specimens.models import Participant, SavedSearch
from specimens.tests.conftest import child, derive
from specimens.tests.test_api import issue
from specimens.tests.test_import_export import commit
from specimens.tests.test_import_lineage import ALIQUOT, DERIVATIVE, PRIMARY, validate

from .conftest import register
from .helpers import consent_for, govern, make_study
from .test_study_visits import plan, specimens_across_studies

pytestmark = pytest.mark.django_db


def report(study, **query):
    return reverse("distribution:study-visits", args=[study.pk], query=query)


def download(response):
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    return list(csv.reader(io.StringIO(response.content.decode())))


def test_planned_visit_matches_register_even_after_rename_and_retirement(
    client, people, dist, world
):
    manager, tech = people["manager"], people["technician"]
    # Same label without a plan and on a different visit must not inflate the count.
    register(tech, world, visit_label="Month 6")
    visit = plan(manager, dist.study, world)
    other = plan(manager, dist.study, world, code="OTHER")
    register(tech, world, visit_id=other.pk, detail_revisions={"visit_id": 1})
    commit(tech, validate(tech, dict(PRIMARY, visit_code="M6"), ALIQUOT, DERIVATIVE))
    plan(
        manager,
        dist.study,
        world,
        visit_id=visit.pk,
        is_active=False,
        name="Six months",
        expected={world.plasma.pk: 1, world.serum.pk: 1},
    )
    plan(manager, dist.study, world, code="UNUSED", is_active=False)
    client.force_login(people["viewer"])
    page = client.get(report(dist.study))
    assert [v.code for v in page.context["visits"]] == ["M6", "OTHER"]
    page = client.get(report(dist.study, visit=visit.pk, completeness="incomplete"))
    assert page.context["page_obj"].paginator.count == 1
    assert "Six months" in page.text and "(retired)" in page.text
    links = re.findall(r'href="([^"]+\?participant=[^"]+)"', page.text)
    assert len(links) == 2
    for href, expected in zip(links, [1, 0], strict=True):
        linked = client.get(unescape(href))
        assert linked.context["filter_form"].is_valid()
        assert linked.context["page_obj"].paginator.count == expected
        for specimen in linked.context["page_obj"]:
            assert specimen.visit_id == visit.pk and specimen.derivation_kind == "primary"
        assert len(download(client.get(linked.context["export_url"]))) == expected + 1
    assert download(client.get(page.context["export_url"])) == [
        ["Participant", "Six months (M6) (retired)"],
        ["P-000123", "Incomplete · PLASMA 1/1 · SERUM 0/1"],
    ]
    record = OutputRecord.objects.get(kind="export")
    assert record.actor == people["viewer"] and record.count == 1
    assert record.details["study"] == str(dist.study.pk)
    assert record.details["filters"] == {"visit": str(visit.pk), "completeness": "incomplete"}
    assert AuditEvent.objects.get(action="distribution.exported").object_id == str(record.pk)


def test_no_study_visit_distinguishes_links_from_labels_after_retirement(
    client, people, dist, world
):
    manager, viewer = people["manager"], people["viewer"]
    world.participant = Participant.objects.create(code="SYN-M6", created_by=manager)
    typed = register(manager, world, visit_label="Month 6")
    visit = plan(manager, dist.study, world)
    blank = register(manager, world)
    linked = register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    derive(manager, typed, [child(world, "0.5"), child(world, "0.5")], "1")

    client.force_login(viewer)
    register_url = reverse("specimens:specimen-list")
    filters = {
        "collection": str(world.collection.pk),
        "participant": world.participant.code,
        "lineage": "primary",
        "sort": "accession",
    }

    def check_selection(query, expected):
        page = client.get(register_url, query)
        assert list(page.context["page_obj"]) == expected
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == [s.accession for s in expected]
        return page

    check_selection(filters, [typed, blank, linked])
    check_selection({**filters, "visit_label": "Month 6"}, [typed, linked])
    check_selection({**filters, "visit": visit.pk}, [linked])
    unlinked = {**filters, "visit_link": "none"}
    check_selection({**unlinked, "visit_label": "Month 6"}, [typed])
    page = check_selection(unlinked, [typed, blank])
    url = page.context["save_search_url"]
    refs = client.get(url).context["form"]["references"].value()
    assert client.post(url, {"name": "Unlinked primaries", "references": refs}).status_code == 302
    saved = SavedSearch.objects.get(owner=viewer)
    assert saved.parameters == unlinked

    plan(manager, dist.study, world, visit_id=visit.pk, is_active=False)
    check_selection({"saved": saved.pk}, [typed, blank])
    audit = AuditEvent.objects.filter(actor=viewer, action="specimens.export").last()
    assert audit.after["filters"]["visit_link"] == "none" and audit.after["count"] == 2
    headers = {"Authorization": f"Bearer {issue(viewer)}"}
    api = reverse("api-specimens")
    rows = client.get(api, unlinked, headers=headers).json()["results"]
    assert [row["specimen_id"] for row in rows] == [typed.accession, blank.accession]
    visits = client.get(report(dist.study, q=world.participant.code))
    assert download(client.get(visits.context["export_url"]))[1:] == [
        [world.participant.code, "Incomplete · PLASMA 1/2"]
    ]

    viewer.groups.clear()
    assert client.get(register_url, {"saved": saved.pk}).status_code == 403
    assert client.get(reverse("specimens:export"), unlinked).status_code == 403
    assert client.get(api, unlinked, headers=headers).status_code == 403


@pytest.fixture
def partial_visit(people, dist, world):
    manager = people["manager"]
    visit = plan(manager, dist.study, world)
    at_visit = {"visit_id": visit.pk, "detail_revisions": {"visit_id": 1}}
    world.participant = Participant.objects.create(code="SYN-A", created_by=manager)
    assigned = register(manager, world, **at_visit)
    unassigned = register(manager, world, participant_id=None, **at_visit)
    (aliquot,) = derive(manager, unassigned, [child(world, "1")], "1")
    no_visit = register(manager, world, participant_id=None)
    return visit, assigned, unassigned, aliquot, no_visit


def test_no_participant_reconciles_register_with_visit_counts(client, people, dist, partial_visit):
    visit, _, unassigned, aliquot, no_visit = partial_visit
    viewer = people["viewer"]
    client.force_login(viewer)
    register_url = reverse("specimens:specimen-list")
    missing = {"participant_link": "none"}
    month_six = {**missing, "visit": str(visit.pk)}
    primary = {**month_six, "lineage": "primary"}
    for filters, expected in [
        (missing, [unassigned, aliquot, no_visit]),
        ({**missing, "visit_link": "linked"}, [unassigned, aliquot]),
        (month_six, [unassigned, aliquot]),
        (primary, [unassigned]),
    ]:
        page = client.get(register_url, {**filters, "sort": "accession"})
        assert list(page.context["page_obj"]) == expected
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == [s.accession for s in expected]
        audit = AuditEvent.objects.filter(actor=viewer, action="specimens.export").last()
        assert audit.after["filters"] == filters and audit.after["count"] == len(expected)

    visits = client.get(report(dist.study, q="SYN-A"))
    assert download(client.get(visits.context["export_url"]))[1:] == [
        ["SYN-A", "Incomplete · PLASMA 1/2"]
    ]
    check_saved_selection(client, viewer, primary, [unassigned])


@pytest.fixture
def two_participant_visit(people, world, partial_visit):
    visit, first, unassigned, _, _ = partial_visit
    manager = people["manager"]
    world.participant = Participant.objects.create(code="SYN-B", created_by=manager)
    second = register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    (aliquot,) = derive(manager, second, [child(world, "1")], "1")
    return visit, first, unassigned, second, aliquot


def test_has_participant_matches_across_codes_and_lineages(
    client, people, dist, two_participant_visit
):
    visit, first, unassigned, second, aliquot = two_participant_visit
    viewer = people["viewer"]
    client.force_login(viewer)
    linked = {"participant_link": "linked"}
    month_six = {"visit": str(visit.pk)}
    primary = {**month_six, "lineage": "primary"}
    for filters, expected in [
        (primary, [first, unassigned, second]),
        ({**primary, "participant_link": "none"}, [unassigned]),
        (linked, [*dist.specimens, first, second, aliquot]),
        ({**month_six, **linked}, [first, second, aliquot]),
        ({**month_six, **linked, "participant": "SYN-A"}, [first]),
    ]:
        page = client.get(reverse("specimens:specimen-list"), {**filters, "sort": "accession"})
        assert list(page.context["page_obj"]) == expected
    check_saved_selection(client, viewer, {**primary, **linked}, [first, second])


@pytest.mark.parametrize("scope", ["all", "label", "study", "visit"])
def test_has_study_visit_follows_recorded_links_across_studies(client, people, world, scope):
    _, baseline, parent, aliquot, latest = specimens_across_studies(people, world)
    viewer = people["viewer"]
    client.force_login(viewer)
    study = str(Study.objects.get(code="SYN-A").pk)
    extra, expected = {
        "all": ({}, [baseline, parent, aliquot, latest]),
        "label": ({"visit_label": "Month 6"}, [parent, aliquot, latest]),
        "study": ({"visit_study": study, "lineage": "primary"}, [baseline, parent]),
        "visit": ({"visit": str(latest.visit_id)}, [latest]),
    }[scope]
    check_saved_selection(client, viewer, {"visit_link": "linked", **extra}, expected)


@pytest.mark.parametrize("scope", ["all", "primary", "label"])
def test_visit_label_only_includes_inherited_labels_without_links(
    client, people, dist, world, scope
):
    manager, viewer = people["manager"], people["viewer"]
    world.participant = Participant.objects.create(code="SYN-M6", created_by=manager)
    month = register(manager, world, visit_label="Month 6")
    baseline = register(manager, world, visit_label="Baseline")
    visit = plan(manager, dist.study, world)
    register(manager, world)
    register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    aliquots = derive(manager, month, [child(world, "0.5"), child(world, "0.5")], "1")
    plan(manager, dist.study, world, visit_id=visit.pk, is_active=False)

    client.force_login(viewer)
    filters = {"visit_link": "label_only", "participant": world.participant.code}
    extra, expected = {
        "all": ({}, [month, baseline, *aliquots]),
        "primary": ({"lineage": "primary"}, [month, baseline]),
        "label": ({"visit_label": "month 6"}, [month, *aliquots]),
    }[scope]
    check_saved_selection(client, viewer, {**filters, **extra}, expected)


@pytest.mark.parametrize("scope", ["blank", "blank_primary", "label_only", "none"])
def test_unlinked_visit_filters_distinguish_blank_and_inherited_labels(
    client, people, dist, world, scope
):
    manager, viewer = people["manager"], people["viewer"]
    world.participant = Participant.objects.create(code="SYN-M6", created_by=manager)
    typed = register(manager, world, visit_label="Month 6")
    blank = register(manager, world)
    (labelled_child,) = derive(manager, typed, [child(world, "1")], "1")
    (blank_child,) = derive(manager, blank, [child(world, "1")], "1")
    visit = plan(manager, dist.study, world)
    register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    plan(manager, dist.study, world, visit_id=visit.pk, is_active=False)

    client.force_login(viewer)
    filters, expected = {
        "blank": ({"visit_link": "blank"}, [blank, blank_child]),
        "blank_primary": ({"visit_link": "blank", "lineage": "primary"}, [blank]),
        "label_only": ({"visit_link": "label_only"}, [typed, labelled_child]),
        "none": ({"visit_link": "none"}, [typed, blank, labelled_child, blank_child]),
    }[scope]
    filters["participant"] = world.participant.code
    check_saved_selection(client, viewer, filters, expected)


def check_saved_selection(client, viewer, filters, expected):
    register_url = reverse("specimens:specimen-list")
    page = client.get(register_url, {**filters, "sort": "accession"})
    assert list(page.context["page_obj"]) == expected
    url = page.context["save_search_url"]
    refs = client.get(url).context["form"]["references"].value()
    assert client.post(url, {"name": "Month 6", "references": refs}).status_code == 302
    saved = SavedSearch.objects.get(owner=viewer)
    assert saved.parameters == {**filters, "sort": "accession"}
    reopened = client.get(register_url, {"saved": saved.pk})
    assert list(reopened.context["page_obj"]) == expected
    ids = [s.accession for s in expected]
    assert [row[0] for row in download(client.get(reopened.context["export_url"]))[1:]] == ids
    audit = AuditEvent.objects.filter(actor=viewer, action="specimens.export").last()
    audited = filters.copy()
    if "participant" in filters:
        audited["participant"] = str(expected[0].participant_id)
    assert audit.after["filters"] == audited and audit.after["count"] == len(ids)
    api = reverse("api-specimens")
    headers = {"Authorization": f"Bearer {issue(viewer)}"}
    rows = client.get(api, filters, headers=headers).json()["results"]
    assert [row["specimen_id"] for row in rows] == ids

    viewer.groups.clear()
    assert client.get(register_url, filters).status_code == 403
    assert client.get(register_url, {"saved": saved.pk}).status_code == 403
    assert client.get(reverse("specimens:export"), filters).status_code == 403
    assert client.get(api, filters, headers=headers).status_code == 403


def test_unassigned_primaries_link_to_the_displayed_visits(
    client, people, dist, world, partial_visit
):
    manager = people["manager"]
    month, _, unassigned, _, _ = partial_visit
    plan(manager, dist.study, world, visit_id=month.pk, is_active=False)
    base = plan(manager, dist.study, world, code="BASE", name="Baseline", position=1)
    client.force_login(people["viewer"])
    label = "Primary specimens without a participant"
    link = rf'href="([^"]+)">{label}'
    assert not re.search(link, client.get(report(dist.study, visit=base.pk)).text)

    # Include a type outside the plan and keep both visits after a change of study.
    baseline = [
        register(
            manager,
            world,
            participant_id=None,
            specimen_type_id=kind.pk,
            visit_id=base.pk,
            detail_revisions={"visit_id": 1},
        )
        for kind in (world.plasma, world.serum)
    ]
    dist.study.refresh_from_db()
    services.end_collection_link(
        actor=manager,
        link_id=dist.study.collection_links.get().pk,
        expected_revision=dist.study.revision,
        reason="Synthetic study change",
    )
    other = make_study(people, "SYN-OTHER")
    govern(people, other, world.collection)
    another_month = plan(manager, other, world)
    register(
        manager,
        world,
        participant_id=None,
        visit_id=another_month.pk,
        detail_revisions={"visit_id": 1},
    )

    for selection, expected in [
        ({"visit": month.pk}, [unassigned]),
        ({"visit": base.pk}, baseline),
        ({}, [unassigned, *baseline]),
    ]:
        for filters in ({}, {"q": "SYN-ABSENT"}, {"completeness": "complete"}):
            page = client.get(report(dist.study, **selection, **filters))
            if filters:
                assert not page.context["page_obj"]
            [href] = re.findall(link, page.text)
            assert f"{label} ({len(expected)})" in strip_tags(page.text)
            linked = client.get(unescape(href))
            assert set(linked.context["page_obj"]) == set(expected)

    assert not re.search(link, client.get(report(dist.study, visit=another_month.pk)).text)
    page = client.get(report(dist.study, visit=month.pk))
    assert "1/2 Plasma" in strip_tags(page.text)
    assert download(client.get(page.context["export_url"])) == [
        ["Participant", "Month 6 (M6) (retired)"],
        ["P-000123", "None · PLASMA 0/2"],
        ["SYN-A", "Incomplete · PLASMA 1/2"],
    ]
    client.force_login(people["nobody"])
    assert client.get(report(dist.study)).status_code == 403
    assert client.get(unescape(href)).status_code == 403


def test_primary_totals_open_all_participants_in_register_and_csv(
    client, people, dist, world, two_participant_visit
):
    month, first, _, second, _ = two_participant_visit
    manager = people["manager"]
    plan(manager, dist.study, world, visit_id=month.pk, is_active=False)
    base = plan(manager, dist.study, world, code="BASE", name="Baseline", position=1)
    client.force_login(people["viewer"])
    label = "Primary specimens with a participant"
    link = rf'href="([^"]+)">{label}'
    for visit in (base.pk, uuid4()):
        assert not re.search(link, client.get(report(dist.study, visit=visit)).text)

    serum = register(
        manager,
        world,
        participant_id=first.participant_id,
        specimen_type_id=world.serum.pk,
        visit_id=base.pk,
        detail_revisions={"visit_id": 1},
    )
    for selection, expected in [
        ({"visit": month.pk}, [first, second]),
        ({"visit": base.pk}, [serum]),
        ({}, [first, second, serum]),
    ]:
        page = client.get(report(dist.study, **selection))
        [href] = re.findall(link, page.text)
        assert f"{label} ({len(expected)})" in strip_tags(page.text)
        for filters in ({"q": "SYN-ABSENT"}, {"completeness": "complete"}):
            empty = client.get(report(dist.study, **selection, **filters))
            assert not empty.context["page_obj"]
            assert re.findall(link, empty.text) == [href]
            assert f"{label} ({len(expected)})" in strip_tags(empty.text)

        linked = client.get(unescape(href))
        assert set(linked.context["page_obj"]) == set(expected)
        rows = download(client.get(linked.context["export_url"]))
        assert sorted(row[0] for row in rows[1:]) == sorted(s.accession for s in expected)

    client.force_login(people["nobody"])
    assert client.get(report(dist.study)).status_code == 403
    assert client.get(unescape(href)).status_code == 403
    assert client.get(linked.context["export_url"]).status_code == 403


def test_participant_totals_open_exact_primaries_at_displayed_visits(client, people, dist, world):
    manager, viewer = people["manager"], people["viewer"]
    first, similar, empty = [
        Participant.objects.create(code=code, created_by=manager)
        for code in ("SYN-A", "SYN-A1", "SYN-B")
    ]
    consent_for(people, dist.study, dist.form, empty, decision="refused")
    world.participant = first
    register(manager, world, visit_label="Month 6")
    baseline = {"code": "BASE", "name": "Baseline", "position": 1}
    plasma = {world.plasma.pk: 1}
    base = plan(manager, dist.study, world, **baseline, expected={**plasma, world.serum.pk: 1})
    month = plan(manager, dist.study, world, expected=plasma)
    serum = register(
        manager,
        world,
        specimen_type_id=world.serum.pk,
        visit_id=base.pk,
        detail_revisions={"visit_id": 1},
    )
    at_month = {"visit_id": month.pk, "detail_revisions": {"visit_id": 1}}
    parent = register(manager, world, **at_month)
    other = register(manager, world, participant_id=similar.pk, **at_month)
    derive(manager, parent, [child(world, "1")], "1")
    plan(manager, dist.study, world, **baseline, visit_id=base.pk, expected=plasma)
    plan(manager, dist.study, world, visit_id=month.pk, expected=plasma, is_active=False)

    client.force_login(viewer)
    for selection, expected in [
        ({"q": "SYN-"}, [[serum, parent], [other], []]),
        ({"q": "SYN-", "visit": base.pk}, [[serum], [], []]),
        ({"q": "SYN-", "visit": month.pk}, [[parent], [other], []]),
        ({"q": first.code}, [[serum, parent], [other]]),
    ]:
        page = client.get(report(dist.study, **selection))
        scope = (
            {"visit": str(selection["visit"])}
            if "visit" in selection
            else {"visit_study": str(dist.study.pk)}
        )
        body = page.text.split("<tbody>")[1].split("</tbody>")[0]
        links = re.findall(r'<a [^>]*href="([^"]+)"[^>]*>(\d+)</a>', body)
        for person, (href, count), specimens in zip(
            page.context["page_obj"], links, expected, strict=True
        ):
            assert int(count) == len(specimens)
            linked = client.get(unescape(href))
            assert set(linked.context["page_obj"]) == set(specimens)
            rows = download(client.get(linked.context["export_url"]))
            assert sorted(row[0] for row in rows[1:]) == sorted(s.accession for s in specimens)
            audit = AuditEvent.objects.filter(actor=viewer, action="specimens.export").last()
            assert audit.after["filters"] == {
                **scope,
                "participant": str(person.pk),
                "lineage": "primary",
            }
            assert audit.after["count"] == len(specimens)

    viewer.groups.clear()
    assert client.get(report(dist.study)).status_code == 403
    assert client.get(unescape(href)).status_code == 403
    assert client.get(linked.context["export_url"]).status_code == 403


def test_invalid_link_filters_never_widen_the_search(client, people, dist, world):
    visit = plan(people["manager"], dist.study, world)
    viewer = people["viewer"]
    client.force_login(viewer)
    headers = {"Authorization": f"Bearer {issue(viewer)}"}
    for field, query in (
        ("visit_study", {"visit_study": [dist.study.pk, ""]}),
        ("visit_study", {"visit_study": uuid4()}),
        ("visit_link", {"visit_link": "none", "visit": visit.pk}),
        ("visit_link", {"visit_link": "label_only", "visit": visit.pk}),
        ("visit_link", {"visit_link": ["none", ""]}),
        ("visit_link", {"visit_link": "unknown"}),
        ("participant_link", {"participant_link": "none", "participant": world.participant.code}),
        ("participant_link", {"participant_link": ["none", ""]}),
        ("participant_link", {"participant_link": "unknown"}),
        ("participant", {"participant_link": "none", "participant": [world.participant.code, ""]}),
    ):
        page = client.get(reverse("specimens:specimen-list"), query)
        assert field in page.context["filter_form"].errors
        assert not page.context["page_obj"] and not page.context["export_url"]
        assert client.get(reverse("specimens:export"), query).status_code == 302
        assert client.get(reverse("api-specimens"), query, headers=headers).status_code == 400


@pytest.fixture
def plasma_visits(people, dist, world):
    manager = people["manager"]
    baseline = plan(manager, dist.study, world, code="BASE", name="Baseline", position=1)
    month_six = plan(manager, dist.study, world)
    for code, first, second in [("SYN-A", 1, 0), ("SYN-B", 2, 1), ("SYN-C", 2, 2), ("SYN-D", 3, 0)]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        for visit, count in [(baseline, first), (month_six, second)]:
            for _ in range(count):
                register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    return baseline, month_six


def test_missing_specimens_match_any_displayed_visit_once(client, people, dist, plasma_visits):
    baseline, month_six = plasma_visits
    client.force_login(people["viewer"])
    complete = "Complete · PLASMA 2/2"
    partial = "Incomplete · PLASMA 1/2"
    none = "None · PLASMA 0/2"
    for chosen, headings, rows in [
        (baseline, ["Baseline (BASE)"], [["SYN-A", partial]]),
        (month_six, ["Month 6 (M6)"], [["SYN-D", none], ["SYN-B", partial], ["SYN-A", none]]),
        (
            None,
            ["Baseline (BASE)", "Month 6 (M6)"],
            [
                ["SYN-D", "Complete · PLASMA 3/2", none],
                ["SYN-B", complete, partial],
                ["SYN-A", partial, none],
            ],
        ),
    ]:
        filters = {"q": "SYN-", "completeness": "missing"}
        if chosen:
            filters["visit"] = str(chosen.pk)
        page = client.get(report(dist.study, sort="-participant", **filters))
        assert [p.code for p in page.context["page_obj"]] == [row[0] for row in rows]
        assert download(client.get(page.context["export_url"])) == [
            ["Participant", *headings],
            *rows,
        ]
        record = OutputRecord.objects.get(kind="export", details__filters=filters)
        assert record.count == len(rows) and record.details["sort"] == "-participant"


def test_no_primaries_excludes_even_types_removed_from_the_plan(client, people, dist, world):
    manager, viewer = people["manager"], people["viewer"]
    baseline = {"code": "BASE", "name": "Baseline", "position": 1}
    serum = {world.serum.pk: 1}
    first = plan(manager, dist.study, world, **baseline, expected={**serum, world.plasma.pk: 1})
    month_six = plan(manager, dist.study, world, expected=serum)
    for code in ("SYN-C", "SYN-B", "SYN-A"):
        world.participant = Participant.objects.create(code=code, created_by=manager)
        consent_for(people, dist.study, dist.form, world.participant, decision="refused")
        if code == "SYN-B":
            register(manager, world, visit_id=first.pk, detail_revisions={"visit_id": 1})
        elif code == "SYN-C":
            register(
                manager,
                world,
                visit_id=month_six.pk,
                detail_revisions={"visit_id": 1},
                specimen_type_id=world.serum.pk,
            )
    plan(manager, dist.study, world, **baseline, visit_id=first.pk, expected=serum)

    client.force_login(viewer)
    for chosen, state, codes in [
        (None, "none", ["SYN-A", "SYN-B", "SYN-C"]),
        (None, "no_primaries", ["SYN-A"]),
        (first, "no_primaries", ["SYN-A", "SYN-C"]),
        (month_six, "no_primaries", ["SYN-A", "SYN-B"]),
    ]:
        filters = {"q": "SYN-", "completeness": state}
        if chosen:
            filters["visit"] = str(chosen.pk)
        url = report(dist.study, sort="participant", **filters)
        page = client.get(url)
        assert [p.code for p in page.context["page_obj"]] == codes
        assert page.context["primary_totals"][0][1] == (1 if chosen else 2)
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == codes
        record = OutputRecord.objects.get(kind="export", actor=viewer, details__filters=filters)
        assert record.details["sort"] == "participant" and record.count == len(codes)

    viewer.groups.clear()
    assert client.get(url).status_code == 403
    assert client.get(page.context["export_url"]).status_code == 403


def test_primaries_at_every_visit_include_types_outside_the_plan(client, people, dist, world):
    manager, viewer = people["manager"], people["viewer"]
    baseline = plan(manager, dist.study, world, code="BASE", name="Baseline", position=1)
    expected = {world.plasma.pk: 2, world.serum.pk: 1}
    month_six = plan(manager, dist.study, world, expected=expected)
    for code, first, second in [
        ("SYN-B", 2, [world.plasma]),
        ("SYN-C", 2, [world.plasma, world.plasma]),
        ("SYN-D", 3, []),
        ("SYN-E", 1, [world.serum]),
        ("SYN-F", 0, [world.plasma]),
        ("OTHER", 1, [world.plasma]),
    ]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        for visit, kinds in [(baseline, [world.plasma] * first), (month_six, second)]:
            for kind in kinds:
                register(
                    manager,
                    world,
                    visit_id=visit.pk,
                    detail_revisions={"visit_id": 1},
                    specimen_type_id=kind.pk,
                )
    plan(manager, dist.study, world, visit_id=month_six.pk, is_active=False)

    client.force_login(viewer)
    for chosen, codes in [
        (baseline, ["SYN-E", "SYN-D", "SYN-C", "SYN-B"]),
        (month_six, ["SYN-F", "SYN-E", "SYN-C", "SYN-B"]),
        (None, ["SYN-E", "SYN-C", "SYN-B"]),
    ]:
        filters = {"q": "SYN-", "completeness": "primaries_every_visit"}
        if chosen:
            filters["visit"] = str(chosen.pk)
        url = report(dist.study, sort="-participant", **filters)
        page = client.get(url)
        assert [p.code for p in page.context["page_obj"]] == codes
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == codes
        record = OutputRecord.objects.get(kind="export", actor=viewer, details__filters=filters)
        assert record.details["sort"] == "-participant" and record.count == len(codes)
        if chosen is None:
            assert rows[0][-1] == "Month 6 (M6) (retired)"
            assert rows[1][-1] == "None · PLASMA 0/2 · Outside current plan · SERUM 1"
            assert page.context["page_obj"][0].cells[-1]["status"] == "None"

    viewer.groups.clear()
    assert client.get(url).status_code == 403
    assert client.get(page.context["export_url"]).status_code == 403


@pytest.fixture
def three_visits(people, dist, world):
    manager = people["manager"]
    plasma = {world.plasma.pk: 1}
    baseline = plan(
        manager, dist.study, world, code="BASE", name="Baseline", position=1, expected=plasma
    )
    month_three = plan(manager, dist.study, world, code="M3", name="Month 3", expected=plasma)
    month_six = plan(manager, dist.study, world, position=3, expected={**plasma, world.serum.pk: 1})
    for code, visits in [
        ("SYN-A", []),
        ("SYN-B", [baseline] * 3),
        ("SYN-C", [baseline, month_three, month_six]),
        ("SYN-D", [baseline, month_six]),
        ("SYN-E", [baseline, month_three]),
        ("SYN-F", [month_six]),
        ("OTHER", [baseline, month_three]),
    ]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        consent_for(people, dist.study, dist.form, world.participant, decision="refused")
        for visit in visits:
            register(
                manager,
                world,
                visit_id=visit.pk,
                detail_revisions={"visit_id": 1},
                specimen_type_id=world.serum.pk if visit == month_six else world.plasma.pk,
            )
    plan(
        manager,
        dist.study,
        world,
        visit_id=month_six.pk,
        position=3,
        expected=plasma,
        is_active=False,
    )
    return baseline, month_three, month_six


def test_participant_totals_count_each_displayed_visit_once(client, people, dist, three_visits):
    client.force_login(people["viewer"])
    for filters, expected in [
        ({}, [(0, 0), (3, 1), (3, 3), (2, 2), (2, 2), (1, 1)]),
        ({"visit": three_visits[-1].pk}, [(0, 0), (0, 0), (1, 1), (1, 1), (0, 0), (1, 1)]),
        ({"completeness": "primaries_two_or_more_visits"}, [(3, 3), (2, 2), (2, 2)]),
    ]:
        page = client.get(report(dist.study, q="SYN-", **filters))
        assert [(p.primary_count, p.visit_count) for p in page.context["page_obj"]] == expected


def test_visit_count_sort_keeps_code_order_for_ties_in_report_and_csv(
    client, people, dist, three_visits
):
    viewer = people["viewer"]
    client.force_login(viewer)
    for selection, fewest, most in [
        ({}, ["A", "B", "F", "D", "E", "C"], ["C", "D", "E", "B", "F", "A"]),
        (
            {"visit": str(three_visits[-1].pk)},
            ["A", "B", "E", "C", "D", "F"],
            ["C", "D", "F", "A", "B", "E"],
        ),
    ]:
        filters = {"q": "SYN-", **selection}
        for sort, suffixes in [("visit_count", fewest), ("-visit_count", most)]:
            expected = [f"SYN-{suffix}" for suffix in suffixes]
            page = client.get(report(dist.study, sort=sort, **filters))
            assert [p.code for p in page.context["page_obj"]] == expected
            header, *rows = download(client.get(page.context["export_url"]))
            assert len(header) == 1 + len(page.context["visits"])
            assert [row[0] for row in rows] == expected
            record = OutputRecord.objects.get(
                kind="export", actor=viewer, details__filters=filters, details__sort=sort
            )
            assert record.count == len(expected)


def test_visit_count_sort_precedes_pagination(client, people, dist, three_visits):
    for i in range(1, 21):
        participant = Participant.objects.create(code=f"SYN-Z{i:02}", created_by=people["manager"])
        consent_for(people, dist.study, dist.form, participant, decision="refused")
    client.force_login(people["viewer"])
    for sort, number, index in [("visit_count", 2, -1), ("-visit_count", 1, 0)]:
        page = client.get(report(dist.study, q="SYN-", sort=sort, per_page=25, page=number))
        participants = page.context["page_obj"]
        assert len(participants) == (1 if number == 2 else 25)
        assert participants[0].code == "SYN-C"
        _, *rows = download(client.get(page.context["export_url"]))
        assert len(rows) == 26 and rows[index][0] == "SYN-C"

    zeros = client.get(report(dist.study, q="SYN-Z", sort="-visit_count"))
    assert [p.code for p in zeros.context["page_obj"]] == [f"SYN-Z{i:02}" for i in range(1, 21)]


@pytest.mark.parametrize(
    ("state", "matches"),
    [
        ("primaries_some_visits", ["SYN-F", "SYN-E", "SYN-D", "SYN-B"]),
        ("primaries_two_or_more_visits", ["SYN-E", "SYN-D", "SYN-C"]),
    ],
)
def test_primaries_count_distinct_displayed_visits(
    client, people, dist, three_visits, state, matches
):
    viewer = people["viewer"]
    client.force_login(viewer)
    for chosen in (*three_visits, None):
        filters = {"q": "SYN-", "completeness": state}
        if chosen:
            filters["visit"] = str(chosen.pk)
        codes = [] if chosen else matches
        url = report(dist.study, sort="-participant", **filters)
        page = client.get(url)
        assert page.context["filter_form"].is_valid()
        assert [p.code for p in page.context["page_obj"]] == codes
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == codes
        record = OutputRecord.objects.get(kind="export", actor=viewer, details__filters=filters)
        assert record.details["sort"] == "-participant" and record.count == len(codes)
        if chosen:
            assert rows[0][0] == "Participant" and len(rows[0]) == 2
        else:
            assert rows[0][-1] == "Month 6 (M6) (retired)"
            index = codes.index("SYN-D")
            assert rows[index + 1][-1] == "None · PLASMA 0/1 · Outside current plan · SERUM 1"
            assert page.context["page_obj"][index].cells[-1]["status"] == "None"

    viewer.groups.clear()
    assert client.get(url).status_code == 403
    assert client.get(page.context["export_url"]).status_code == 403


def test_complete_at_any_or_every_displayed_visit(client, people, dist, plasma_visits):
    baseline, month_six = plasma_visits
    client.force_login(people["viewer"])
    for chosen, any_visit, every_visit in [
        (None, ["SYN-B", "SYN-C", "SYN-D"], ["SYN-C"]),
        (baseline, ["SYN-B", "SYN-C", "SYN-D"], ["SYN-B", "SYN-C", "SYN-D"]),
        (month_six, ["SYN-C"], ["SYN-C"]),
    ]:
        for state, expected in [("complete", any_visit), ("all_complete", every_visit)]:
            filters = {"completeness": state}
            if chosen:
                filters["visit"] = str(chosen.pk)
            page = client.get(report(dist.study, **filters))
            assert [p.code for p in page.context["page_obj"]] == expected
            rows = download(client.get(page.context["export_url"]))
            assert [row[0] for row in rows[1:]] == expected
            record = OutputRecord.objects.get(kind="export", details__filters=filters)
            assert record.count == len(expected)


def test_above_expected_matches_each_type_at_displayed_visits(client, people, dist, world):
    manager = people["manager"]
    expected = {world.plasma.pk: 2, world.serum.pk: 1}
    baseline = plan(
        manager, dist.study, world, code="BASE", name="Baseline", position=1, expected=expected
    )
    month_six = plan(manager, dist.study, world, expected=expected)
    for code, first, second in [
        ("SYN-EXACT", (2, 1), (2, 1)),
        ("SYN-MIXED", (3, 0), (2, 1)),
        ("SYN-TWICE", (2, 2), (3, 1)),
    ]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        for visit, (plasma, serum) in [(baseline, first), (month_six, second)]:
            primaries = [
                register(
                    manager,
                    world,
                    visit_id=visit.pk,
                    detail_revisions={"visit_id": 1},
                    specimen_type_id=kind.pk,
                )
                for kind in [world.plasma] * plasma + [world.serum] * serum
            ]
            if code == "SYN-EXACT" and visit == baseline:
                derive(manager, primaries[0], [child(world, "0.5")], "0.5")

    client.force_login(people["viewer"])
    mixed = "Incomplete · PLASMA 3/2 · SERUM 0/1"
    exact = "Complete · PLASMA 2/2 · SERUM 1/1"
    extra_serum = "Complete · PLASMA 2/2 · SERUM 2/1"
    extra_plasma = "Complete · PLASMA 3/2 · SERUM 1/1"
    for chosen, headings, rows in [
        (
            None,
            ["Baseline (BASE)", "Month 6 (M6)"],
            [["SYN-MIXED", mixed, exact], ["SYN-TWICE", extra_serum, extra_plasma]],
        ),
        (baseline, ["Baseline (BASE)"], [["SYN-MIXED", mixed], ["SYN-TWICE", extra_serum]]),
        (month_six, ["Month 6 (M6)"], [["SYN-TWICE", extra_plasma]]),
    ]:
        filters = {"completeness": "above_expected"}
        if chosen:
            filters["visit"] = str(chosen.pk)
        page = client.get(report(dist.study, **filters))
        assert [p.code for p in page.context["page_obj"]] == [row[0] for row in rows]
        assert download(client.get(page.context["export_url"])) == [
            ["Participant", *headings],
            *rows,
        ]
        record = OutputRecord.objects.get(kind="export", details__filters=filters)
        assert record.count == len(rows)

    # After a plan revision, extra plasma no longer counts if only serum is expected.
    plan(
        manager,
        dist.study,
        world,
        visit_id=baseline.pk,
        code="BASE",
        name="Baseline",
        position=1,
        expected={world.serum.pk: 1},
    )
    page = client.get(report(dist.study, visit=baseline.pk, completeness="above_expected"))
    assert [p.code for p in page.context["page_obj"]] == ["SYN-TWICE"]
    both = client.get(report(dist.study, q="SYN-TWICE"))
    assert download(client.get(both.context["export_url"]))[1] == [
        "SYN-TWICE",
        "Complete · SERUM 2/1 · Outside current plan · PLASMA 2",
        extra_plasma,
    ]


def test_removed_types_keep_primary_counts_and_links_outside_the_plan(client, people, dist, world):
    manager = people["manager"]
    baseline = {"code": "BASE", "name": "Baseline", "position": 1}
    visit = plan(
        manager, dist.study, world, **baseline, expected={world.plasma.pk: 2, world.serum.pk: 1}
    )
    for code, plasma, serum in [("SYN-A", 2, 0), ("SYN-B", 3, 1), ("SYN-C", 0, 2)]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        primaries = [
            register(
                manager,
                world,
                visit_id=visit.pk,
                detail_revisions={"visit_id": 1},
                specimen_type_id=kind.pk,
            )
            for kind in [world.plasma] * plasma + [world.serum] * serum
        ]
        if code == "SYN-A":
            plasma_ids = {s.pk for s in primaries}
            derive(manager, primaries[0], [child(world, "0.5")], "0.5")
    plan(manager, dist.study, world, **baseline, visit_id=visit.pk, expected={world.serum.pk: 1})

    client.force_login(people["viewer"])
    filters = {"q": "SYN-", "visit": str(visit.pk)}
    page = client.get(report(dist.study, **filters))
    assert download(client.get(page.context["export_url"])) == [
        ["Participant", "Baseline (BASE)"],
        ["SYN-A", "None · SERUM 0/1 · Outside current plan · PLASMA 2"],
        ["SYN-B", "Complete · SERUM 1/1 · Outside current plan · PLASMA 3"],
        ["SYN-C", "Complete · SERUM 2/1"],
    ]
    record = OutputRecord.objects.get(kind="export")
    assert record.details["filters"] == filters and record.count == 3
    body = page.text.split("<tbody>")[1].split("</tbody>")[0]
    table = " ".join(strip_tags(body).split())
    assert table.count("Outside current plan") == 2
    assert "Outside current plan 2 Plasma PLASMA" in table
    assert "Outside current plan 3 Plasma PLASMA" in table
    links = re.findall(r'href="([^"]+\?participant=SYN-A[^"]+)"', page.text)
    assert len(links) == 2
    linked = client.get(unescape(links[1]))
    assert linked.context["filter_form"].is_valid()
    assert {s.pk for s in linked.context["page_obj"]} == plasma_ids
    above = client.get(report(dist.study, **filters, completeness="above_expected"))
    assert [p.code for p in above.context["page_obj"]] == ["SYN-C"]


def test_outside_plan_matches_each_participant_once_across_displayed_visits(
    client, people, dist, world
):
    manager = people["manager"]
    expected = {world.plasma.pk: 2, world.serum.pk: 1}
    baseline = {"code": "BASE", "name": "Baseline", "position": 1}
    first = plan(manager, dist.study, world, **baseline, expected=expected)
    second = plan(manager, dist.study, world, expected=expected)
    for code, start, month_six in [
        ("SYN-A", (2, 0), (2, 0)),
        ("SYN-B", (3, 1), (2, 1)),
        ("SYN-C", (0, 2), (2, 1)),
        ("SYN-D", (0, 1), (2, 0)),
    ]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        for visit, (plasma, serum) in [(first, start), (second, month_six)]:
            for kind in [world.plasma] * plasma + [world.serum] * serum:
                specimen = register(
                    manager,
                    world,
                    visit_id=visit.pk,
                    detail_revisions={"visit_id": 1},
                    specimen_type_id=kind.pk,
                )
                if code == "SYN-D" and visit == first:
                    # A plasma derivative alone must not put SYN-D outside the revised plan.
                    derive(manager, specimen, [child(world, "0.5")], "0.5", kind="derivative")

    plan(manager, dist.study, world, **baseline, visit_id=first.pk, expected={world.serum.pk: 1})
    plan(manager, dist.study, world, visit_id=second.pk, expected={world.plasma.pk: 2})
    client.force_login(people["viewer"])
    for chosen, headings, codes in [
        (first, ["Baseline (BASE)"], ["SYN-A", "SYN-B"]),
        (second, ["Month 6 (M6)"], ["SYN-B", "SYN-C"]),
        (None, ["Baseline (BASE)", "Month 6 (M6)"], ["SYN-A", "SYN-B", "SYN-C"]),
    ]:
        filters = {"completeness": "outside_plan"}
        if chosen:
            filters["visit"] = str(chosen.pk)
        page = client.get(report(dist.study, **filters))
        assert [p.code for p in page.context["page_obj"]] == codes
        rows = download(client.get(page.context["export_url"]))
        assert rows[0] == ["Participant", *headings]
        assert [row[0] for row in rows[1:]] == codes
        record = OutputRecord.objects.get(kind="export", details__filters=filters)
        assert record.count == len(codes)


@pytest.mark.parametrize("split", [False, True])
def test_plan_filters_compare_primary_counts_with_each_current_plan(
    client, people, dist, world, split
):
    manager = people["manager"]
    expected = {world.plasma.pk: 2, world.serum.pk: 1}
    baseline = plan(
        manager, dist.study, world, code="BASE", name="Baseline", position=1, expected=expected
    )
    month_six = plan(manager, dist.study, world, expected=expected)
    for code, first, second in [
        ("SYN-A", (1, 1), (2, 0)),
        ("SYN-B", (2, 1), (3, 0)),
        ("SYN-C", (2, 1), (2, 1)),
        ("SYN-D", (3, 0), (0, 0)),
        ("SYN-E", (2, 1), (2, 0)),
    ]:
        world.participant = Participant.objects.create(code=code, created_by=manager)
        for visit, (plasma, serum) in [(baseline, first), (month_six, second)]:
            primaries = [
                register(
                    manager,
                    world,
                    visit_id=visit.pk,
                    detail_revisions={"visit_id": 1},
                    specimen_type_id=kind.pk,
                )
                for kind in [world.plasma] * plasma + [world.serum] * serum
            ]
            if split and code == "SYN-E" and visit == baseline:
                derive(manager, primaries[0], [child(world, "0.5"), child(world, "0.5")], "1")

    plan(manager, dist.study, world, visit_id=month_six.pk, expected={world.plasma.pk: 2})
    client.force_login(people["viewer"])
    for chosen, state, codes in [
        (baseline, "exact", ["SYN-B", "SYN-C", "SYN-E"]),
        (baseline, "difference", ["SYN-A", "SYN-D"]),
        (month_six, "exact", ["SYN-A", "SYN-E"]),
        (month_six, "difference", ["SYN-B", "SYN-C", "SYN-D"]),
        (None, "exact", ["SYN-E"]),
        (None, "difference", ["SYN-A", "SYN-B", "SYN-C", "SYN-D"]),
    ]:
        filters = {"q": "SYN-", "completeness": state}
        if chosen:
            filters["visit"] = str(chosen.pk)
        page = client.get(report(dist.study, **filters))
        assert [p.code for p in page.context["page_obj"]] == codes
        rows = download(client.get(page.context["export_url"]))
        assert [row[0] for row in rows[1:]] == codes
        record = OutputRecord.objects.get(kind="export", details__filters=filters)
        assert record.count == len(codes)
        if chosen is None and state == "difference":
            assert rows[0] == ["Participant", "Baseline (BASE)", "Month 6 (M6)"]
            assert rows[3][2] == "Complete · PLASMA 2/2 · Outside current plan · SERUM 1"
            assert rows[4] == ["SYN-D", "Incomplete · PLASMA 3/2 · SERUM 0/1", "None · PLASMA 0/2"]


def test_consent_or_specimens_grouped_once_with_constant_queries(client, people, dist, world):
    manager = people["manager"]
    visit = plan(manager, dist.study, world, expected={world.plasma.pk: 1})
    plan(manager, dist.study, world, code="BASE", name="Baseline", position=1)
    for _ in range(2):
        register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
    client.force_login(manager)
    url = report(dist.study)
    client.get(url)  # warm shared page caches
    with CaptureQueriesContext(connection) as first:
        page = client.get(url)
    assert len(page.context["page_obj"]) == 1
    outsiders = Participant.objects.create(code="SYN-OTHER", created_by=manager)
    participants = Participant.objects.bulk_create(
        Participant(code=f"SYN-{i:02}", created_by=manager) for i in range(26)
    )
    for person in participants:
        services.record_consent(
            actor=manager,
            participant_id=person.pk,
            study_id=dist.study.pk,
            form_id=dist.form.pk,
            decision="refused",
            answers={},
            consented_on=dist.consent.current_record.consented_on,
            signer="participant",
            documentation="signed",
            source_reference="Synthetic file",
            restrictions="",
            expires_on=None,
            expected_revision=None,
            reason="Synthetic refusal",
        )
    with CaptureQueriesContext(connection) as many:
        page = client.get(url)
    assert len(many) == len(first)
    assert page.context["page_obj"].paginator.count == 27
    assert len(page.context["page_obj"]) == 25
    rows = download(client.get(page.context["export_url"]))
    assert rows[0] == ["Participant", "Baseline (BASE)", "Month 6 (M6)"]
    assert rows[1] == ["P-000123", "None · PLASMA 0/2", "Complete · PLASMA 2/1"]
    assert rows[-1][0] == "SYN-25" and len(rows) == 28
    assert outsiders.code not in str(rows)
    for params, count in [
        ({"completeness": "complete"}, 1),
        ({"completeness": "none"}, 27),
        ({"completeness": "none", "visit": visit.pk}, 26),
        ({"completeness": "missing", "visit": visit.pk}, 26),
        ({"completeness": "difference"}, 27),
        ({"completeness": "exact"}, 0),
        ({"q": "syn-2", "sort": "-participant"}, 6),
    ]:
        result = client.get(report(dist.study, **params))
        assert result.context["page_obj"].paginator.count == count
        if "sort" in params:
            assert download(client.get(result.context["export_url"]))[1][0] == "SYN-25"


def test_visit_membership_survives_an_ended_collection_link(client, people, dist, world):
    manager = people["manager"]
    visit = plan(manager, dist.study, world)
    client.force_login(manager)
    url = report(dist.study, q="SYN-")
    for code in ("SYN-VISIT", "SYN-COLLECTION"):
        world.participant = Participant.objects.create(code=code, created_by=manager)
        if code == "SYN-VISIT":
            register(manager, world, visit_id=visit.pk, detail_revisions={"visit_id": 1})
        else:
            register(manager, world)
    assert client.get(url).context["page_obj"].paginator.count == 2
    dist.study.refresh_from_db()
    services.end_collection_link(
        actor=manager,
        link_id=dist.study.collection_links.get().pk,
        expected_revision=dist.study.revision,
        reason="Synthetic study change",
    )
    assert [p.code for p in client.get(url).context["page_obj"]] == ["SYN-VISIT"]


def test_report_refuses_unauthorized_invalid_or_oversize_exports(
    client, people, dist, world, monkeypatch
):
    url = report(dist.study)
    export = reverse("distribution:study-visits-export", args=[dist.study.pk])
    for address in (url, export):
        assert client.get(address).status_code == 302
    client.force_login(people["nobody"])
    for address in (url, export):
        assert client.get(address).status_code == 403
        assert client.get(address, {"completeness": "missing"}).status_code == 403
        assert client.get(address, {"completeness": "all_complete"}).status_code == 403
        assert client.get(address, {"completeness": "above_expected"}).status_code == 403
        assert client.get(address, {"completeness": "outside_plan"}).status_code == 403
        assert client.get(address, {"completeness": "difference"}).status_code == 403
        assert client.get(address, {"completeness": "exact"}).status_code == 403
    client.force_login(people["technician"])
    assert "No visits to report" in client.get(url).text
    assert client.get(export).status_code == 400
    for state in (
        "all_complete",
        "exact",
        "primaries_every_visit",
        "primaries_some_visits",
        "primaries_two_or_more_visits",
    ):
        empty = client.get(url, {"completeness": state})
        assert "No visits to report" in empty.text and export not in empty.text
        assert client.get(export, {"completeness": state}).status_code == 400
    plan(people["manager"], dist.study, world, name="=Synthetic")
    for query in ({"visit": uuid4()}, {"completeness": ["invalid", "complete"]}, {"extra": "1"}):
        response = client.get(url, query)
        assert response.context["filter_form"].errors and not response.context["page_obj"]
        assert not response.context["export_url"]
        assert client.get(export, query).status_code == 400
    monkeypatch.setattr(governance_views, "EXPORT_CAP", 0)
    assert client.get(url).context["exceeded_export_limit"] == "0"
    assert client.get(export).status_code == 302
    assert not OutputRecord.objects.exists()
    assert download(client.get(export, {"q": "SYN-ABSENT"})) == [
        ["Participant", "'=Synthetic (M6)"]
    ]
