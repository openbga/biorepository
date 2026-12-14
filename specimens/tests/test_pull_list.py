"""Pull list and one check-out for several confirmed specimens (8.1 Retrieve): service and views.

Synthetic data only. The concurrent cases are in test_concurrency.py.
"""

import os

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from specimens import pull_list, services
from specimens.models import CustodyEvent, OutputRecord, Specimen
from storage.models import MoveEvent

from .conftest import (
    ago,
    ask_disposal,
    check_out,
    codes,
    decide,
    execute,
    fresh,
    hold,
    occ_rev,
    place,
    register,
    stored,
)

pytestmark = pytest.mark.django_db

REASON = "Aliquoting for the assay run"
DESTINATION = "Processing bench 2"


def weasyprint_or_skip():
    try:
        import weasyprint  # noqa: F401
    except OSError as exc:
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            raise
        pytest.skip(f"WeasyPrint native libraries unavailable: {str(exc)[:80]}")


def stamp(value):
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M:%S")


def row(specimen, confirmed=True):
    specimen = fresh(specimen)
    return services.CheckOutRow(
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        confirmed=confirmed,
    )


def batch(actor, rows, recipient=None, occurred_at=None):
    return services.check_out_specimens(
        actor=actor,
        rows=rows,
        recipient_id=(recipient or actor).pk,
        destination=DESTINATION,
        occurred_at=occurred_at or ago(100),
        reason=REASON,
    )


def checked_out(specimen):
    return fresh(specimen).open_checkout_id is not None


def no_checkout_recorded(*specimens):
    return not CustodyEvent.objects.filter(
        specimen__in=specimens, kind=CustodyEvent.Kind.CHECK_OUT
    ).exists()


def url(name, ids):
    return reverse(name, query=[("id", str(getattr(s, "pk", s))) for s in ids])


def post_data(page, **changes):
    """The check-out form as rendered (selection, revisions, ticks) plus `changes`."""
    form, rows = page.context["form"], page.context["formset"]
    data = {
        "id": form["id"].value() or [],
        "recipient": str(form["recipient"].value() or ""),
        "destination": DESTINATION,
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
        if item["confirmed"].value():
            data[f"rows-{index}-confirmed"] = "on"
    data.update(changes)
    return data


def tick_all(page, **changes):
    total = len(page.context["formset"].forms)
    return post_data(page, **{f"rows-{i}-confirmed": "on" for i in range(total)}, **changes)


# --- service --------------------------------------------------------------------------------


def test_one_save_records_an_ordinary_check_out_for_each_confirmed_specimen(people, world):
    tech, taker = people["technician"], people["technician2"]
    specimens = [stored(tech, world, label) for label in ("A1", "A2", "A3")]
    when = ago(100)
    taken = batch(tech, [row(s) for s in specimens], recipient=taker, occurred_at=when)
    assert [s.pk for s in taken] == [s.pk for s in specimens]
    for specimen in specimens:
        specimen = fresh(specimen)
        assert specimen.occupancy.position_id is None and specimen.custodian_id == taker.pk
        # Its own custody event, with the batch's one time, actor, taker, destination and reason.
        event = specimen.custody.get(kind=CustodyEvent.Kind.CHECK_OUT)
        assert specimen.open_checkout_id == event.pk
        assert (event.occurred_at, event.actor_id, event.reason) == (when, tech.pk, REASON)
        assert (event.to_custodian_id, event.destination) == (taker.pk, DESTINATION)
        assert event.move_event.members.get().occupancy_id == specimen.occupancy_id
        assert AuditEvent.objects.filter(
            action="specimens.specimen_checked_out", object_id=str(specimen.pk)
        ).exists()
    assert MoveEvent.objects.filter(kind="check_out").count() == 3


def test_an_unconfirmed_specimen_stops_the_batch_and_is_named(people, world):
    tech = people["technician"]
    one, two, three = (stored(tech, world, label) for label in ("A1", "A2", "A3"))
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(one), row(two, confirmed=False), row(three)])
    assert set(caught.value.error_dict) == {str(two.pk)}
    assert codes(caught.value) == {"not_confirmed"}
    message = " ".join(caught.value.error_dict[str(two.pk)][0].messages)
    assert fresh(two).accession in message and "not confirmed" in message
    assert not any(checked_out(s) for s in (one, two, three))
    assert no_checkout_recorded(one, two, three)


