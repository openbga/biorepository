import logging
import re
from concurrent.futures import ThreadPoolExecutor
from itertools import count

import pytest
from django.db import connection, transaction
from django.test import Client
from django.urls import get_resolver, reverse
from django.utils import timezone

from specimens import exports, services
from specimens.list_forms import SpecimenFilter
from storage import services as storage
from storage.tests.conftest import new_item, place

from .conftest import (
    PASSWORD,
    ago,
    ask_disposal,
    catalogue,
    child,
    decide,
    derive,
    execute,
    fresh,
    hold,
    register,
    release,
    stored,
)
from .test_specimen_fields import define, supplied

pytestmark = pytest.mark.django_db


def issue(user):
    browser = Client()
    browser.force_login(user)
    response = browser.post(
        reverse("account_token_create"), {"name": "Test script", "days": 90, "password": PASSWORD}
    )
    return response.context["value"]


def test_viewer_reads_only_current_whitelisted_fields(people, world, client):
    tech, manager = people["technician"], people["manager"]
    parent = register(tech, world)
    (specimen,) = derive(tech, parent, [child(world, "0.123456", world.position("A1"))], "0.123456")
    release(manager, hold(tech, specimen, "disposal"), occurred_at=ago(140))
    hold(tech, specimen, "use", occurred_at=ago(130))
    kind = catalogue(manager, "identifier_kind", code="TUBE", name="Tube code")
    for value in ("OLD", "TUBE-007"):
        identifier = services.add_identifier(
            actor=tech,
            specimen_id=specimen.pk,
            expected_revision=fresh(specimen).revision,
            kind_id=kind.pk,
            value=value,
        )
        if value == "OLD":
            services.end_identifier(
                actor=manager,
                identifier_id=identifier.pk,
                expected_revision=fresh(specimen).revision,
                reason="Replacement",
            )
    value = issue(people["viewer"])
    response = client.get(
        f"/api/v1/specimens/{specimen.accession}/", HTTP_AUTHORIZATION=f"Bearer {value}"
    )
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"] and not response.cookies
    assert response.json() == {
        "specimen_id": specimen.accession,
        "parent_id": parent.accession,
        "type": "PLASMA",
        "container": "CRYOVIAL-2ML",
        "status": "available",
        "quantity": "0.123456",
        "unit": "mL",
        "storage": {
            "site": "EXAMPLE",
            "room": "CRYO",
            "unit": "VP-01",
            "nodes": ["T-01", "T-01-S1"],
            "box": "BOX-001",
            "position": "A1",
        },
        "holds": ["use"],
        "identifiers": [{"kind": "TUBE", "value": "TUBE-007"}],
    }
    assert world.participant.code not in response.content.decode()


def test_disposed_specimen_and_logged_calls_without_session_authority(people, world, caplog):
    user = people["technician"]
    specimen = stored(user, world)
    disposal = ask_disposal(user, specimen)
    decide(people["approver"], disposal)
    execute(user, disposal)
    url = reverse("api-specimen", args=[specimen.accession])
    value = issue(user)
    token = user.access_tokens.get()
    headers = {"Authorization": f"Bearer {value}"}
    client = Client(enforce_csrf_checks=True)
    client.force_login(people["admin"])
    client.cookies["csrftoken"] = "malformed"  # even a bad cookie must not be replaced
    caplog.set_level(logging.INFO, logger="vapor.request")

    def check(response, status, known=True):
        assert response.status_code == status
        assert not response.cookies and "Cookie" not in response.get("Vary", "")
        message = [r.getMessage() for r in caplog.records if r.name == "vapor.request"][-1]
        who = f"user_id={user.pk} token_id={token.pk}" if known else "user_id=- token_id=-"
        assert f"{who} records={int(status == 200)}" in message
        assert "route=api/v1/specimens/<str:accession>/" in message
        assert not any(s in message for s in (value, token.digest, specimen.accession))

    check(client.get(url, {"access_token": value}), 401, False)
    check(client.get(url, HTTP_AUTHORIZATION="Bearer unrelated"), 401, False)
    check(client.get(url, HTTP_AUTHORIZATION=f"Basic {value}"), 401, False)
    for method in (client.post, client.head, client.delete):
        refused = method(url, headers=headers)
        check(refused, 405)
        assert refused["Allow"] == "GET"
    assert fresh(token).last_used_at is None
    check(client.get("/api/v1/specimens/VP-99999999/", headers=headers), 404)
    response = client.get(url, headers=headers)
    check(response, 200)
    data = response.json()
    assert data["status"] == "disposed" and data["storage"] is data["parent_id"] is None
    assert fresh(token).last_used_at is not None
    user.groups.clear()
    check(client.get(url, headers=headers), 403)
    user.is_active = False
    user.save()
    check(client.get(url, headers=headers), 401)


