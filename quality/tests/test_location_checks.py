import csv
import hashlib
import io
import random
import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, close_old_connections, connection, transaction
from django.test import override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.models import AuditEvent
from quality import location_check_services as services
from quality import seed as quality_seed
from quality.models import LocationCheck, LocationCheckFinalization
from specimens.models import Specimen
from specimens.tests.conftest import (
    ask_disposal,
    check_in,
    check_out,
    decide,
    execute,
    fresh,
    gate_revision,
    hold,
    move_box,
    place,
    register,
    stored,
)
from storage import services as storage

pytestmark = pytest.mark.django_db

REASON = "Quarterly synthetic location check"
HISTORY_REFUSED = "Historical records cannot be updated or deleted"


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
    held = stored(tech, world, "B2")  # a hold limits use, not where the specimen is
    hold(people["manager"], held)

    whole = create(people, requested=5, rng=random.Random(1))
    assert whole.pool_size == 5
    assert drawn(whole) == {str(s.pk) for s in (in_box1, in_box2, other_unit, old, held)}
    assert whole.scope == {"units": [], "registered_from": None, "registered_from_at": None}

    scoped = create(
        people,
        requested=3,
        unit_ids=[world.unit.pk],
        registered_from=timezone.localdate() - timedelta(days=1),
        rng=random.Random(1),
    )
    assert scoped.pool_size == 3
    assert drawn(scoped) == {str(in_box1.pk), str(in_box2.pk), str(held.pk)}
    assert scoped.scope["units"] == [
        {"id": str(world.unit.pk), "code": "VP-01", "name": "Tank VP-01"}
    ]
    assert scoped.scope["registered_from"] == str(timezone.localdate() - timedelta(days=1))

    both = create(people, requested=5, unit_ids=[world.unit.pk, second_unit.pk])
    assert drawn(both) == {str(s.pk) for s in (in_box1, in_box2, other_unit, old, held)}
    assert [u["code"] for u in both.scope["units"]] == ["MF-02", "VP-01"]


@override_settings(TIME_ZONE="America/New_York")
def test_registration_date_starts_at_repository_local_midnight_inclusive(people, world):
    """registered_from covers the whole local day: from 00:00 in the repository time zone.

    The zone is pinned: the UTC-midnight row is out of scope only where local midnight comes later.
    """
    tech = people["technician"]
    day = date(2026, 1, 15)
    midnight = datetime(2026, 1, 15, tzinfo=ZoneInfo(settings.TIME_ZONE))
    at_midnight = stored(tech, world, "A1")
    just_before = stored(tech, world, "A2")
    utc_midnight = stored(tech, world, "A3")
    for specimen, when in (
        (at_midnight, midnight),
        (just_before, midnight - timedelta(microseconds=1)),
        (utc_midnight, datetime(2026, 1, 15, tzinfo=ZoneInfo("UTC"))),
    ):
        Specimen.objects.filter(pk=specimen.pk).update(registered_at=when)
    assert midnight.utcoffset() != timedelta(0)  # the UTC row tells local from UTC midnight
    check = create(people, registered_from=day)
    assert check.pool_size == 1
    assert drawn(check) == {str(at_midnight.pk)}
    assert check.scope["registered_from"] == "2026-01-15"
    assert datetime.fromisoformat(check.scope["registered_from_at"]) == midnight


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


def test_demo_seed_draws_with_the_system_random_source(people, world):
    """The demonstration check records the SystemRandom method, so it must draw with it."""
    for label in ("A1", "A2"):
        stored(people["technician"], world, label)
    with patch.object(
        services._SYSTEM_RANDOM, "sample", wraps=services._SYSTEM_RANDOM.sample
    ) as spy:
        check = quality_seed._location_checks(
            manager=people["manager"], technician=people["technician"]
        )
    spy.assert_called_once()  # one unit only: just the open check is drawn
    assert check.method == services.METHOD and check.requested == 2


