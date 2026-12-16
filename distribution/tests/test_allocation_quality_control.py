"""Allocation candidates show each specimen's latest quality control results beside the stock
already shown (product.md § 8.4 "Where it shows"). Results are shown, never a gate: eligibility,
allocation and remaining stock are the same with or without them, and the candidate list reads
them in a constant number of queries. All data is synthetic."""

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from distribution.models import Allocation
from quality import qc_services

from .conftest import approved_request, fresh
from .helpers import hold_manually

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def without_page_help(monkeypatch):
    monkeypatch.setattr("core.context_processors.documentation_for_request", lambda request: {})


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def hemolysis(people):
    return qc_services.save_test(
        actor=people["manager"],
        values={
            "code": "HEMOLYSIS",
            "name": "Hemolysis grade",
            "kind": "choice",
            "choices": "None visible\nSlight",
        },
    )


def concentration(people):
    return qc_services.save_test(
        actor=people["manager"],
        values={
            "code": "PROT-CONC",
            "name": "Protein concentration",
            "kind": "numeric",
            "unit": "mg/mL",
            "decimal_places": 1,
        },
    )


def record(people, specimen, test, minutes_ago=30, **values):
    return qc_services.record_result(
        actor=people["technician"],
        specimen_id=specimen.pk,
        test_id=test.pk,
        values={
            "measured_at": timezone.now() - timedelta(minutes=minutes_ago),
            "performed_by": people["technician"],
            **values,
        },
    )


def allocate_page(client, people, request, **params):
    client.force_login(people["manager"])
    item = request.items.get()
    response = client.get(reverse("distribution:allocate", args=[request.pk, item.pk]), params)
    assert response.status_code == 200
    return response


def rows(html):
    """{accession: the candidate row's HTML}."""
    found = {}
    for row in re.findall(r"<tr[^>]*>.*?</tr>", html, flags=re.S):
        match = re.search(r'class="vr-id" href="/specimens/[^"]+">([^<]+)</a>', row)
        if match:
            found[match.group(1)] = row
    return found


def candidate_facts(response):
    """What allocation decides on, per candidate: blockers, remaining stock, amount."""
    return {
        c["specimen"].accession: (
            tuple(b.code for b in c["blockers"]),
            c["remaining"],
            c["specimen"].quantity_on_hand,
            c["below_minimum"],
        )
        for c in response.context["candidates"]
    }


def test_candidates_show_their_latest_results_and_nothing_else_changes(client, people, dist, world):
    request = approved_request(people, dist, world)
    eligible, held, plain = dist.specimens
    hold_manually(people["manager"], held)
    before = candidate_facts(allocate_page(client, people, request))
    grade, protein = hemolysis(people), concentration(people)
    record(people, eligible, grade, choice="Slight", minutes_ago=60)
    record(people, eligible, grade, choice="None visible", minutes_ago=10)  # the latest
    record(people, eligible, protein, value="61.5")
    withdrawn = record(people, held, protein, value="70.0")
    qc_services.withdraw_result(
        actor=people["manager"],
        result_id=withdrawn.pk,
        expected_revision=withdrawn.revision,
        reason="Recorded on the wrong tube",
    )
    record(people, held, grade, choice="Slight")

    response = allocate_page(client, people, request)
    html = response.content.decode()
    assert "Latest quality control" in html
    shown = rows(html)
    assert "None visible" in shown[eligible.accession]
    assert "61.5 mg/mL" in shown[eligible.accession]
    # A number stays on one line with its unit; a listed value is words and may wrap.
    assert '<span class="vr-id vr-nowrap">61.5 mg/mL</span>' in shown[eligible.accession]
    assert '<span class="vr-id text-wrap">None visible</span>' in shown[eligible.accession]
    assert "Slight" not in shown[eligible.accession]  # an earlier measurement, not the latest
    assert "Slight" in shown[held.accession]
    assert "70.0" not in shown[held.accession]  # withdrawn
    assert "None recorded" in shown[plain.accession]
    # Shown, not a gate: blockers, remaining stock and amounts are what they were.
    assert candidate_facts(response) == before
    assert before[held.accession][0] and not before[eligible.accession][0]

    # The candidate with results is allocated as before; the held one is still refused.
    item = request.items.get()
    response = client.post(
        reverse("distribution:allocate", args=[request.pk, item.pk]),
        {
            "specimen": [f"{eligible.pk}:{fresh(eligible).revision}"],
            "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M:%S.%f"),
            "reason": "Allocated for the request",
            "expected_revision": fresh(request).revision,
        },
    )
    assert response.status_code == 302
    assert list(Allocation.objects.values_list("specimen_id", flat=True)) == [eligible.pk]


