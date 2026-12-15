"""Store several specimens in one box in its fill order (8.1 Store), service and views.

Synthetic data only. The concurrent case is in test_concurrency.py.
"""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import services
from specimens.models import CustodyEvent, Specimen
from storage import services as storage
from storage.models import MoveEvent, Occupancy
from storage.queries import fill_proposal

from .conftest import ago, check_out, codes, fresh, occ_rev, place, register

pytestmark = pytest.mark.django_db

REASON = "Stored after processing"


def stamp(value):
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M:%S")


def row(specimen, position):
    specimen = fresh(specimen)
    return services.StoreRow(
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        position_id=position.pk if position is not None else None,
    )


def store(actor, box, rows, occurred_at=None, reason=REASON):
    return services.store_specimens(
        actor=actor, box_id=box.pk, rows=rows, occurred_at=occurred_at or ago(100), reason=reason
    )


def position_of(specimen):
    return Occupancy.objects.get(pk=fresh(specimen).occupancy_id).position


def block(manager, position, reason="Cracked well"):
    position.refresh_from_db()
    storage.set_position_blocked(
        actor=manager,
        position_id=position.pk,
        expected_revision=position.revision,
        blocked=True,
        reason=reason,
    )


# --- service --------------------------------------------------------------------------------


def test_one_save_records_an_ordinary_placement_for_each_specimen(
    people, world, django_assert_max_num_queries
):
    tech = people["technician"]
    specimens = [register(tech, world) for _ in range(3)]
    when = ago(100)
    labels = ("A1", "A2", "A3")
    rows = [row(s, world.position(label)) for s, label in zip(specimens, labels, strict=True)]
    # One locked destination and movement floor for the batch. Allow for
    # per-item locks, savepoints, role checks, custody and audit records.
    with django_assert_max_num_queries(18 + 22 * len(rows)):
        stored = store(tech, world.box, rows, occurred_at=when)
    assert [s.pk for s in stored] == [s.pk for s in specimens]
    for specimen, label in zip(specimens, labels, strict=True):
        assert position_of(specimen).label == label
        # Its own custody event, with the batch's one time, actor and reason.
        event = fresh(specimen).custody.get(kind=CustodyEvent.Kind.PLACE)
        assert (event.occurred_at, event.actor_id, event.reason) == (when, tech.pk, REASON)
        assert event.move_event.members.get().occupancy_id == specimen.occupancy_id
        assert event.move_event.to_path == storage.position_path(world.position(label))
        assert AuditEvent.objects.filter(
            action="specimens.specimen_placed", object_id=str(specimen.pk)
        ).exists()
    assert MoveEvent.objects.filter(kind="place").count() == 3
    assert len({e.move_event_id for e in CustodyEvent.objects.filter(kind="place")}) == 3


def test_one_ineligible_specimen_saves_nothing_and_is_named(people, world):
    tech = people["technician"]
    good = register(tech, world)
    out = register(tech, world)
    place(tech, out, world.position("C3"))
    check_out(tech, out, tech)
    with pytest.raises(ValidationError) as caught:
        store(
            tech,
            world.box,
            [row(good, world.position("A1")), row(out, world.position("A2"))],
        )
    errors = caught.value.error_dict
    assert set(errors) == {str(out.pk)}  # only the specimen that stopped it
    message = " ".join(errors[str(out.pk)][0].messages)
    assert fresh(out).accession in message and "checked out" in message
    assert position_of(good) is None
    assert not fresh(good).custody.filter(kind=CustodyEvent.Kind.PLACE).exists()


def test_every_specimen_that_stopped_the_batch_is_named(people, world):
    tech = people["technician"]
    one, two, three = (register(tech, world) for _ in range(3))
    stale = row(two, world.position("A2"))
    occupied = world.position("B1")
    other = register(tech, world)
    place(tech, other, occupied)
    rows = [
        row(one, world.position("A1")),
        services.StoreRow(
            two.pk,
            stale.expected_revision - 1,
            stale.expected_occupancy_revision,
            stale.position_id,
        ),
        row(three, occupied),
    ]
    with pytest.raises(ValidationError) as caught:
        store(tech, world.box, rows)
    errors = caught.value.error_dict
    assert set(errors) == {str(two.pk), f"{three.pk}:position"}
    assert codes(caught.value) == {"stale_revision", "occupied"}
    assert all(position_of(s) is None for s in (one, two, three))