@pytest.mark.parametrize("scope", ["use", "all_use"])
def test_a_use_hold_refuses_the_batch(people, world, scope):
    tech, manager = people["technician"], people["manager"]
    free, held = stored(tech, world, "A1"), stored(tech, world, "A2")
    hold(manager, held, scope=scope)
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(free), row(held)])
    assert set(caught.value.error_dict) == {str(held.pk)}
    assert codes(caught.value) == {"held"}
    assert fresh(held).accession in " ".join(caught.value.messages)
    assert no_checkout_recorded(free, held)


def test_a_disposal_hold_does_not_block_check_out(people, world):
    tech, manager = people["technician"], people["manager"]
    specimen = stored(tech, world, "A1")
    hold(manager, specimen, scope="disposal")
    batch(tech, [row(specimen)])
    assert checked_out(specimen)


def test_an_open_check_out_refuses_the_batch(people, world):
    tech = people["technician"]
    free, out = stored(tech, world, "A1"), stored(tech, world, "A2")
    stale = row(out)
    check_out(tech, out, tech, occurred_at=ago(150))
    current = row(out)  # even with current revisions, an open check-out is refused
    for candidate in (stale, current):
        with pytest.raises(ValidationError) as caught:
            batch(tech, [row(free), candidate])
        assert set(caught.value.error_dict) == {str(out.pk)}
    assert codes(caught.value) == {"invalid_transition"}
    assert "already checked out" in " ".join(caught.value.messages)
    assert not checked_out(free)


def test_a_disposed_specimen_refuses_the_batch(people, world):
    tech, approver = people["technician"], people["approver"]
    free, gone = stored(tech, world, "A1"), stored(tech, world, "A2")
    request = ask_disposal(tech, gone)
    decide(approver, request)
    execute(tech, request)
    assert fresh(gone).status == Specimen.Status.DISPOSED
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(free), row(gone)])
    assert set(caught.value.error_dict) == {str(gone.pk)}
    assert "disposed" in " ".join(caught.value.messages)
    assert no_checkout_recorded(free, gone)


def test_a_change_after_selection_is_caught_and_named(people, world):
    tech, manager = people["technician"], people["manager"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "A2")
    seen = [row(one), row(two)]
    hold(manager, two, scope="use")  # another session, between selection and save
    with pytest.raises(ValidationError) as caught:
        batch(tech, seen)
    assert set(caught.value.error_dict) == {str(two.pk)}
    assert codes(caught.value) == {"stale_revision"}
    assert fresh(two).accession in " ".join(caught.value.messages)
    assert no_checkout_recorded(one, two)


def test_every_specimen_that_stopped_the_batch_is_named(people, world):
    tech, manager = people["technician"], people["manager"]
    ok, missing, held = (stored(tech, world, label) for label in ("A1", "A2", "A3"))
    hold(manager, held, scope="use")
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(ok), row(missing, confirmed=False), row(held)])
    assert set(caught.value.error_dict) == {str(missing.pk), str(held.pk)}
    assert codes(caught.value) == {"not_confirmed", "held"}
    assert not checked_out(ok)


def test_batch_level_checks(people, world):
    tech = people["technician"]
    specimen = stored(tech, world, "A1")
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(specimen)] * (services.MAX_BATCH + 1))
    assert "at most 200" in " ".join(caught.value.messages)
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(specimen), row(specimen)])
    assert "more than once" in " ".join(caught.value.messages)
    with pytest.raises(ValidationError) as caught:
        batch(tech, [])
    assert codes(caught.value) == {"required"}
    with pytest.raises(ValidationError) as caught:
        batch(tech, [row(specimen)], recipient=people["nobody"])
    assert "recipient_id" in caught.value.error_dict
    with pytest.raises(ValidationError) as caught:
        services.check_out_specimens(
            actor=tech,
            rows=[row(specimen)],
            recipient_id=tech.pk,
            destination=" ",
            occurred_at=ago(100),
            reason=REASON,
        )
    assert "destination" in caught.value.error_dict
    assert not checked_out(specimen)


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_only_operating_roles_check_out_several(people, world, role):
    specimen = stored(people["technician"], world, "A1")
    with pytest.raises(PermissionDenied):
        batch(people[role], [row(specimen)], recipient=people["technician"])
    with pytest.raises(PermissionDenied):
        pull_list.pull_rows(actor=people[role], specimen_ids=[specimen.pk])
    with pytest.raises(PermissionDenied):
        pull_list.render_pull_list(actor=people[role], specimen_ids=[specimen.pk])
    assert not checked_out(specimen)
    assert not OutputRecord.objects.exists()