def test_the_candidate_list_reads_results_in_a_constant_number_of_queries(
    client, people, dist, world
):
    request = approved_request(people, dist, world)
    grade, protein = hemolysis(people), concentration(people)
    record(people, dist.specimens[0], grade, choice="Slight")
    allocate_page(client, people, request)  # warm caches (sessions, content types)
    with CaptureQueriesContext(connection) as few:
        allocate_page(client, people, request)
    for index, specimen in enumerate(dist.specimens):
        for minutes in (50, 40):
            record(people, specimen, grade, choice="None visible", minutes_ago=minutes)
            record(people, specimen, protein, value=f"{60 + index}.{minutes // 10}")
    with CaptureQueriesContext(connection) as many:
        html = allocate_page(client, people, request).content.decode()
    assert html.count("mg/mL") == len(dist.specimens)
    assert len(many.captured_queries) == len(few.captured_queries)
    # Nor with the number of candidates: one listed candidate costs what three do.
    with CaptureQueriesContext(connection) as one:
        html = allocate_page(client, people, request, q=dist.specimens[0].accession)
    assert html.content.decode().count("mg/mL") == 1
    assert len(one.captured_queries) == len(many.captured_queries)


def test_viewers_and_technicians_cannot_open_or_post_an_allocation(client, people, dist, world):
    request = approved_request(people, dist, world)
    record(people, dist.specimens[0], hemolysis(people), choice="Slight")
    item = request.items.get()
    address = reverse("distribution:allocate", args=[request.pk, item.pk])
    specimen = dist.specimens[0]
    for role in ("viewer", "technician"):
        client.force_login(people[role])
        assert client.get(address).status_code == 403
        response = client.post(
            address,
            {
                "specimen": [f"{specimen.pk}:{fresh(specimen).revision}"],
                "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M:%S.%f"),
                "reason": "Allocated for the request",
                "expected_revision": fresh(request).revision,
            },
        )
        assert response.status_code == 403
    assert not Allocation.objects.exists()


def test_collection_details_do_not_change_eligibility_or_stock(client, people, dist, world):
    from specimens import services
    from specimens.seed import seed_detail_catalogues

    request = approved_request(people, dist, world)
    actor = people["manager"]
    hold_manually(actor, dist.specimens[1])
    before = candidate_facts(allocate_page(client, people, request))
    entries = seed_detail_catalogues(actor=actor)
    for specimen in dist.specimens:
        services.correct_specimen(
            actor=actor,
            specimen_id=specimen.pk,
            expected_revision=fresh(specimen).revision,
            values=services.CorrectionValues(
                fields=frozenset(
                    {
                        "collection_method",
                        "additive",
                        "processing_method",
                        "procedure_reference",
                        "visit_label",
                    }
                ),
                collection_method_id=entries["VENOUS"],
                additive_id=entries["EDTA"],
                processing_method_id=entries["SYN-A"],
                procedure_reference="SYN-PROC v2",
                visit_label="Month 6",
            ),
            reason="Synthetic details",
        )
    with CaptureQueriesContext(connection) as one:
        allocate_page(client, people, request, q=dist.specimens[0].accession)
    with CaptureQueriesContext(connection) as many:
        page = allocate_page(client, people, request)
    assert len(one) == len(many)
    assert candidate_facts(page) == before
    shown = rows(page.text)
    for specimen in dist.specimens:
        assert all(
            v in shown[specimen.accession]
            for v in ("VENOUS", "EDTA", "SYN-A", "SYN-PROC v2", "Month 6")
        )
