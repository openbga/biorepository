import csv
import hashlib
import io
import random
import threading
import time
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, close_old_connections, connection, transaction
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.models import AuditEvent
from quality import location_check_services as services
from quality.models import LocationCheck, LocationCheckFinalization
from specimens.models import Specimen
from specimens.tests.conftest import (
    ask_disposal,
    check_in,
    check_out,
    decide,
    execute,
    fresh,
    move_box,
    place,
    register,
    stored,
)
from storage import services as storage

pytestmark = pytest.mark.django_db

REASON = "Quarterly synthetic location check"


@pytest.fixture
def second_unit(people, world):
    """A second storage unit (MF-02) with one 3 x 3 box, BOX-101."""
    m = people["manager"]
    unit = storage.create_unit(
        actor=m,
        room_id=world.unit.room_id,
        code="MF-02",
        name="Freezer MF-02",
        storage_class_id=world.unit.storage_class_id,
        technology="mechanical",
        nominal_temperature=Decimal("-80.00"),
    )
    shelf = storage.create_node(
        actor=m,
        unit_id=unit.pk,
        parent_id=None,
        code="MF-02-S1",
        name="Shelf 1",
        kind="shelf",
        slot=1,
        child_slots=0,
        box_slots=1,
    )
    box = storage.create_box(
        actor=m,
        node_id=shelf.pk,
        code="BOX-101",
        name="Box 101",
        slot=1,
        container_type_id=world.box.container_type_id,
    )
    unit.box = box
    return unit


def position(box, label):
    return box.positions.get(label=label)


def create(people, actor="manager", **kwargs):
    kwargs.setdefault("requested", 1)
    return services.create_location_check(actor=people[actor], reason=REASON, **kwargs)


def drawn(check):
    return {row["specimen_id"] for row in check.specimens}


def test_draw_uses_only_specimens_currently_stored_in_scope(people, world, second_unit):
    tech = people["technician"]
    in_box1 = stored(tech, world, "A1")
    in_box2 = register(tech, world)
    place(tech, in_box2, world.box2.positions.get(label="A1"))
    other_unit = register(tech, world)
    place(tech, other_unit, position(second_unit.box, "A1"))
    checked_out = stored(tech, world, "A2")
    check_out(tech, checked_out, tech)
    disposed = stored(tech, world, "A3")
    disposal = ask_disposal(tech, disposed)
    decide(people["approver"], disposal)
    execute(tech, disposal)
    register(tech, world)  # registered, never stored
    old = stored(tech, world, "B1")
    Specimen.objects.filter(pk=old.pk).update(registered_at=timezone.now() - timedelta(days=30))

    whole = create(people, requested=4, rng=random.Random(1))
    assert whole.pool_size == 4
    assert drawn(whole) == {str(s.pk) for s in (in_box1, in_box2, other_unit, old)}
    assert whole.scope == {"units": [], "registered_from": None, "registered_from_at": None}

    scoped = create(
        people,
        requested=2,
        unit_ids=[world.unit.pk],
        registered_from=timezone.localdate() - timedelta(days=1),
        rng=random.Random(1),
    )
    assert scoped.pool_size == 2
    assert drawn(scoped) == {str(in_box1.pk), str(in_box2.pk)}
    assert scoped.scope["units"] == [
        {"id": str(world.unit.pk), "code": "VP-01", "name": "Tank VP-01"}
    ]
    assert scoped.scope["registered_from"] == str(timezone.localdate() - timedelta(days=1))

    both = create(people, requested=4, unit_ids=[world.unit.pk, second_unit.pk])
    assert drawn(both) == {str(s.pk) for s in (in_box1, in_box2, other_unit, old)}
    assert [u["code"] for u in both.scope["units"]] == ["MF-02", "VP-01"]


def test_draw_is_reproducible_with_a_fixed_rng_and_records_the_pool(people, world):
    specimens = [stored(people["technician"], world, label) for label in ("A1", "A2", "A3", "B1")]
    pool = sorted(s.pk for s in specimens)
    check = create(people, requested=2, rng=random.Random(42))
    expected = random.Random(42).sample(pool, 2)
    assert drawn(check) == {str(pk) for pk in expected}
    assert check.pool_size == 4
    assert check.pool_digest == hashlib.sha256("\n".join(map(str, pool)).encode()).hexdigest()
    assert check.method == services.METHOD
    again = create(people, requested=2, rng=random.Random(42))
    assert drawn(again) == drawn(check)
    event = AuditEvent.objects.get(action="quality.location_check_created", object_id=check.pk)
    assert event.after["pool_size"] == 4
    assert event.after["pool_digest"] == check.pool_digest
    assert sorted(event.after["specimens"]) == sorted(
        s.accession for s in specimens if s.pk in expected
    )
    assert event.actor == people["manager"]
    assert event.reason == REASON