def test_two_hundred_specimens_draw_without_changing_storage(people, world):
    """The largest draw: 200 distinct specimens frozen; specimens and storage untouched."""
    m, tech = people["manager"], people["technician"]
    grid = storage.save_storage_catalogue(
        actor=m,
        kind="container_type",
        object_id=None,
        expected_revision=None,
        values={
            "code": "GRID-15X15",
            "name": "15 x 15",
            "rows": 15,
            "columns": 15,
            "label_scheme": "alpha_numeric",
            "fill_order": "row_major",
        },
        reason="",
    )
    big = storage.create_box(
        actor=m,
        node_id=world.shelf2.pk,
        code="BOX-225",
        name="Box 225",
        slot=1,
        container_type_id=grid.pk,
    )
    for pos in big.positions.order_by("ordinal")[:201]:
        register(tech, world, position=pos)
    before_specimens = sorted(Specimen.objects.values_list("pk", "revision", "occupancy__revision"))
    before_gate = gate_revision()
    check = create(people, requested=200)
    assert check.requested == 200 and check.pool_size == 201
    assert len(check.specimens) == 200 == len(drawn(check))
    assert len({row["position_id"] for row in check.specimens}) == 200
    assert gate_revision() == before_gate
    assert (
        sorted(Specimen.objects.values_list("pk", "revision", "occupancy__revision"))
        == before_specimens
    )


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

    before_b = fresh(b).occupancy.revision
    check_out(tech, a, tech)
    check_in(tech, a, world.position("C3"))
    move_box(people["manager"], world.box2, world.shelf2)
    # Move b's ancestor: the shelf holding BOX-001 leaves the tower for the unit's top level.
    world.shelf1.refresh_from_db()
    storage.move_container(
        actor=people["manager"],
        kind="node",
        object_id=world.shelf1.pk,
        expected_revision=world.shelf1.revision,
        expected_gate_revision=gate_revision(),
        target_kind="unit",
        target_id=world.unit.pk,
        target_slot=2,
        occurred_at=timezone.now(),
        reason="Shelf moved out of the tower",
    )
    assert fresh(b).occupancy.revision != before_b

    check = services.get_location_check(actor=people["viewer"], check_id=check.pk)
    assert check.specimens == frozen
    assert check.specimens[0]["location"]["display"].endswith("BOX-001 / A1")
    assert check.specimens[1]["location"]["display"] == "VP-01 / T-01 / T-01-S1 / BOX-001 / B2"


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


