"""Check in and relocate several specimens into one box in its fill order (8.1 Return and
relocate), service and views; plus the carried fixes to Record check-out and Store.

Synthetic data only. The concurrent cases are in test_concurrency.py.
"""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import services
from specimens.models import CustodyEvent, ThawEvent
from storage import services as storage
from storage.models import MoveEvent, Occupancy

from .conftest import ago, check_out, codes, fresh, hold, occ_rev, register, release, stored

pytestmark = pytest.mark.django_db

REASON = "Returned after aliquoting"


def stamp(value):
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M:%S")


def position_of(specimen):
    return Occupancy.objects.get(pk=fresh(specimen).occupancy_id).position


def out(tech, world, label):
    """A specimen stored at `label` in BOX-001, then checked out."""
    specimen = stored(tech, world, label)
    check_out(tech, specimen, tech)
    return fresh(specimen)


def in_row(specimen, position, thaw=None):
    specimen = fresh(specimen)
    return services.CheckInRow(
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        position_id=position.pk if position is not None else None,
        thaw_observed=thaw,
    )


def move_row(specimen, position):
    specimen = fresh(specimen)
    return services.StoreRow(
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        position_id=position.pk,
    )


def check_in_batch(actor, box, rows, recipient=None, occurred_at=None):
    return services.check_in_specimens(
        actor=actor,
        box_id=box.pk,
        rows=rows,
        recipient_id=(recipient or actor).pk,
        occurred_at=occurred_at or ago(100),
        reason=REASON,
    )


def relocate_batch(actor, box, rows, occurred_at=None):
    return services.relocate_specimens(
        actor=actor,
        box_id=box.pk,
        rows=rows,
        occurred_at=occurred_at or ago(100),
        reason="Consolidating part-empty boxes",
    )


def block(manager, position, reason="Cracked well"):
    position.refresh_from_db()
    storage.set_position_blocked(
        actor=manager,
        position_id=position.pk,
        expected_revision=position.revision,
        blocked=True,
        reason=reason,
    )


# --- check in: service ----------------------------------------------------------------------


def test_one_save_records_an_ordinary_check_in_with_each_specimens_thaw_answer(people, world):
    tech, manager = people["technician"], people["manager"]
    one, two, three = (out(tech, world, label) for label in ("A1", "A2", "A3"))
    when = ago(100)
    answers = (True, False, None)
    done = check_in_batch(
        tech,
        world.box2,
        [
            in_row(s, world.position(label, world.box2), thaw)
            for s, label, thaw in zip((one, two, three), ("A1", "A2", "A3"), answers, strict=True)
        ],
        recipient=manager,
        occurred_at=when,
    )
    assert [s.pk for s in done] == [one.pk, two.pk, three.pk]
    for specimen, label, thaw in zip((one, two, three), ("A1", "A2", "A3"), answers, strict=True):
        specimen = fresh(specimen)
        assert position_of(specimen).box_id == world.box2.pk
        assert position_of(specimen).label == label
        assert specimen.open_checkout_id is None and specimen.custodian_id == manager.pk
        # Its own check-in, with its own thaw answer and the batch's time, actor and reason.
        event = specimen.custody.get(kind=CustodyEvent.Kind.CHECK_IN)
        assert (event.occurred_at, event.actor_id, event.reason) == (when, tech.pk, REASON)
        assert event.thaw_observed is thaw
        assert event.move_event.members.get().occupancy_id == specimen.occupancy_id
        thaws = ThawEvent.objects.filter(specimen=specimen, custody_event=event)
        assert thaws.count() == (1 if thaw else 0)
        assert AuditEvent.objects.filter(
            action="specimens.specimen_checked_in", object_id=str(specimen.pk)
        ).exists()
    assert len({e.move_event_id for e in CustodyEvent.objects.filter(kind="check_in")}) == 3