# --- pull list ------------------------------------------------------------------------------


def test_pull_list_is_in_walking_order_with_refusals(people, world):
    tech, manager = people["technician"], people["manager"]
    # Selected out of order: box 2 before box 1, C3 before A2, one not in storage.
    loose = register(tech, world)
    b2 = register(tech, world)
    place(tech, b2, world.position("A1", world.box2))
    c3, a2 = stored(tech, world, "C3"), stored(tech, world, "A2")
    hold(manager, a2, scope="all_use")
    rows = pull_list.pull_rows(actor=tech, specimen_ids=[loose.pk, b2.pk, c3.pk, a2.pk])
    assert [r.specimen.pk for r in rows] == [a2.pk, c3.pk, b2.pk, loose.pk]
    assert [r.path["position"]["label"] for r in rows[:3]] == ["A2", "C3", "A1"]
    assert rows[3].path is None and "not in storage" in rows[3].refusal
    assert "all-use hold" in rows[0].refusal
    assert rows[1].refusal == rows[2].refusal == ""


def test_pull_list_bounds_and_unknown_ids(people, world):
    tech = people["technician"]
    with pytest.raises(ValidationError):
        pull_list.pull_rows(actor=tech, specimen_ids=[])
    with pytest.raises(ValidationError):
        pull_list.pull_rows(actor=tech, specimen_ids=["not-a-uuid"])
    with pytest.raises(ValidationError):
        pull_list.pull_rows(actor=tech, specimen_ids=["00000000-0000-4000-8000-000000000000"])
    specimen = stored(tech, world, "A1")
    with pytest.raises(ValidationError) as caught:
        pull_list.pull_ids(
            [specimen.pk] * 1 + [f"00000000-0000-4000-8000-{n:012d}" for n in range(200)]
        )
    assert "at most 200" in " ".join(caught.value.messages)


def test_pull_list_pdf_is_audited_and_records_no_movement(people, world):
    weasyprint_or_skip()
    tech = people["technician"]
    specimens = [stored(tech, world, label) for label in ("B1", "A1")]
    custody = CustodyEvent.objects.count()
    moves = MoveEvent.objects.count()
    revisions = [fresh(s).revision for s in specimens]
    pdf = pull_list.render_pull_list(actor=tech, specimen_ids=[s.pk for s in specimens])
    assert pdf.startswith(b"%PDF")
    record = OutputRecord.objects.get(kind=OutputRecord.Kind.PULL_LIST)
    accessions = [fresh(s).accession for s in reversed(specimens)]  # A1 first: walking order
    assert record.actor_id == tech.pk and record.count == 2
    assert record.details["accessions"] == accessions
    event = AuditEvent.objects.get(action="specimens.pull_list_printed")
    assert event.after["accessions"] == accessions
    assert CustodyEvent.objects.count() == custody and MoveEvent.objects.count() == moves
    assert [fresh(s).revision for s in specimens] == revisions


def test_pull_list_page_and_pdf_view(client, people, world):
    weasyprint_or_skip()
    tech, manager = people["technician"], people["manager"]
    free, held = stored(tech, world, "B2"), stored(tech, world, "A3")
    hold(manager, held, scope="use")
    client.force_login(tech)
    page = client.get(url("specimens:pull-list", [free, held]))
    assert page.status_code == 200
    assert [r.specimen.pk for r in page.context["rows"]] == [held.pk, free.pk]
    assert "1 cannot be checked out now" in page.text and "active use hold" in page.text
    assert reverse("specimens:check-out-specimens") in page.text
    assert not OutputRecord.objects.exists()  # viewing the page records nothing
    response = client.get(page.context["pdf_url"])
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert OutputRecord.objects.filter(kind="pull_list").count() == 1
    assert no_checkout_recorded(free, held)
    empty = client.get(reverse("specimens:pull-list"))
    assert empty.status_code == 200 and "Select the specimens to pull" in empty.text