def refused_by_history_trigger(sql, params):
    """Raw SQL, so only the history trigger can refuse it (no ORM protection on the way)."""
    with (
        pytest.raises(DatabaseError, match=HISTORY_REFUSED),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(sql, params)


def test_draw_and_cancellation_cannot_be_edited_or_deleted(people, world):
    stored(people["technician"], world, "A1")
    check = create(people)
    draw = LocationCheck._meta.db_table
    final_table = LocationCheckFinalization._meta.db_table

    # An open draw: nothing refers to it, so only the draw table's trigger stands in the way.
    refused_by_history_trigger(
        f"UPDATE {draw} SET reason = %s WHERE id = %s", ["Changed", check.pk]
    )
    refused_by_history_trigger(f"UPDATE {draw} SET specimens = '[]' WHERE id = %s", [check.pk])
    refused_by_history_trigger(f"DELETE FROM {draw} WHERE id = %s", [check.pk])
    with pytest.raises(DatabaseError, match=HISTORY_REFUSED), transaction.atomic():
        LocationCheck.objects.filter(pk=check.pk).delete()

    services.cancel_location_check(
        actor=people["technician"], check_id=check.pk, reason="Wrong day"
    )
    final = LocationCheckFinalization.objects.get(location_check=check)
    # A finalized draw: still the trigger's error, not the finalization's protected link.
    refused_by_history_trigger(f"DELETE FROM {draw} WHERE id = %s", [check.pk])
    refused_by_history_trigger(
        f"UPDATE {draw} SET reason = %s WHERE id = %s", ["Changed", check.pk]
    )
    refused_by_history_trigger(
        f"UPDATE {final_table} SET reason = %s WHERE id = %s", ["Changed", final.pk]
    )
    refused_by_history_trigger(f"DELETE FROM {final_table} WHERE id = %s", [final.pk])

    check.refresh_from_db()
    final.refresh_from_db()
    assert check.reason == REASON and len(check.specimens) == 1
    assert final.reason == "Wrong day" and final.outcome == "cancelled"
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
    event = AuditEvent.objects.get(action="quality.location_check_cancelled")
    assert event.actor == people["technician"] and event.object_id == str(check.pk)
    assert event.reason == "Started on the wrong freezer"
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
    assert not AuditEvent.objects.filter(action="quality.location_check_cancelled").exists()
    services.cancel_location_check(actor=people["manager"], check_id=check.pk, reason="Retry")
    final = LocationCheckFinalization.objects.get(location_check=check)
    event = AuditEvent.objects.get(action="quality.location_check_cancelled")
    assert (final.actor, final.reason) == (people["manager"], "Retry")
    assert (event.actor, event.reason, event.after) == (
        people["manager"],
        "Retry",
        {"finalization": final.pk},
    )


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
    for url in writes:
        assert client.post(url, {"requested": 1, "reason": "No role try"}).status_code == 403, url
    assert LocationCheck.objects.count() == 1
    assert not LocationCheckFinalization.objects.exists()
    client.force_login(people["technician"])
    assert client.get(reverse("quality:location-check-detail", args=[999999])).status_code == 404


def test_cancel_control_is_disabled_with_a_reason_once_finalized(client, people, world):
    stored(people["technician"], world, "A1")
    check = create(people)
    url = reverse("quality:location-check-detail", args=[check.pk])
    cancel = reverse("quality:location-check-cancel", args=[check.pk])
    note = "This location check is already finalized. Start a new check."
    client.force_login(people["technician"])
    page = client.get(url).content.decode()
    assert cancel in page and note not in page
    services.cancel_location_check(
        actor=people["technician"], check_id=check.pk, reason="Wrong day"
    )
    page = client.get(url).content.decode()
    assert cancel not in page
    assert (
        '<button class="btn btn-outline-danger" type="button" disabled>Cancel check</button>'
        in page
    )
    assert note in page
    client.force_login(people["viewer"])
    page = client.get(url).content.decode()
    assert cancel not in page and note not in page
    assert "disabled>Cancel check</button>" not in page  # hidden, not disabled, for viewers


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
    third = create(people, unit_ids=[world.unit.pk])
    row = third.specimens[0]
    services.complete_location_check(
        actor=tech,
        check_id=third.pk,
        results={
            row["specimen_id"]: {"result": "label", "explanation": "Label smudged (synthetic)"}
        },
        reason="Checked",
    )
    client.force_login(people["viewer"])
    url = reverse("quality:location-check-list")

    def found(**params):
        return list(client.get(url, params).context["page_obj"])

    assert found(q=first.number) == [first]
    assert found(q=a.accession.lower()) == [third, first]
    assert found(q="mf-02") == [second]
    assert found(status="open") == [first]
    assert found(status="cancelled") == [second]
    assert found(status="completed") == [third]
    assert found(sort="created") == [first, second, third]
    assert [c.discrepancies for c in found(sort="created")] == ["", "", 1]
    response = client.get(reverse("quality:location-check-export"), {"sort": "created"})
    assert response.status_code == 200
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[0] == [
        "Check",
        "Status",
        "Specimens",
        "Pool",
        "Discrepancies",
        "Storage units",
        "Registered on or after",
        "Created",
        "Created by",
        "Reason",
    ]
    assert [r[:6] for r in rows[1:]] == [
        [first.number, "Open", "1", "1", "", "VP-01"],
        [second.number, "Cancelled", "1", "1", "", "MF-02"],
        [third.number, "Completed", "1", "1", "1", "VP-01"],
    ]
    event = AuditEvent.objects.get(action="quality.location_checks_exported")
    assert event.actor == people["viewer"] and event.after["rows"] == 3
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