def test_one_specimen_not_checked_out_saves_nothing_and_is_named(people, world):
    tech = people["technician"]
    good = out(tech, world, "A1")
    still_stored = stored(tech, world, "A2")
    with pytest.raises(ValidationError) as caught:
        check_in_batch(
            tech,
            world.box2,
            [
                in_row(good, world.position("B1", world.box2)),
                in_row(still_stored, world.position("B2", world.box2)),
            ],
        )
    errors = caught.value.error_dict
    assert set(errors) == {str(still_stored.pk)}
    message = " ".join(errors[str(still_stored.pk)][0].messages)
    assert fresh(still_stored).accession in message and "not checked out" in message
    assert position_of(good) is None and fresh(good).open_checkout_id is not None
    assert not CustodyEvent.objects.filter(kind="check_in").exists()


def test_check_in_into_an_occupied_or_blocked_position_is_refused_and_named(people, world):
    tech, manager = people["technician"], people["manager"]
    one, two, three = (out(tech, world, label) for label in ("A1", "A2", "A3"))
    stored(tech, world, "B1")  # occupies BOX-001 B1
    block(manager, world.position("B2"))
    with pytest.raises(ValidationError) as caught:
        check_in_batch(
            tech,
            world.box,
            [
                in_row(one, world.position("B1")),
                in_row(two, world.position("B2")),
                in_row(three, world.position("B3")),
            ],
        )
    errors = caught.value.error_dict
    assert set(errors) == {f"{one.pk}:position", f"{two.pk}:position"}
    assert codes(caught.value) >= {"occupied"}
    assert "blocked" in " ".join(errors[f"{two.pk}:position"][0].messages)
    assert all(position_of(s) is None for s in (one, two, three))


def test_check_in_batch_level_checks(people, world):
    tech = people["technician"]
    one = out(tech, world, "A1")
    with pytest.raises(ValidationError) as caught:
        check_in_batch(tech, world.box2, [in_row(one, world.position("A1", world.box2))] * 201)
    assert "Check in at most 200 specimens" in " ".join(caught.value.messages)
    with pytest.raises(ValidationError) as caught:
        check_in_batch(tech, world.box2, [])
    assert "Select at least one specimen to check in." in caught.value.messages
    with pytest.raises(ValidationError) as caught:
        check_in_batch(tech, world.box2, [in_row(one, world.position("A1", world.box))])
    assert "A batch goes into one box." in " ".join(caught.value.messages)
    with pytest.raises(ValidationError) as caught:
        check_in_batch(
            tech,
            world.box2,
            [in_row(one, world.position("A1", world.box2))],
            recipient=people["nobody"],
        )
    assert codes(caught.value) == {"invalid"}
    assert position_of(one) is None


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_only_operating_roles_check_in_or_relocate_several(people, world, role):
    tech = people["technician"]
    gone = out(tech, world, "A1")
    here = stored(tech, world, "A2")
    with pytest.raises(PermissionDenied):
        check_in_batch(people[role], world.box2, [in_row(gone, world.position("A1", world.box2))])
    with pytest.raises(PermissionDenied):
        relocate_batch(people[role], world.box2, [move_row(here, world.position("B1", world.box2))])
    assert position_of(gone) is None and position_of(here).label == "A2"


# --- relocate: service ----------------------------------------------------------------------


def test_one_save_records_an_ordinary_relocation_for_each_specimen(people, world):
    tech = people["technician"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "C3")
    when = ago(100)
    moved = relocate_batch(
        tech,
        world.box2,
        [
            move_row(one, world.position("A1", world.box2)),
            move_row(two, world.position("A2", world.box2)),
        ],
        occurred_at=when,
    )
    assert [s.pk for s in moved] == [one.pk, two.pk]
    for specimen, label in ((one, "A1"), (two, "A2")):
        assert (position_of(specimen).box_id, position_of(specimen).label) == (world.box2.pk, label)
        event = fresh(specimen).custody.get(kind=CustodyEvent.Kind.RELOCATE)
        assert (event.occurred_at, event.actor_id) == (when, tech.pk)
        assert event.reason == "Consolidating part-empty boxes"
        assert AuditEvent.objects.filter(
            action="specimens.specimen_relocated", object_id=str(specimen.pk)
        ).exists()
    assert MoveEvent.objects.filter(kind="relocate").count() == 2
    # The positions they left are free again.
    assert not Occupancy.objects.filter(position__in=[world.position("A1"), world.position("C3")])