def test_register_offers_the_pull_list_to_operating_roles_only(client, people, world):
    stored(people["technician"], world, "A1")
    button = f'formaction="{reverse("specimens:pull-list")}"'
    client.force_login(people["technician"])
    assert button in client.get(reverse("specimens:specimen-list")).text
    client.force_login(people["viewer"])
    assert button not in client.get(reverse("specimens:specimen-list")).text


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_viewers_are_refused_server_side(client, people, world, role):
    tech = people["technician"]
    specimen = stored(tech, world, "A1")
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", [specimen]))
    data = tick_all(page)
    client.force_login(people[role])
    assert client.get(url("specimens:pull-list", [specimen])).status_code == 403
    assert client.get(url("specimens:pull-list-pdf", [specimen])).status_code == 403
    assert client.get(url("specimens:check-out-specimens", [specimen])).status_code == 403
    response = client.post(reverse("specimens:check-out-specimens"), data)
    assert response.status_code == 403
    assert not checked_out(specimen)
    assert not OutputRecord.objects.exists()


# --- check-out form -------------------------------------------------------------------------


def test_confirm_all_and_check_out_from_the_form(client, people, world):
    tech, taker = people["technician"], people["technician2"]
    specimens = [stored(tech, world, label) for label in ("C1", "A1", "B1")]
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", specimens))
    assert page.status_code == 200
    # Rows in walking order, none ticked to start with.
    shown = [e["specimen"].pk for e in page.context["entries"]]
    assert shown == [specimens[1].pk, specimens[2].pk, specimens[0].pk]
    assert not any(r["confirmed"].value() for r in page.context["formset"].forms)
    response = client.post(
        reverse("specimens:check-out-specimens"), tick_all(page, recipient=str(taker.pk))
    )
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("specimens:pull-list"))
    for specimen in specimens:
        event = fresh(specimen).custody.get(kind=CustodyEvent.Kind.CHECK_OUT)
        assert (event.to_custodian_id, event.destination, event.reason) == (
            taker.pk,
            DESTINATION,
            REASON,
        )
    after = client.get(response["Location"])
    assert "Recorded check-out of 3 specimens" in after.text


def test_an_unticked_specimen_is_named_and_nothing_is_saved(client, people, world):
    tech = people["technician"]
    specimens = [stored(tech, world, label) for label in ("A1", "A2", "A3")]
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", specimens))
    data = tick_all(page)
    del data["rows-1-confirmed"]
    response = client.post(reverse("specimens:check-out-specimens"), data)
    assert response.status_code == 422
    missing = fresh(specimens[1]).accession
    assert f"Not confirmed as taken: {missing}." in response.text
    form_row = response.context["formset"].forms[1]
    assert form_row["confirmed"].errors
    assert no_checkout_recorded(*specimens)
    # The input is kept: the other two are still ticked.
    assert [bool(r["confirmed"].value()) for r in response.context["formset"].forms] == [
        True,
        False,
        True,
    ]


def test_remove_unconfirmed_then_check_out_the_others(client, people, world):
    tech = people["technician"]
    specimens = [stored(tech, world, label) for label in ("A1", "A2", "A3")]
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", specimens))
    data = tick_all(page, destination="Processing bench 4")
    del data["rows-1-confirmed"]
    trimmed = client.post(reverse("specimens:check-out-specimens"), {**data, "leave_out": "1"})
    assert trimmed.status_code == 200
    assert no_checkout_recorded(*specimens)  # removing records nothing
    missing = str(specimens[1].pk)
    kept = [str(s.pk) for s in (specimens[0], specimens[2])]
    # The selection stays whole; the unticked specimen is listed as left out, without a row.
    assert trimmed.context["form"]["id"].value() == [str(s.pk) for s in specimens]
    assert trimmed.context["form"]["left_out"].value() == [missing]
    assert [str(r["specimen"].value()) for r in trimmed.context["formset"].forms] == kept
    entry = next(e for e in trimmed.context["entries"] if str(e["specimen"].pk) == missing)
    assert entry["left_out"] and entry["row"] is None
    assert "Left out of this check-out: not confirmed as taken." in trimmed.text
    assert trimmed.context["form"]["destination"].value() == "Processing bench 4"
    saved = client.post(
        reverse("specimens:check-out-specimens"),
        {
            **post_data(trimmed, destination="Processing bench 4"),
            "left_out": trimmed.context["form"]["left_out"].value(),
        },
    )
    assert saved.status_code == 302
    assert checked_out(specimens[0]) and checked_out(specimens[2])
    assert not checked_out(specimens[1])
    assert fresh(specimens[0]).custody.get(kind="check_out").destination == "Processing bench 4"
    # Back on the whole pull list: two checked out, the one not found still to follow up.
    after = client.get(saved["Location"])
    assert len(after.context["rows"]) == 3 and after.context["out_count"] == 2
    assert after.context["available"] == 1 and after.context["blocked_count"] == 0