def test_more_than_200_specimens_are_refused(people, world):
    tech = people["technician"]
    specimen = register(tech, world)
    rows = [row(specimen, world.position("A1"))] * (services.MAX_BATCH + 1)
    with pytest.raises(ValidationError) as caught:
        store(tech, world.box, rows)
    assert codes(caught.value) == {"invalid"}
    assert "at most 200" in " ".join(caught.value.messages)
    assert position_of(specimen) is None


def test_two_rows_cannot_claim_one_position_and_a_batch_stays_in_one_box(people, world):
    tech = people["technician"]
    one, two, three = (register(tech, world) for _ in range(3))
    with pytest.raises(ValidationError) as caught:
        store(
            tech,
            world.box,
            [
                row(one, world.position("A1")),
                row(two, world.position("A1")),
                row(three, world.position("A2", world.box2)),
            ],
        )
    errors = caught.value.error_dict
    assert set(errors) == {f"{one.pk}:position", f"{two.pk}:position", f"{three.pk}:position"}
    assert "more than one specimen" in " ".join(errors[f"{one.pk}:position"][0].messages)
    assert "not in box BOX-001" in " ".join(errors[f"{three.pk}:position"][0].messages)
    assert Occupancy.objects.filter(position__isnull=False).count() == 0


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_only_operating_roles_store(people, world, role):
    specimen = register(people["technician"], world)
    with pytest.raises(PermissionDenied):
        store(people[role], world.box, [row(specimen, world.position("A1"))])
    assert position_of(specimen) is None


# --- fill order -----------------------------------------------------------------------------


def test_proposal_skips_blocked_and_occupied_positions_in_fill_order(people, world):
    tech, manager = people["technician"], people["manager"]
    place(tech, register(tech, world), world.position("A2"))
    block(manager, world.position("A3"))
    proposal = fill_proposal(actor=tech, box_id=world.box.pk)
    assert [p.label for p in proposal.positions] == ["A1", "B1", "B2", "B3", "C1", "C2", "C3"]
    assert proposal.free == 7
    started = fill_proposal(actor=tech, box_id=world.box.pk, start_label="b2", limit=3)
    assert [p.label for p in started.positions] == ["B2", "B3", "C1"]
    assert started.free == 5  # never wraps back to positions before the start
    with pytest.raises(ValidationError):
        fill_proposal(actor=tech, box_id=world.box.pk, start_label="Z9")


def test_column_major_boxes_fill_down_columns(people, world):
    manager = people["manager"]
    grid = storage.save_storage_catalogue(
        actor=manager,
        kind="container_type",
        object_id=None,
        expected_revision=None,
        values={
            "code": "GRID-3X3-COL",
            "name": "3 x 3 by column",
            "rows": 3,
            "columns": 3,
            "label_scheme": "alpha_numeric",
            "fill_order": "column_major",
        },
        reason="",
    )
    box = storage.create_box(
        actor=manager,
        node_id=world.shelf2.pk,
        code="BOX-COL",
        name="Column box",
        slot=1,
        container_type_id=grid.pk,
    )
    proposal = fill_proposal(actor=people["technician"], box_id=box.pk, limit=4)
    assert [p.label for p in proposal.positions] == ["A1", "B1", "C1", "A2"]


# --- views ----------------------------------------------------------------------------------


def store_url(**params):
    query = "&".join(
        f"{key}={value}"
        for key, values in params.items()
        for value in (values if isinstance(values, list) else [values])
    )
    return reverse("specimens:store") + (f"?{query}" if query else "")


def post_data(page, **changes):
    """The form as rendered (selection, revisions, positions) plus `changes`."""
    form, rows = page.context["form"], page.context["formset"]
    data = {
        "id": form["id"].value() or [],
        "source": form["source"].value() or "",
        "proposed_box": form["proposed_box"].value() or "",
        "box": form["box"].value() or "",
        "start": form["start"].value() or "",
        "occurred_at": stamp(ago(5)),
        "reason": REASON,
        "rows-TOTAL_FORMS": str(len(rows.forms)),
        "rows-INITIAL_FORMS": "0",
        "rows-MIN_NUM_FORMS": "0",
        "rows-MAX_NUM_FORMS": "200",
    }
    for index, item in enumerate(rows.forms):
        for name in ("specimen", "expected_revision", "expected_occupancy_revision"):
            data[f"rows-{index}-{name}"] = item[name].value()
        data[f"rows-{index}-position_label"] = item["position_label"].value() or ""
    data.update(changes)
    return data