def test_relocation_into_an_occupied_or_blocked_position_is_refused_and_named(people, world):
    tech, manager = people["technician"], people["manager"]
    one, two, three = (stored(tech, world, label) for label in ("A1", "A2", "A3"))
    stored(tech, world, "B1")
    block(manager, world.position("B2"))
    with pytest.raises(ValidationError) as caught:
        relocate_batch(
            tech,
            world.box,
            [
                move_row(one, world.position("B1")),
                move_row(two, world.position("B2")),
                move_row(three, world.position("B3")),
            ],
        )
    errors = caught.value.error_dict
    assert set(errors) == {f"{one.pk}:position", f"{two.pk}:position"}
    assert fresh(one).accession in " ".join(errors[f"{one.pk}:position"][0].messages)
    assert "blocked" in " ".join(errors[f"{two.pk}:position"][0].messages)
    # Nothing moved, not even the specimen whose own row was fine.
    assert [position_of(s).label for s in (one, two, three)] == ["A1", "A2", "A3"]
    assert not CustodyEvent.objects.filter(kind="relocate").exists()


@pytest.mark.parametrize("leaving_first", [False, True])
def test_a_position_another_row_is_leaving_is_not_free_in_either_order(
    people, world, leaving_first
):
    """Every target must be free when the batch starts: no chain, whatever the row order."""
    tech = people["technician"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "A2")
    rows = [move_row(one, world.position("A2")), move_row(two, world.position("A3"))]
    with pytest.raises(ValidationError) as caught:
        relocate_batch(tech, world.box, rows[::-1] if leaving_first else rows)
    errors = caught.value.error_dict
    assert set(errors) == {f"{one.pk}:position"}
    assert errors[f"{one.pk}:position"][0].code == "occupied"
    assert " ".join(errors[f"{one.pk}:position"][0].messages) == (
        f"{one.accession}: Position {world.box.code} A2 is occupied. Choose a free position."
    )
    assert [position_of(s).label for s in (one, two)] == ["A1", "A2"]
    assert not CustodyEvent.objects.filter(kind="relocate").exists()


def test_a_row_moved_to_its_own_position_says_it_is_already_there(people, world):
    tech = people["technician"]
    here = stored(tech, world, "A1")
    with pytest.raises(ValidationError) as caught:
        relocate_batch(tech, world.box, [move_row(here, world.position("A1"))])
    assert "already in this position" in " ".join(
        caught.value.error_dict[f"{here.pk}:position"][0].messages
    )


def test_a_checked_out_specimen_cannot_be_relocated_and_stops_the_batch(people, world):
    tech = people["technician"]
    here = stored(tech, world, "A1")
    gone = out(tech, world, "A2")
    with pytest.raises(ValidationError) as caught:
        relocate_batch(
            tech,
            world.box2,
            [
                move_row(here, world.position("A1", world.box2)),
                move_row(gone, world.position("A2", world.box2)),
            ],
        )
    assert set(caught.value.error_dict) == {str(gone.pk)}
    assert position_of(here).label == "A1" and position_of(here).box_id == world.box.pk


# --- views ----------------------------------------------------------------------------------


def page_url(name, ids):
    return reverse(name) + "?" + "&".join(f"id={pk}" for pk in ids)