def test_removing_with_nothing_ticked_keeps_every_row(client, people, world):
    tech = people["technician"]
    specimens = [stored(tech, world, label) for label in ("A1", "A2")]
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", specimens))
    response = client.post(reverse("specimens:check-out-specimens"), post_data(page, leave_out="1"))
    assert response.status_code == 422
    assert "No specimen is ticked as taken" in response.text
    assert len(response.context["formset"].forms) == 2
    assert no_checkout_recorded(*specimens)


def test_ineligible_rows_are_disabled_with_the_reason(client, people, world):
    tech, manager = people["technician"], people["manager"]
    free, held, out = (stored(tech, world, label) for label in ("A1", "A2", "A3"))
    hold(manager, held, scope="all_use")
    check_out(tech, out, tech, occurred_at=ago(150))
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", [free, held, out]))
    entries = {e["specimen"].pk: e for e in page.context["entries"]}
    assert entries[free.pk]["row"] is not None and entries[free.pk]["refusal"] == ""
    assert entries[held.pk]["row"] is None and "all-use hold" in entries[held.pk]["refusal"]
    assert entries[out.pk]["row"] is None and "already checked out" in entries[out.pk]["refusal"]
    assert "Not available: " in page.text
    assert len(page.context["formset"].forms) == 1
    saved = client.post(reverse("specimens:check-out-specimens"), tick_all(page))
    assert saved.status_code == 302
    assert checked_out(free) and not checked_out(held)
    only_ineligible = client.get(url("specimens:check-out-specimens", [held]))
    assert only_ineligible.context["blocked"].startswith("None of the selected specimens")


def test_a_change_after_opening_names_the_specimen_and_keeps_the_input(client, people, world):
    tech, manager = people["technician"], people["manager"]
    one, two = stored(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", [one, two]))
    hold(manager, two, scope="use")  # another session, after the form opened
    response = client.post(reverse("specimens:check-out-specimens"), tick_all(page))
    assert response.status_code == 422
    assert f"These specimens stopped it: {fresh(two).accession}." in response.text
    assert no_checkout_recorded(one, two)


@pytest.mark.parametrize("value", ["outside", "not-a-uuid", ""])
def test_a_row_outside_the_selection_is_refused_with_a_message(client, people, world, value):
    tech = people["technician"]
    one, other = stored(tech, world, "A1"), stored(tech, world, "A2")
    client.force_login(tech)
    page = client.get(url("specimens:check-out-specimens", [one]))
    data = tick_all(page)
    data.update(
        {
            "rows-TOTAL_FORMS": "2",
            "rows-1-specimen": str(other.pk) if value == "outside" else value,
            "rows-1-expected_revision": str(fresh(other).revision),
            "rows-1-expected_occupancy_revision": str(occ_rev(other)),
            "rows-1-confirmed": "on",
        }
    )
    response = client.post(reverse("specimens:check-out-specimens"), data)
    assert response.status_code == 422
    assert "A row is not one of the selected specimens" in response.text
    assert len(response.context["formset"].forms) == 1
    assert no_checkout_recorded(one, other)


def test_more_than_200_selected_is_refused_by_the_form(client, people, world):
    tech = people["technician"]
    specimen = stored(tech, world, "A1")
    client.force_login(tech)
    ids = [specimen.pk] + [f"00000000-0000-4000-8000-{n:012d}" for n in range(200)]
    page = client.get(url("specimens:check-out-specimens", ids))
    assert page.status_code == 200
    assert "at most 200" in page.context["blocked"]
