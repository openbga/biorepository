"""Specimens linked to the incoming shipment they arrived in (specimens.arrivals)."""

import re
from datetime import timedelta
from html import unescape

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.audit import events_for
from core.models import AuditEvent
from distribution import incoming_services
from distribution.incoming_models import IncomingShipment, IncomingShipmentSpecimen
from distribution.incoming_views import history_changes
from distribution.models import Institution
from specimens import arrivals, importing
from specimens import services as specimen_services
from specimens.models import ImportCommit, Specimen
from specimens.tests.conftest import registration

from .helpers import fast_password_hashing  # noqa: F401

pytestmark = pytest.mark.django_db

ROW = "R{n},PLASMA,CRYOVIAL-2ML,1.5,mL,2026-01-01T09:00:00Z,,,P-000123,DEMO,,,0"


def receive(actor, institution, *, expected=3, received=3):
    return incoming_services.record_incoming_shipment(
        actor=actor,
        institution=institution,
        sender_reference="DEMO-MANIFEST-02",
        received_at=timezone.now() - timedelta(hours=1),
        received_by_name="Example Receiver",
        packages_expected=1,
        packages_received=1,
        specimens_expected=expected,
        specimens_received=received,
        package_condition="as_expected",
        container_condition="as_expected",
        refrigerant_on_arrival="adequate",
    )


def close(shipment):
    """Closing arrives with verification (#131); set the stored status directly until then."""
    IncomingShipment.objects.filter(pk=shipment.pk).update(status=IncomingShipment.Status.CLOSED)
    shipment.refresh_from_db()
    return shipment


@pytest.fixture
def institution(people):
    return Institution.objects.create(
        code="DEMO-SITE", name="Synthetic collection site", created_by=people["manager"]
    )


@pytest.fixture
def shipment(people, institution):
    return receive(people["technician"], institution)


def register(actor, world, shipment_id, **kwargs):
    return specimen_services.register_specimen(
        actor=actor,
        data=registration(world, **kwargs),
        occurred_at=timezone.now() - timedelta(minutes=5),
        reason="Received from the collection site",
        incoming_shipment_id=shipment_id,
    )


def validate(actor, count):
    rows = [ROW.format(n=n) for n in range(1, count + 1)]
    content = ("\n".join([",".join(importing.COLUMNS), *rows]) + "\n").encode()
    return importing.validate_import(actor=actor, csv_bytes=content, filename="site-shipment.csv")


def form_data(people, world, **extra):
    stamp = (timezone.now() - timedelta(minutes=30)).isoformat()
    return {
        "specimen_type": world.plasma.pk,
        "container_type": world.cryovial.pk,
        "quantity": "1.50",
        "unit": world.ml.pk,
        "collected_at": (timezone.now() - timedelta(hours=2)).isoformat(),
        "occurred_at": stamp,
        "baseline_unknown": "on",
        "custodian": people["technician"].pk,
        "reason": "Received for storage",
        **extra,
    }


def text(response):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", response.text)))


# --- registration by hand -------------------------------------------------------------------


def test_registration_names_the_open_shipment_and_both_records_show_it(
    client, people, world, shipment
):
    tech = people["technician"]
    client.force_login(tech)
    create = reverse("specimens:specimen-create")
    page = client.get(create, {"incoming_shipment": shipment.pk})
    assert page.context["form"][arrivals.FIELD].value() == str(shipment.pk)
    assert f"{shipment.number} · Synthetic collection site · DEMO-MANIFEST-02" in unescape(
        page.text
    )

    response = client.post(create, form_data(people, world, incoming_shipment=shipment.pk))
    assert response.status_code == 302, response.context["form"].errors
    specimen = Specimen.objects.get()
    link = IncomingShipmentSpecimen.objects.get()
    assert (link.shipment, link.specimen, link.import_batch, link.linked_by) == (
        shipment,
        specimen,
        None,
        tech,
    )
    event = events_for(shipment).get(action="distribution.incoming_specimens_linked")
    assert event.actor == tech
    assert event.before == {"specimens_registered": 0}
    assert event.after == {
        "specimens_registered": 1,
        "specimens": [specimen.accession],
    }
    assert ("Specimens", "", specimen.accession) in history_changes(event)

    for person in ("technician", "viewer"):
        client.force_login(people[person])
        record = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
        detail = reverse("distribution:incoming-shipment-detail", args=[shipment.pk])
        assert f'href="{detail}">{shipment.number}</a>' in record.text
        assert "Incoming shipment" in text(record)
        receipt = client.get(detail)
        assert receipt.status_code == 200
        body = text(receipt)
        assert "1 registered from this shipment · 3 expected · 3 received" in body
        assert specimen.accession in body and "Registration" in body
        assert "Specimens registered from it" in body