def test_register_offers_store_to_operating_roles_only(client, people, world):
    register(people["technician"], world)
    button = f'formaction="{reverse("specimens:store")}"'
    client.force_login(people["technician"])
    assert button in client.get(reverse("specimens:specimen-list")).text
    client.force_login(people["viewer"])
    assert button not in client.get(reverse("specimens:specimen-list")).text


def test_viewers_are_refused_server_side(client, people, world):
    specimen = register(people["technician"], world)
    client.force_login(people["viewer"])
    assert client.get(store_url(id=specimen.pk)).status_code == 403
    response = client.post(
        reverse("specimens:store"),
        {
            "id": [str(specimen.pk)],
            "box": str(world.box.pk),
            "occurred_at": stamp(ago(5)),
            "reason": REASON,
            "rows-TOTAL_FORMS": "1",
            "rows-INITIAL_FORMS": "0",
            "rows-0-specimen": str(specimen.pk),
            "rows-0-expected_revision": str(fresh(specimen).revision),
            "rows-0-expected_occupancy_revision": str(occ_rev(specimen)),
            "rows-0-position_label": "A1",
        },
    )
    assert response.status_code == 403
    assert position_of(specimen) is None


def test_propose_then_store_with_an_edited_position(client, people, world):
    tech, manager = people["technician"], people["manager"]
    specimens = [register(tech, world) for _ in range(3)]
    place(tech, register(tech, world), world.position("A2"))  # occupied: skipped
    block(manager, world.position("B1"))  # blocked: skipped
    client.force_login(tech)
    page = client.get(store_url(id=[s.pk for s in specimens]))
    assert page.status_code == 200
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    assert proposed.status_code == 200
    labels = [r["position_label"].value() for r in proposed.context["formset"].forms]
    assert labels == ["A1", "A3", "B2"]
    assert "Proposed" in proposed.text
    assert CustodyEvent.objects.filter(kind="place").count() == 1  # proposing records nothing
    saved = client.post(
        reverse("specimens:store"), post_data(proposed, **{"rows-2-position_label": "c3"})
    )
    assert saved.status_code == 302
    assert [position_of(s).label for s in specimens] == ["A1", "A3", "C3"]


def test_a_box_with_too_few_free_positions_says_how_many_fit_and_saves_nothing(
    client, people, world
):
    tech = people["technician"]
    specimens = [register(tech, world) for _ in range(4)]
    client.force_login(tech)
    page = client.get(store_url(id=[s.pk for s in specimens]))
    proposed = client.post(
        reverse("specimens:store"),
        post_data(page, box=str(world.box.pk), start="C1", propose="1"),
    )
    assert "3 free positions from C1 for 4 specimens: 3 fit." in proposed.text
    labels = [r["position_label"].value() for r in proposed.context["formset"].forms]
    assert labels == ["C1", "C2", "C3", ""]
    response = client.post(reverse("specimens:store"), post_data(proposed))
    assert response.status_code == 422
    assert "Nothing was stored" in response.text
    assert "3 fit." in response.text  # still says how many fit
    assert all(position_of(s) is None for s in specimens)


def test_rows_single_placement_would_refuse_are_disabled_with_the_reason(client, people, world):
    tech = people["technician"]
    waiting = register(tech, world)
    stored = register(tech, world)
    place(tech, stored, world.position("C3"))
    client.force_login(tech)
    page = client.get(store_url(id=[waiting.pk, stored.pk]))
    entries = page.context["entries"]
    assert [e["row"] is not None for e in entries] == [True, False]
    assert "already in storage" in entries[1]["refusal"]
    assert "Not available: This specimen is already in storage" in page.text
    assert len(page.context["formset"].forms) == 1