def test_default_draw_uses_the_system_random_source(people, world):
    stored(people["technician"], world, "A1")
    with patch.object(
        services._SYSTEM_RANDOM, "sample", wraps=services._SYSTEM_RANDOM.sample
    ) as spy:
        create(people)
    spy.assert_called_once()
    assert isinstance(services._SYSTEM_RANDOM, random.SystemRandom)


def test_frozen_locations_sorted_and_unchanged_after_movement(people, world):
    tech = people["technician"]
    b = stored(tech, world, "B2")
    a = stored(tech, world, "A1")
    later = register(tech, world)
    place(tech, later, world.box2.positions.get(label="A1"))
    check = create(people, requested=3)
    assert [row["accession"] for row in check.specimens] == [
        a.accession,
        b.accession,
        later.accession,
    ]
    first = check.specimens[0]
    assert first["location"]["display"] == "VP-01 / T-01 / T-01-S1 / BOX-001 / A1"
    assert first["box_code"] == "BOX-001" and first["position_label"] == "A1"
    assert first["occupancy_revision"] == fresh(a).occupancy.revision
    frozen = list(check.specimens)

    check_out(tech, a, tech)
    check_in(tech, a, world.position("C3"))
    move_box(people["manager"], world.box2, world.shelf2)

    check = services.get_location_check(actor=people["viewer"], check_id=check.pk)
    assert check.specimens == frozen
    assert check.specimens[0]["location"]["display"].endswith("BOX-001 / A1")


@pytest.mark.parametrize("value", [0, 201, -1, True, "5", 2.0, None])
def test_requested_count_bounds(people, world, value):
    stored(people["technician"], world, "A1")
    with pytest.raises(ValidationError) as caught:
        create(people, requested=value)
    assert "requested" in caught.value.message_dict
    assert not LocationCheck.objects.exists()


def test_count_bounds_accept_one_to_two_hundred(people, world):
    assert services._count(1) == 1
    assert services._count(200) == 200
    with pytest.raises(IntegrityError), transaction.atomic():
        LocationCheck.objects.create(
            requested=201,
            pool_size=300,
            pool_digest="0" * 64,
            method=services.METHOD,
            scope={},
            specimens=[],
            created_by=people["manager"],
            reason=REASON,
        )


def test_empty_or_too_small_pool_is_refused_with_the_count(people, world, second_unit):
    with pytest.raises(ValidationError, match="No specimens are stored in this scope"):
        create(people)
    stored(people["technician"], world, "A1")
    stored(people["technician"], world, "A2")
    with pytest.raises(ValidationError, match="Only 2 specimens are stored in this scope"):
        create(people, requested=3)
    with pytest.raises(ValidationError, match="No specimens are stored"):
        create(people, unit_ids=[second_unit.pk])
    assert not LocationCheck.objects.exists()
    assert not AuditEvent.objects.filter(action="quality.location_check_created").exists()


def test_scope_must_name_existing_active_units(people, world, second_unit):
    stored(people["technician"], world, "A1")
    with pytest.raises(ValidationError, match="exist"):
        create(people, unit_ids=["not-a-unit"])
    from storage.models import StorageUnit

    StorageUnit.objects.filter(pk=second_unit.pk).update(
        is_active=False,
        retired_at=timezone.now(),
        retired_by=people["manager"],
        retirement_reason="Synthetic retirement",
    )
    with pytest.raises(ValidationError, match="active"):
        create(people, unit_ids=[second_unit.pk])
    with pytest.raises(ValidationError, match="date"):
        create(people, registered_from=timezone.now())