def post_data(page, **changes):
    """The form as rendered (selection, revisions, positions, thaw answers) plus `changes`."""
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
    if "recipient" in form.fields:
        data["recipient"] = str(form["recipient"].value() or "")
        data["thaw_all"] = form["thaw_all"].value() or ""
    for index, item in enumerate(rows.forms):
        for name in item.fields:
            data[f"rows-{index}-{name}"] = item[name].value() or ""
    data.update(changes)
    return data


CHECK_IN = "specimens:check-in-specimens"
RELOCATE = "specimens:relocate-specimens"


def test_register_offers_check_in_and_relocate_to_operating_roles_only(client, people, world):
    stored(people["technician"], world, "A1")
    buttons = [f'formaction="{reverse(name)}"' for name in (CHECK_IN, RELOCATE)]
    client.force_login(people["technician"])
    page = client.get(reverse("specimens:specimen-list")).text
    assert all(button in page for button in buttons)
    client.force_login(people["viewer"])
    page = client.get(reverse("specimens:specimen-list")).text
    assert not any(button in page for button in buttons)


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_viewers_are_refused_server_side(client, people, world, role):
    tech = people["technician"]
    gone = out(tech, world, "A1")
    here = stored(tech, world, "A2")
    client.force_login(people[role])
    for name, specimen, extra in (
        (CHECK_IN, gone, {"rows-0-thaw_observed": "no", "recipient": str(tech.pk)}),
        (RELOCATE, here, {}),
    ):
        assert client.get(page_url(name, [specimen.pk])).status_code == 403
        response = client.post(
            reverse(name),
            {
                "id": [str(specimen.pk)],
                "box": str(world.box2.pk),
                "occurred_at": stamp(ago(5)),
                "reason": REASON,
                "rows-TOTAL_FORMS": "1",
                "rows-INITIAL_FORMS": "0",
                "rows-0-specimen": str(specimen.pk),
                "rows-0-expected_revision": str(fresh(specimen).revision),
                "rows-0-expected_occupancy_revision": str(occ_rev(specimen)),
                "rows-0-position_label": "C3",
                **extra,
            },
        )
        assert response.status_code == 403
    assert position_of(gone) is None and position_of(here).label == "A2"


def test_check_in_proposes_positions_and_answers_the_thaw_question_for_each(client, people, world):
    tech = people["technician"]
    specimens = [out(tech, world, label) for label in ("A1", "A2", "A3")]
    stored(
        tech,
        world,
        "A1",
    )  # BOX-001 A1 is taken again: skipped
    client.force_login(tech)
    page = client.get(page_url(CHECK_IN, [s.pk for s in specimens]))
    assert page.status_code == 200
    assert [r["thaw_observed"].value() for r in page.context["formset"].forms] == ["", "", ""]
    proposed = client.post(reverse(CHECK_IN), post_data(page, box=str(world.box.pk), propose="1"))
    labels = [r["position_label"].value() for r in proposed.context["formset"].forms]
    assert labels == ["A2", "A3", "B1"]
    # Saving without the thaw answers names every specimen and saves nothing.
    refused = client.post(reverse(CHECK_IN), post_data(proposed))
    assert refused.status_code == 422
    names = ", ".join(sorted(s.accession for s in specimens))
    assert f"Nothing was checked in. These specimens stopped it: {names}." in refused.text
    assert not CustodyEvent.objects.filter(kind="check_in").exists()
    # "Same answer for all" fills every row and records nothing; one row is then changed.
    answered = client.post(reverse(CHECK_IN), post_data(refused, thaw_all="no", answer_all="1"))
    assert answered.status_code == 200
    rows = answered.context["formset"].forms
    assert [r["thaw_observed"].value() for r in rows] == ["no", "no", "no"]
    assert [r["position_label"].value() for r in rows] == ["A2", "A3", "B1"]
    assert not CustodyEvent.objects.filter(kind="check_in").exists()
    saved = client.post(reverse(CHECK_IN), post_data(answered, **{"rows-1-thaw_observed": "yes"}))
    assert saved.status_code == 302
    assert saved.url == reverse("specimens:specimen-list") + "?checked_out=yes"
    answers = [
        fresh(s).custody.get(kind=CustodyEvent.Kind.CHECK_IN).thaw_observed for s in specimens
    ]
    assert answers == [False, True, False]
    assert [
        ThawEvent.objects.filter(specimen=s, custody_event__kind="check_in").count()
        for s in specimens
    ] == [
        0,
        1,
        0,
    ]
    assert [position_of(s).label for s in specimens] == ["A2", "A3", "B1"]


