import logging

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from specimens import services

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