def test_registration_without_a_shipment_works_as_before(client, people, world, shipment):
    client.force_login(people["technician"])
    response = client.post(reverse("specimens:specimen-create"), form_data(people, world))
    assert response.status_code == 302
    specimen = Specimen.objects.get()
    assert not IncomingShipmentSpecimen.objects.exists()
    record = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
    detail = reverse("distribution:incoming-shipment-detail", args=[shipment.pk])
    assert detail not in record.text


def test_a_failed_registration_leaves_no_link(client, people, world, shipment):
    tech = people["technician"]
    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError) as exc:
        register(tech, world, shipment.pk, collected_at=timezone.now() + timedelta(hours=1))
    assert arrivals.FIELD not in exc.value.message_dict
    client.force_login(tech)
    late = (timezone.now() + timedelta(days=1)).isoformat()
    response = client.post(
        reverse("specimens:specimen-create"),
        form_data(people, world, incoming_shipment=shipment.pk, occurred_at=late),
    )
    assert response.status_code == 422
    assert response.context["form"][arrivals.FIELD].value() == str(shipment.pk)
    assert not Specimen.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()
    assert AuditEvent.objects.count() == before


def test_a_shipment_that_is_not_open_is_refused_and_registers_nothing(
    client, people, world, shipment
):
    tech = people["technician"]
    close(shipment)
    assert incoming_services.open_shipment_choices(tech) == []
    with pytest.raises(ValidationError) as exc:
        register(tech, world, shipment.pk)
    assert exc.value.message_dict[arrivals.FIELD] == [
        f"{shipment.number} is closed. Name an open incoming shipment, or leave it empty."
    ]
    with pytest.raises(ValidationError) as exc:
        register(tech, world, 999999)
    assert arrivals.FIELD in exc.value.message_dict

    client.force_login(tech)
    response = client.post(
        reverse("specimens:specimen-create"),
        form_data(people, world, incoming_shipment=shipment.pk),
    )
    assert response.status_code == 422
    assert set(response.context["form"].errors) == {arrivals.FIELD}
    assert not Specimen.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()


def test_the_closed_check_runs_under_the_lock_after_the_form_was_valid(
    client, people, world, shipment, monkeypatch
):
    """The form listed the shipment as open; it closed before the service locked it."""
    client.force_login(people["technician"])
    real = incoming_services.link_specimens

    def closing_first(actor, shipment_id, specimens, **kwargs):
        close(shipment)
        return real(actor, shipment_id, specimens, **kwargs)

    hook = arrivals.ARRIVALS[0]
    monkeypatch.setattr(
        arrivals,
        "ARRIVALS",
        [arrivals.Arrivals(open_choices=hook.open_choices, link=closing_first, shown=hook.shown)],
    )
    response = client.post(
        reverse("specimens:specimen-create"),
        form_data(people, world, incoming_shipment=shipment.pk),
    )
    assert response.status_code == 422
    assert "is closed" in " ".join(response.context["form"].errors[arrivals.FIELD])
    assert not Specimen.objects.exists()


# --- import commit --------------------------------------------------------------------------