@pytest.mark.parametrize("table", ["check", "finalization"])
def test_draw_and_cancellation_cannot_be_edited_or_deleted(people, world, table):
    stored(people["technician"], world, "A1")
    check = create(people)
    services.cancel_location_check(
        actor=people["technician"], check_id=check.pk, reason="Wrong day"
    )
    obj = check if table == "check" else LocationCheckFinalization.objects.get(location_check=check)
    with pytest.raises(DatabaseError), transaction.atomic():
        type(obj).objects.filter(pk=obj.pk).update(reason="Changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        type(obj).objects.filter(pk=obj.pk).delete()
    if table == "check":
        with pytest.raises(DatabaseError), transaction.atomic():
            LocationCheck.objects.filter(pk=check.pk).update(specimens=[])
    with pytest.raises(NoReverseMatch):
        reverse("quality:location-check-edit", args=[check.pk])


def test_cancel_needs_a_reason_and_keeps_the_draw(people, world):
    stored(people["technician"], world, "A1")
    check = create(people)
    frozen = list(check.specimens)
    with pytest.raises(ValidationError):
        services.cancel_location_check(actor=people["technician"], check_id=check.pk, reason="  ")
    assert not LocationCheckFinalization.objects.exists()
    services.cancel_location_check(
        actor=people["technician"], check_id=check.pk, reason="Started on the wrong freezer"
    )
    check = services.get_location_check(actor=people["viewer"], check_id=check.pk)
    assert check.status == "cancelled"
    assert check.specimens == frozen
    assert check.finalization.results == [] and check.finalization.counts == {}
    with pytest.raises(ValidationError, match="already finalized"):
        services.cancel_location_check(actor=people["manager"], check_id=check.pk, reason="Again")
    assert LocationCheckFinalization.objects.count() == 1
    assert AuditEvent.objects.filter(action="quality.location_check_cancelled").count() == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        LocationCheckFinalization.objects.create(
            location_check=create(people),
            outcome="cancelled",
            actor=people["manager"],
            reason="Results on a cancellation",
            counts={"found": 1},
        )


def test_audit_event_failure_rolls_back(people, world):
    stored(people["technician"], world, "A1")
    with patch("quality.location_check_services.record_event", side_effect=RuntimeError("x")):
        with pytest.raises(RuntimeError):
            create(people)
    assert not LocationCheck.objects.exists()
    check = create(people)
    with patch("quality.location_check_services.record_event", side_effect=RuntimeError("x")):
        with pytest.raises(RuntimeError):
            services.cancel_location_check(actor=people["manager"], check_id=check.pk, reason="R")
    assert not LocationCheckFinalization.objects.exists()


@pytest.mark.parametrize("action", ["create", "cancel", "read", "list", "units"])
@pytest.mark.parametrize("role", ["nobody", "bare_superuser", "viewer"])
def test_roles_enforced_by_the_services(people, world, action, role):
    actor = people["nobody"] if role == "bare_superuser" else people[role]
    if role == "bare_superuser":
        actor.is_superuser = True
        actor.save()
    if role == "viewer" and action in {"read", "list"}:
        assert services.location_checks(actor=actor).count() == 0
        return
    with pytest.raises(PermissionDenied):
        if action == "create":
            services.create_location_check(actor=actor, requested=1, reason="Test")
        elif action == "cancel":
            services.cancel_location_check(actor=actor, check_id=999999, reason="Test")
        elif action == "read":
            services.get_location_check(actor=actor, check_id=999999)
        elif action == "list":
            services.location_checks(actor=actor)
        else:
            services.scope_units(actor=actor)


def test_pages_enforce_roles(client, people, world):
    stored(people["technician"], world, "A1")
    check = create(people)
    reads = [
        reverse("quality:location-check-list"),
        reverse("quality:location-check-export"),
        reverse("quality:location-check-detail", args=[check.pk]),
    ]
    writes = [
        reverse("quality:location-check-create"),
        reverse("quality:location-check-cancel", args=[check.pk]),
    ]
    client.force_login(people["viewer"])
    for url in reads:
        assert client.get(url).status_code == 200, url
    for url in writes:
        assert client.get(url).status_code == 403, url
        assert client.post(url, {"requested": 1, "reason": "Viewer try"}).status_code == 403, url
    assert LocationCheck.objects.count() == 1
    assert not LocationCheckFinalization.objects.exists()
    detail = client.get(reads[2]).content.decode()
    assert writes[1] not in detail
    assert reverse("quality:location-check-pdf", args=[check.pk]) in detail
    client.force_login(people["nobody"])
    for url in [*reads, reverse("quality:location-check-pdf", args=[check.pk]), *writes]:
        assert client.get(url).status_code == 403, url
    client.force_login(people["technician"])
    assert client.get(reverse("quality:location-check-detail", args=[999999])).status_code == 404


def test_create_page_draws_from_two_units_and_keeps_input_on_errors(
    client, people, world, second_unit
):
    tech = people["technician"]
    for label in ("A1", "A2", "A3"):
        stored(tech, world, label)
    other = register(tech, world)
    place(tech, other, position(second_unit.box, "A1"))
    client.force_login(people["manager"])
    url = reverse("quality:location-check-create")
    assert client.get(url).status_code == 200
    data = {
        "requested": "5",
        "units": [str(world.unit.pk), str(second_unit.pk)],
        "reason": "Synthetic check of two units",
    }
    response = client.post(url, data)
    assert response.status_code == 200
    assert "Only 4 specimens are stored in this scope" in response.content.decode()
    assert 'value="Synthetic check of two units"' in response.content.decode() or (
        "Synthetic check of two units" in response.content.decode()
    )
    assert response.context["form"]["requested"].value() == "5"
    response = client.post(url, {**data, "requested": "201"})
    assert response.status_code == 200 and response.context["form"].errors["requested"]
    response = client.post(url, {**data, "requested": "4"})
    check = LocationCheck.objects.get()
    assert response.status_code == 302
    assert response["Location"] == reverse("quality:location-check-detail", args=[check.pk])
    assert check.requested == 4 and check.pool_size == 4
    page = client.get(response["Location"]).content.decode()
    for row in check.specimens:
        assert row["accession"] in page
        assert row["location"]["display"] in page
    assert "MF-02, VP-01" in page


def test_cancel_page_requires_reason_and_blocks_once_finalized(client, people, world):
    stored(people["technician"], world, "A1")
    check = create(people)
    client.force_login(people["technician"])
    url = reverse("quality:location-check-cancel", args=[check.pk])
    response = client.post(url, {"reason": ""})
    assert response.status_code == 200 and response.context["form"].errors["reason"]
    response = client.post(url, {"reason": "Freezer under maintenance"})
    assert response.status_code == 302
    response = client.post(url, {"reason": "Again"})
    assert response.status_code == 200
    assert response.context["blocked"]
    assert LocationCheckFinalization.objects.count() == 1


def test_register_search_filter_sort_and_export(client, people, world, second_unit):
    tech = people["technician"]
    a = stored(tech, world, "A1")
    other = register(tech, world)
    place(tech, other, position(second_unit.box, "A1"))
    first = create(people, unit_ids=[world.unit.pk])
    second = create(people, unit_ids=[second_unit.pk])
    services.cancel_location_check(actor=tech, check_id=second.pk, reason="Wrong unit")
    client.force_login(people["viewer"])
    url = reverse("quality:location-check-list")

    def found(**params):
        return list(client.get(url, params).context["page_obj"])

    assert found(q=first.number) == [first]
    assert found(q=a.accession.lower()) == [first]
    assert found(q="mf-02") == [second]
    assert found(status="open") == [first]
    assert found(status="cancelled") == [second]
    assert found(sort="created") == [first, second]
    assert client.get(url, {"status": "completed"}).context["filter_form"].errors
    response = client.get(reverse("quality:location-check-export"), {"sort": "created"})
    assert response.status_code == 200
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[0] == [
        "Check",
        "Status",
        "Specimens",
        "Pool",
        "Storage units",
        "Registered on or after",
        "Created",
        "Created by",
        "Reason",
    ]
    assert [r[:5] for r in rows[1:]] == [
        [first.number, "Open", "1", "1", "VP-01"],
        [second.number, "Cancelled", "1", "1", "MF-02"],
    ]
    event = AuditEvent.objects.get(action="quality.location_checks_exported")
    assert event.actor == people["viewer"] and event.after["rows"] == 2
    bad = client.get(reverse("quality:location-check-export"), {"unknown": "1"})
    assert bad.status_code in {302, 400}


def test_check_list_pdf_is_audited_for_viewers(client, people, world):
    from specimens.tests.test_outputs import weasyprint_or_skip

    weasyprint_or_skip()
    stored(people["technician"], world, "A1")
    check = create(people)
    client.force_login(people["viewer"])
    response = client.get(reverse("quality:location-check-pdf", args=[check.pk]))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    event = AuditEvent.objects.get(action="quality.location_check_list_printed")
    assert event.actor == people["viewer"] and event.object_id == str(check.pk)


def test_pdf_template_lists_the_frozen_sample_in_location_order(people, world):
    from django.template.loader import render_to_string

    tech = people["technician"]
    b = stored(tech, world, "B2")
    a = stored(tech, world, "A1")
    check = create(people, requested=2)
    check_out(tech, a, tech)
    html = render_to_string(
        "quality/pdf/location_check.html",
        {"check": services.get_location_check(actor=tech, check_id=check.pk), "units": "All"},
    )
    assert html.index(a.accession) < html.index(b.accession)
    assert "BOX-001 / A1" in html


@pytest.mark.django_db(transaction=True)
def test_creation_waits_for_the_storage_gate(people, world):
    """A draw serializes with storage changes: a placement holding the gate is seen."""
    tech = people["technician"]
    stored(tech, world, "A1")
    waiting = register(tech, world)
    holding = threading.Event()
    result = {}

    def place_while_holding_gate():
        close_old_connections()
        try:
            with storage.operation():
                storage.lock_gate()
                holding.set()
                time.sleep(0.5)
                place(tech, waiting, world.position("A2"))
        finally:
            connection.close()

    def draw():
        close_old_connections()
        try:
            holding.wait(timeout=10)
            try:
                check = create(people, requested=2)
            except ValidationError as exc:
                result["error"] = exc.messages
            else:
                result["pool"] = check.pool_size
        finally:
            connection.close()

    threads = [threading.Thread(target=place_while_holding_gate), threading.Thread(target=draw)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert result == {"pool": 2}