def test_a_change_after_opening_names_the_specimen_and_keeps_the_input(client, people, world):
    tech = people["technician"]
    one, two = register(tech, world), register(tech, world)
    client.force_login(tech)
    page = client.get(store_url(id=[one.pk, two.pk]))
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    place(tech, two, world.position("C3"))  # someone else stored it meanwhile
    response = client.post(reverse("specimens:store"), post_data(proposed, reason="Freezer intake"))
    assert response.status_code == 422
    accession = fresh(two).accession
    assert f"These specimens stopped it: {accession}." in response.text
    assert 'value="Freezer intake"' in response.text or "Freezer intake</textarea>" in response.text
    assert position_of(one) is None


def test_more_than_200_selected_is_refused_by_the_form(client, people, world):
    tech = people["technician"]
    specimens = [register(tech, world) for _ in range(2)]
    client.force_login(tech)
    page = client.get(store_url(id=[s.pk for s in specimens]))
    data = post_data(page, box=str(world.box.pk))
    data["rows-TOTAL_FORMS"] = str(services.MAX_BATCH + 1)
    response = client.post(reverse("specimens:store"), data)
    assert response.status_code == 422
    assert all(position_of(s) is None for s in specimens)


def test_split_children_open_with_their_waiting_specimens(client, people, world):
    tech = people["technician"]
    parent = register(tech, world, quantity="2.000000")
    place(tech, parent, world.position("C3"))
    check_out(tech, parent, tech)
    parent = fresh(parent)
    children = services.derive_specimens(
        actor=tech,
        parent_id=parent.pk,
        expected_revision=parent.revision,
        expected_occupancy_revision=occ_rev(parent),
        kind="aliquot",
        consumed="1.0",
        children=[
            services.ChildSpec(
                specimen_type_id=world.plasma.pk,
                container_type_id=world.cryovial.pk,
                quantity="0.5",
                supplied_text="0.5",
                unit_id=world.ml.pk,
                position_id=world.position("A1", world.box2).pk if n == 0 else None,
            )
            for n in range(2)
        ],
        procedure="",
        occurred_at=ago(150),
        reason="Aliquoting",
    )
    client.force_login(tech)
    record = client.get(reverse("specimens:specimen-detail", args=[parent.pk]))
    assert f"{reverse('specimens:store')}?parent={parent.pk}" in record.text
    page = client.get(store_url(parent=parent.pk))
    assert [e["specimen"].pk for e in page.context["entries"]] == [children[1].pk]
    assert page.context["back_url"] == reverse("specimens:specimen-detail", args=[parent.pk])
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    saved = client.post(reverse("specimens:store"), post_data(proposed))
    assert saved.status_code == 302 and saved.url == page.context["back_url"]
    assert position_of(children[1]).label == "A1"
    assert Specimen.objects.get(pk=children[1].pk).custody.filter(kind="place").count() == 1


def test_a_committed_import_opens_with_its_specimens_without_a_position(client, people, world):
    from specimens import importing

    tech = people["technician"]
    header = ",".join(importing.COLUMNS)
    rows = [
        "R1,PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,,,0",
        "R2,PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,BOX-002,A1,0",
        "R3,PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,,,0",
    ]
    batch = importing.validate_import(
        actor=tech, csv_bytes=("\n".join([header, *rows]) + "\n").encode()
    )
    commit = importing.commit_import(
        actor=tech, batch_id=batch.pk, expected_sha256=batch.sha256, reason="Shipment 7"
    )
    first, _, third = commit.specimen_ids
    client.force_login(tech)
    detail = client.get(reverse("specimens:import-detail", args=[batch.pk]))
    assert f"{reverse('specimens:store')}?import={batch.pk}" in detail.text
    assert "2 of these specimens have no storage position yet." in detail.text
    page = client.get(store_url(**{"import": batch.pk}))
    assert [str(e["specimen"].pk) for e in page.context["entries"]] == [first, third]
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    # The import registered them a moment ago: store them now, not five minutes back.
    now = timezone.localtime().isoformat()
    saved = client.post(reverse("specimens:store"), post_data(proposed, occurred_at=now))
    assert saved.url == reverse("specimens:import-detail", args=[batch.pk])
    assert [position_of(Specimen.objects.get(pk=pk)).label for pk in (first, third)] == [
        "A1",
        "A2",
    ]