def test_import_commit_links_every_row_and_the_receipt_lists_them(client, people, world, shipment):
    tech = people["technician"]
    batch = validate(tech, 3)
    client.force_login(tech)
    detail = reverse("specimens:import-detail", args=[batch.pk])
    page = client.get(detail)
    assert f'<option value="{shipment.pk}"' in page.text
    response = client.post(
        reverse("specimens:import-commit", args=[batch.pk]),
        {
            "expected_sha256": batch.sha256,
            "reason": "Partner site delivery",
            "incoming_shipment": shipment.pk,
        },
    )
    assert response.status_code == 302
    commit = ImportCommit.objects.get(batch=batch)
    links = list(IncomingShipmentSpecimen.objects.order_by("pk"))
    assert [str(link.specimen_id) for link in links] == commit.specimen_ids
    assert {(link.shipment_id, link.import_batch_id) for link in links} == {(shipment.pk, batch.pk)}
    committed = AuditEvent.objects.get(action="specimens.import_committed")
    assert committed.after["incoming_shipment"] == shipment.number
    linked = events_for(shipment).get(action="distribution.incoming_specimens_linked")
    assert linked.after["specimens_registered"] == 3
    assert linked.after["import"] == "site-shipment.csv"

    receipt = client.get(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    body = text(receipt)
    assert "3 registered from this shipment · 3 expected · 3 received" in body
    assert "Import site-shipment.csv" in body
    assert reverse("specimens:import-detail", args=[batch.pk]) in receipt.text
    client.force_login(people["viewer"])
    viewed = client.get(reverse("distribution:incoming-shipment-detail", args=[shipment.pk]))
    assert "Import site-shipment.csv" in text(viewed)
    assert reverse("specimens:import-detail", args=[batch.pk]) not in viewed.text
    assert "?incoming_shipment=" not in viewed.text


def test_import_commit_refuses_a_shipment_that_is_not_open(people, world, shipment):
    tech = people["technician"]
    batch = validate(tech, 2)
    close(shipment)
    with pytest.raises(ValidationError) as exc:
        importing.commit_import(
            actor=tech,
            batch_id=batch.pk,
            expected_sha256=batch.sha256,
            reason="Partner site delivery",
            incoming_shipment_id=shipment.pk,
        )
    assert "is closed" in " ".join(exc.value.messages)
    assert not Specimen.objects.exists()
    assert not ImportCommit.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()


def test_import_commit_page_reports_a_shipment_closed_since_it_opened(
    client, people, world, shipment
):
    tech = people["technician"]
    batch = validate(tech, 1)
    close(shipment)
    client.force_login(tech)
    response = client.post(
        reverse("specimens:import-commit", args=[batch.pk]),
        {"expected_sha256": batch.sha256, "reason": "Delivery", "incoming_shipment": shipment.pk},
        follow=True,
    )
    assert "Choose an open incoming shipment. That one is not open now." in text(response)
    assert not ImportCommit.objects.exists()


def test_a_failure_after_linking_rolls_back_the_import_and_its_links(
    people, world, shipment, monkeypatch
):
    tech = people["technician"]
    batch = validate(tech, 2)

    def failing(**kwargs):
        if kwargs["action"] == "specimens.import_committed":
            raise RuntimeError("audit store unavailable")
        return AuditEvent.objects.create(
            actor=kwargs["actor"],
            action=kwargs["action"],
            object_type=kwargs["obj"]._meta.label_lower,
            object_id=str(kwargs["obj"].pk),
            before=kwargs.get("before") or {},
            after=kwargs.get("after") or {},
        )

    monkeypatch.setattr(importing, "record_event", failing)
    with pytest.raises(RuntimeError):
        importing.commit_import(
            actor=tech,
            batch_id=batch.pk,
            expected_sha256=batch.sha256,
            reason="Partner site delivery",
            incoming_shipment_id=shipment.pk,
        )
    assert not Specimen.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()
    assert not events_for(shipment).filter(action="distribution.incoming_specimens_linked")


# --- authorization --------------------------------------------------------------------------


def test_viewers_are_refused_server_side(client, people, world, shipment):
    viewer = people["viewer"]
    assert incoming_services.open_shipment_choices(viewer) == []
    with pytest.raises(PermissionDenied), transaction.atomic():
        incoming_services.link_specimens(viewer, shipment.pk, [])
    with pytest.raises(PermissionDenied):
        register(viewer, world, shipment.pk)
    batch = validate(people["technician"], 1)
    client.force_login(viewer)
    create = reverse("specimens:specimen-create")
    assert client.get(create, {"incoming_shipment": shipment.pk}).status_code == 403
    assert (
        client.post(create, form_data(people, world, incoming_shipment=shipment.pk)).status_code
        == 403
    )
    commit = reverse("specimens:import-commit", args=[batch.pk])
    data = {"expected_sha256": batch.sha256, "reason": "x", "incoming_shipment": shipment.pk}
    assert client.post(commit, data).status_code == 403
    assert not Specimen.objects.exists()
    assert not IncomingShipmentSpecimen.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_linking_needs_the_registration_transaction(people, shipment):
    with pytest.raises(RuntimeError):
        incoming_services.link_specimens(people["technician"], shipment.pk, [])


def test_without_the_shipment_owner_the_field_is_absent_and_a_named_one_refused(
    client, people, world, shipment, monkeypatch
):
    monkeypatch.setattr(arrivals, "ARRIVALS", [])
    client.force_login(people["technician"])
    page = client.get(reverse("specimens:specimen-create"))
    assert arrivals.FIELD not in page.context["form"].fields
    with pytest.raises(ValidationError) as exc:
        register(people["technician"], world, shipment.pk)
    assert arrivals.FIELD in exc.value.message_dict
    assert register(people["technician"], world, None).accession