def test_expiry_and_owner_revocation_take_effect_immediately(people, world, client):
    user = people["technician"]
    specimen = register(user, world)
    url = reverse("api-specimen", args=[specimen.accession])
    expired = issue(user)
    user.access_tokens.update(expires_at=timezone.now())
    assert client.get(url, HTTP_AUTHORIZATION=f"Bearer {expired}").status_code == 401
    value = issue(user)
    token = user.access_tokens.latest("created_at")
    assert client.get(url, HTTP_AUTHORIZATION=f"Bearer {value}").status_code == 200
    client.force_login(user)
    assert client.post(reverse("account_token_revoke", args=[token.pk]), {}).status_code == 302
    denied = client.get(url, HTTP_AUTHORIZATION=f"Bearer {value}")
    assert denied.status_code == 401 and denied["WWW-Authenticate"] == "Bearer"


def test_list_shares_register_selection_and_lookup_fields(people, world, client, caplog):
    tech, manager = people["technician"], people["manager"]
    field = define(manager, "ICE", "number", unit="min", decimal_places=6)
    a, b, _ = [
        register(tech, world, position=world.position(cell), field_values=[supplied(field, value)])
        for cell, value in [("A1", "0.000001"), ("A2", "1"), ("A3", "0")]
    ]
    register(tech, world, field_values=[supplied(field, "1")])  # not in this unit
    hold(tech, a, "use")
    params = {
        "storage_unit": world.unit.pk,
        "type": world.plasma.pk,
        "field_min_ICE": "0.000001",
        "status": "available",
        "sort": "-accession",
    }
    client.force_login(people["viewer"])
    register_page = client.get(reverse("specimens:specimen-list"), params).context["page_obj"]
    headers = {"Authorization": f"Bearer {issue(tech)}"}
    caplog.set_level(logging.INFO, logger="vapor.request")
    response = client.get("/api/v1/specimens/", params, headers=headers)
    assert response.status_code == 200
    assert "records=2" in caplog.messages[-1]
    data = response.json()
    assert data["count"] == register_page.paginator.count == 2 and data["next"] is None
    assert (
        [row["specimen_id"] for row in data["results"]]
        == [specimen.accession for specimen in register_page]
        == [b.accession, a.accession]
    )
    assert (
        data["results"][1]
        == client.get(reverse("api-specimen", args=[a.accession]), headers=headers).json()
    )
    assert data["results"][1]["holds"] == ["use"]
    empty = client.get("/api/v1/specimens/", {"placed": "no", "held": "yes"}, headers=headers)
    assert empty.json() == {"count": 0, "results": [], "next": None}
    assert "records=0" in caplog.messages[-1]


@pytest.mark.django_db(transaction=True)
def test_next_link_preserves_ties_filters_and_committed_registrations(
    people, world, client, monkeypatch
):
    numbers = count(999975)
    monkeypatch.setattr(services, "next_accession", lambda: f"VP-{next(numbers):06d}")
    tech = people["technician"]
    headers = {"Authorization": f"Bearer {issue(tech)}"}
    others = {"Authorization": f"Bearer {issue(tech)}"}
    tubes = [register(tech, world, quantity="1", visit_label="SYN-VISIT") for _ in range(27)]
    register(tech, world)
    params = {
        "participant": world.participant.code,
        "visit_label": "SYN-VISIT",
        "sort": "-quantity",
        "per_page": 25,
        "q": " " * 6500 + "VP-",  # valid request, too long if copied verbatim into a cursor
    }

    def first_page():
        try:
            return Client().get("/api/v1/specimens/", params, headers=headers)
        finally:
            connection.close()

    # An uncommitted registration already has a timestamp when the reader starts.
    with transaction.atomic(), ThreadPoolExecutor(max_workers=1) as reader:
        register(tech, world, quantity="0.25", visit_label="SYN-VISIT")
        response = reader.submit(first_page).result(timeout=15)
    first = response.json()
    assert first["count"] == 27 and len(first["results"]) == 25
    assert "SYN-VISIT" not in response.text and world.participant.code not in response.text
    url = first["next"]
    assert url.startswith("/api/v1/specimens/?cursor=")
    assert len(f"GET {url} HTTP/1.1") <= 8190
    assert client.get(url, headers=others).status_code == 400
    assert client.get(url + "&sort=type", headers=headers).status_code == 400
    for quantity in ("2", "0.5"):
        register(tech, world, quantity=quantity, visit_label="SYN-VISIT")
    second = client.get(url, headers=headers).json()
    assert second["count"] == 27 and second["next"] is None
    assert [r["specimen_id"] for r in first["results"] + second["results"]] == [
        s.accession for s in sorted(tubes, key=lambda s: s.pk)
    ]


def test_invalid_filters_fail_closed_without_echoing_values(people, world, client, monkeypatch):
    headers = {"Authorization": f"Bearer {issue(people['viewer'])}"}
    url = reverse("api-specimens")
    for params, field in [
        ({"participant": "P-UNKNOWN"}, "participant"),
        ({"status": ["available", "disposed"]}, "status"),
        ({"sort": "--status"}, "sort"),
        ({"event_from": "2026-01-02", "event_to": "2026-01-01"}, "event_to"),
        ({"per_page": 101}, "per_page"),
        ({"type": "PLASMA"}, "type"),
        ({"cursor": "unreadable"}, "cursor"),
        ({"field_MISSING": "1"}, "query"),
    ]:
        response = client.get(url, params, headers=headers)
        assert response.status_code == 400 and field in response.json()["fields"]
        assert "P-UNKNOWN" not in response.text
    register(people["technician"], world)
    monkeypatch.setattr(exports, "MAX_ROWS", 0)
    assert client.get(url, headers=headers).status_code == 400