def test_after_proposing_for_one_box_typed_positions_for_another_box_are_stored(
    client, people, world
):
    tech = people["technician"]
    one, two = register(tech, world), register(tech, world)
    client.force_login(tech)
    page = client.get(store_url(id=[one.pk, two.pk]))
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    assert proposed.context["form"]["proposed_box"].value() == str(world.box.pk)
    switched = post_data(
        proposed,
        box=str(world.box2.pk),
        **{"rows-0-position_label": "B1", "rows-1-position_label": "B2"},
    )
    # The first save after the box change stops once, naming both boxes.
    refused = client.post(reverse("specimens:store"), switched)
    assert refused.status_code == 422
    assert "proposed for BOX-001, not BOX-002" in refused.text
    assert refused.context["form"]["proposed_box"].value() in ("", None)
    assert position_of(one) is None and position_of(two) is None
    # Saving again stores the typed positions in the chosen box.
    saved = client.post(reverse("specimens:store"), post_data(refused))
    assert saved.status_code == 302
    assert [(position_of(s).box_id, position_of(s).label) for s in (one, two)] == [
        (world.box2.pk, "B1"),
        (world.box2.pk, "B2"),
    ]


def test_a_row_outside_the_selection_is_refused_and_not_shown(client, people, world):
    tech = people["technician"]
    selected, other = register(tech, world), register(tech, world)
    client.force_login(tech)
    page = client.get(store_url(id=selected.pk))
    data = post_data(page, box=str(world.box.pk), **{"rows-0-position_label": "A1"})
    data.update(
        {
            "rows-TOTAL_FORMS": "2",
            "rows-1-specimen": str(other.pk),
            "rows-1-expected_revision": str(fresh(other).revision),
            "rows-1-expected_occupancy_revision": str(occ_rev(other)),
            "rows-1-position_label": "A2",
        }
    )
    response = client.post(reverse("specimens:store"), data)
    assert response.status_code == 422
    assert "A row is not one of the selected specimens" in response.text
    assert position_of(selected) is None and position_of(other) is None
    # The form comes back with the selected row only, as entered, so it can be saved.
    rows = response.context["formset"].forms
    assert [(r["specimen"].value(), r["position_label"].value()) for r in rows] == [
        (str(selected.pk), "A1")
    ]
    saved = client.post(reverse("specimens:store"), post_data(response))
    assert saved.status_code == 302
    assert position_of(selected).label == "A1" and position_of(other) is None


@pytest.mark.parametrize("value", ["not-a-uuid", ""])
def test_an_unparsable_row_is_refused_with_a_message(client, people, world, value):
    tech = people["technician"]
    selected = register(tech, world)
    client.force_login(tech)
    page = client.get(store_url(id=selected.pk))
    data = post_data(page, box=str(world.box.pk), **{"rows-0-position_label": "A1"})
    data.update(
        {
            "rows-TOTAL_FORMS": "2",
            "rows-1-specimen": value,
            "rows-1-expected_revision": "1",
            "rows-1-expected_occupancy_revision": "1",
            "rows-1-position_label": "A2",
        }
    )
    response = client.post(reverse("specimens:store"), data)
    assert response.status_code == 422
    assert "A row is not one of the selected specimens" in response.text
    assert len(response.context["formset"].forms) == 1
    saved = client.post(reverse("specimens:store"), post_data(response))
    assert saved.status_code == 302
    assert position_of(selected).label == "A1"


def test_rows_the_form_refuses_are_named_above_the_form(client, people, world):
    tech = people["technician"]
    one, two, three = (register(tech, world) for _ in range(3))
    client.force_login(tech)
    page = client.get(store_url(id=[one.pk, two.pk, three.pk]))
    data = post_data(
        page,
        box=str(world.box.pk),
        **{"rows-0-position_label": "A1", "rows-2-position_label": "Z9"},
    )
    response = client.post(reverse("specimens:store"), data)
    assert response.status_code == 422
    names = ", ".join(sorted(fresh(s).accession for s in (two, three)))
    assert f"Nothing was stored. These specimens stopped it: {names}." in response.text
    assert "BOX-001 has no position Z9." in response.text
    assert all(position_of(s) is None for s in (one, two, three))