def test_same_answer_for_all_needs_an_answer(client, people, world):
    tech = people["technician"]
    gone = out(tech, world, "A1")
    client.force_login(tech)
    page = client.get(page_url(CHECK_IN, [gone.pk]))
    response = client.post(reverse(CHECK_IN), post_data(page, answer_all="1"))
    assert response.status_code == 422
    assert "Choose the answer to give every specimen." in response.text
    assert response.context["formset"].forms[0]["thaw_observed"].value() == ""


def test_check_in_rows_not_checked_out_are_disabled_with_the_reason(client, people, world):
    tech = people["technician"]
    gone, here = out(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(page_url(CHECK_IN, [gone.pk, here.pk]))
    entries = page.context["entries"]
    assert [e["row"] is not None for e in entries] == [True, False]
    assert "Not available: This specimen is not checked out" in page.text
    only_stored = client.get(page_url(CHECK_IN, [here.pk]))
    assert "None of the selected specimens can be checked in." in only_stored.text


def test_a_specimen_that_became_eligible_says_it_is_not_in_this_batch(client, people, world):
    tech = people["technician"]
    gone, here = out(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(page_url(CHECK_IN, [gone.pk, here.pk]))
    assert len(page.context["formset"].forms) == 1
    check_out(people["technician2"], here, people["technician2"])
    data = post_data(page, box=str(world.box.pk), **{"rows-0-position_label": "B1"})
    response = client.post(reverse(CHECK_IN), data)  # no thaw answer: refused
    assert response.status_code == 422
    assert "Not available: </span>" not in response.text
    assert "Not in this batch. Open the form again to include it." in response.text


def test_relocate_shows_where_each_is_now_and_moves_them_into_the_box(client, people, world):
    tech = people["technician"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "C3")
    gone = out(tech, world, "B2")
    client.force_login(tech)
    page = client.get(page_url(RELOCATE, [one.pk, two.pk, gone.pk]))
    entries = page.context["entries"]
    assert [e["row"] is not None for e in entries] == [True, True, False]
    assert entries[0]["path"]["position"]["label"] == "A1"
    assert "Now at" in page.text
    assert "not in a storage position, so it cannot be relocated" in page.text
    proposed = client.post(
        reverse(RELOCATE),
        post_data(page, box=str(world.box2.pk), propose="1", reason="Consolidating"),
    )
    saved = client.post(reverse(RELOCATE), post_data(proposed, reason="Consolidating"))
    assert saved.status_code == 302
    assert [(position_of(s).box_id, position_of(s).label) for s in (one, two)] == [
        (world.box2.pk, "A1"),
        (world.box2.pk, "A2"),
    ]
    assert fresh(one).custody.filter(kind="relocate").count() == 1


def test_relocating_into_an_occupied_position_names_the_specimen(client, people, world):
    tech = people["technician"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(page_url(RELOCATE, [one.pk]))
    response = client.post(
        reverse(RELOCATE),
        post_data(
            page, box=str(world.box.pk), reason="Consolidating", **{"rows-0-position_label": "A2"}
        ),
    )
    assert response.status_code == 422
    assert f"Nothing was relocated. These specimens stopped it: {one.accession}." in response.text
    assert position_of(one).label == "A1" and position_of(two).label == "A2"


def test_a_box_change_and_a_bad_position_are_refused_together(client, people, world):
    # Review note 8 on #143: the box-change stop no longer hides the rows' own errors.
    tech = people["technician"]
    one, two = register(tech, world), register(tech, world)
    client.force_login(tech)
    page = client.get(reverse("specimens:store") + f"?id={one.pk}&id={two.pk}")
    proposed = client.post(
        reverse("specimens:store"), post_data(page, box=str(world.box.pk), propose="1")
    )
    refused = client.post(
        reverse("specimens:store"),
        post_data(
            proposed,
            box=str(world.box2.pk),
            reason="Stored after processing",
            **{"rows-1-position_label": "Z99"},
        ),
    )
    assert refused.status_code == 422
    assert "proposed for BOX-001, not BOX-002" in refused.text
    assert "BOX-002 has no position Z99." in refused.text
    assert f"These specimens stopped it: {fresh(two).accession}." in refused.text


# --- Record check-out: carried findings ------------------------------------------------------


def checkout_data(page, **changes):
    form, rows = page.context["form"], page.context["formset"]
    data = {
        "id": form["id"].value() or [],
        "left_out": form["left_out"].value() or [],
        "recipient": str(form["recipient"].value()),
        "destination": "Processing bench 2",
        "occurred_at": stamp(ago(5)),
        "reason": "Aliquoting",
        "rows-TOTAL_FORMS": str(len(rows.forms)),
        "rows-INITIAL_FORMS": "0",
    }
    for index, item in enumerate(rows.forms):
        for name in ("specimen", "expected_revision", "expected_occupancy_revision"):
            data[f"rows-{index}-{name}"] = item[name].value()
        data[f"rows-{index}-confirmed"] = "on"
    data.update(changes)
    return data


def test_a_check_out_that_leaves_out_a_selected_row_is_refused_and_names_it(client, people, world):
    tech = people["technician"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(page_url("specimens:check-out-specimens", [one.pk, two.pk]))
    data = checkout_data(page)
    # A crafted POST that sends only the first row.
    data["rows-TOTAL_FORMS"] = "1"
    for name in ("specimen", "expected_revision", "expected_occupancy_revision", "confirmed"):
        data.pop(f"rows-1-{name}")
    response = client.post(reverse("specimens:check-out-specimens"), data)
    assert response.status_code == 422
    assert (
        f"Nothing was checked out. Not in this check-out: {fresh(two).accession}." in response.text
    )
    assert fresh(one).open_checkout_id is None and fresh(two).open_checkout_id is None


def test_a_specimen_that_became_available_says_it_is_not_in_this_check_out(client, people, world):
    tech = people["technician"]
    one, held = stored(tech, world, "A1"), stored(tech, world, "A2")
    use_hold = hold(tech, held, scope="use")
    client.force_login(tech)
    page = client.get(page_url("specimens:check-out-specimens", [one.pk, held.pk]))
    assert len(page.context["formset"].forms) == 1
    release(people["manager"], use_hold)
    response = client.post(reverse("specimens:check-out-specimens"), checkout_data(page))
    assert response.status_code == 422
    assert "Not available: </span>" not in response.text
    assert "Not in this check-out. Open Record check-out again from the pull list" in response.text
    assert fresh(one).open_checkout_id is None


def test_the_pull_list_links_check_in_for_the_ones_out_and_relocate_for_the_stored(
    client, people, world
):
    tech = people["technician"]
    here, gone = stored(tech, world, "A1"), out(tech, world, "A2")
    client.force_login(tech)
    page = client.get(page_url("specimens:pull-list", [here.pk, gone.pk]))
    assert page.context["checkin_url"] == page_url(CHECK_IN, [gone.pk])
    assert page.context["relocate_url"] == page_url(RELOCATE, [here.pk])
    assert f'href="{page_url(CHECK_IN, [gone.pk])}"' in page.text.replace("&amp;", "&")
    only_stored = client.get(page_url("specimens:pull-list", [here.pk]))
    assert only_stored.context["checkin_url"] == ""