def test_box_uses_only_box_codes_and_counts_every_position(people, world, client, caplog):
    tech, manager = people["technician"], people["manager"]
    storage.create_node(
        actor=manager,
        unit_id=world.unit.pk,
        parent_id=None,
        code=world.box.code,
        name="Matching tower",
        kind="tower",
        slot=2,
        child_slots=1,
        box_slots=0,
    )
    tube = stored(tech, world)
    cell = world.position("A2")
    storage.set_position_blocked(
        actor=manager,
        position_id=cell.pk,
        expected_revision=cell.revision,
        blocked=True,
        reason="Synthetic damage",
    )
    headers = {"Authorization": f"Bearer {issue(people['viewer'])}"}
    caplog.set_level(logging.INFO, logger="vapor.request")
    response = client.get("/api/v1/boxes/BOX-001/", headers=headers)
    assert response.status_code == 200 and "records=9" in caplog.messages[-1]
    assert "Synthetic damage" not in response.text
    data = response.json()
    assert data["path"] == {
        "site": "EXAMPLE",
        "room": "CRYO",
        "unit": "VP-01",
        "nodes": ["T-01", "T-01-S1"],
        "box": "BOX-001",
    }
    assert data["grid"] == {"rows": 3, "columns": 3}
    assert data["positions"] == [
        {
            "row": r,
            "column": c,
            "label": f"{letter}{c}",
            "state": {1: "occupied", 2: "blocked"}.get(c, "free") if r == 1 else "free",
            "specimen_id": tube.accession if (r, c) == (1, 1) else None,
        }
        for r, letter in enumerate("ABC", 1)
        for c in range(1, 4)
    ]
    assert client.get("/api/v1/boxes/T-01/", headers=headers).status_code == 404


def test_retired_boxes_and_unlinked_claims_never_offer_free_space(people, world, client):
    manager = people["manager"]
    headers = {"Authorization": f"Bearer {issue(manager)}"}
    place(manager, new_item(manager), world.position("A1"))
    response = client.get(reverse("api-box", args=[world.box.code]), headers=headers)
    first = response.json()["positions"][0]
    assert first["state"] == "occupied" and first["specimen_id"] is None
    storage.retire_storage(
        actor=manager,
        kind="box",
        object_id=world.box2.pk,
        expected_revision=world.box2.revision,
        reason="Synthetic replacement",
    )
    response = client.get(reverse("api-box", args=[world.box2.code]), headers=headers)
    assert response.status_code == 404


def test_description_covers_all_routes_and_register_filters(people, client, caplog):
    define(people["manager"], "LOT", "text")
    headers = {"Authorization": f"Bearer {issue(people['technician'])}"}
    caplog.set_level(logging.INFO, logger="vapor.request")
    response = client.get("/api/v1/openapi.json", headers=headers)
    assert response.status_code == 200 and "records=1" in caplog.messages[-1]
    schema = response.json()
    assert schema["openapi"].startswith("3.1.")
    assert schema["security"] == [{"bearer": []}]
    assert schema["components"]["securitySchemes"]["bearer"]["scheme"] == "bearer"
    routes = {
        "/" + re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", str(route.pattern))
        for route in get_resolver().url_patterns
        if str(route.pattern).startswith("api/")
    }
    assert set(schema["paths"]) == routes
    assert all(set(path) == {"get"} for path in schema["paths"].values())
    params = schema["paths"]["/api/v1/specimens/"]["get"]["parameters"]
    assert {p["name"] for p in params} == SpecimenFilter().fields.keys() | {"cursor"}
    assert "field_text_LOT" in response.text and "Synthetic LOT" not in response.text


def test_new_routes_are_get_only_log_refusals_and_ignore_sessions(people, world, caplog):
    client = Client(enforce_csrf_checks=True)
    client.force_login(people["admin"])
    user = people["viewer"]
    headers = {"Authorization": f"Bearer {issue(user)}"}
    token = user.access_tokens.get()
    user.groups.clear()
    caplog.set_level(logging.INFO, logger="vapor.request")
    for path in ("/api/v1/specimens/", "/api/v1/boxes/BOX-001/", "/api/v1/openapi.json"):
        assert client.get(path).status_code == 401
        assert client.post(path, headers=headers).status_code == 405
        response = client.get(path, headers=headers)
        assert response.status_code == 403 and not response.cookies
        assert "no-store" in response["Cache-Control"]
        assert f"user_id={user.pk} token_id={token.pk} records=0" in next(
            r.getMessage() for r in reversed(caplog.records) if r.name == "vapor.request"
        )
