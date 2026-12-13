"""The distribution demo seed runs through the services after the other demo seeds, once."""

from datetime import timedelta

import pytest
from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

from accounts.models import User
from accounts.roles import can_decide_requests
from core.models import AuditEvent
from distribution.models import (
    Agreement,
    Allocation,
    Consent,
    Institution,
    Investigator,
    Shipment,
    ShipmentReceipt,
    SpecimenRequest,
    SpecimenReturn,
    Study,
)
from distribution.seed import seed_distribution, seed_full_distribution
from specimens.models import Specimen

pytestmark = pytest.mark.django_db


def test_seed_after_the_demo_seed_walks_the_journey_once(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-demo-password-1")
    call_command("seed_demo", stdout=None)
    manager = User.objects.get(username="demo_manager")
    technician = User.objects.get(username="demo_technician")
    assert seed_distribution(manager=manager, technician=technician) in (True, False)
    counts = (SpecimenRequest.objects.count(), Allocation.objects.count())
    assert seed_distribution(manager=manager, technician=technician) is False
    assert (SpecimenRequest.objects.count(), Allocation.objects.count()) == counts

    assert can_decide_requests(manager)
    assert not any(can_decide_requests(u) for u in User.objects.exclude(pk=manager.pk))
    assert Study.objects.get(code="DEMO-STUDY").consent_basis == "records"
    assert Consent.objects.get(participant__code="P-000123").status == "consented"
    assert Agreement.objects.get(institution__code="EXU").status == "executed"
    assert set(SpecimenRequest.objects.values_list("status", flat=True)) == {
        "approved",
        "submitted",
    }
    shipment = Shipment.objects.get()
    assert shipment.state == "received"
    assert ShipmentReceipt.objects.get().exceptions.get().outcome == "thawed"
    returned = SpecimenReturn.objects.get()
    assert not returned.reviews.exists()
    assert Specimen.objects.filter(status="distributed").count() == 1
    assert Allocation.objects.filter(state="allocated").count() == 0
    assert shipment.items.count() == 2
    # The tube the DEMO aliquots came from stays where the specimens demo left it.
    parent = Specimen.objects.filter(children__isnull=False).distinct().get()
    assert parent.status == "available" and parent.quantity_on_hand == 1
    assert parent.occupancy.position.box.code == "BOX-001"
    assert not Allocation.objects.filter(specimen=parent).exists()


def test_full_seed_adds_governance_and_a_packed_shipment_once(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-demo-password-1")
    call_command("seed_demo", "--full", stdout=None)
    manager = User.objects.get(username="demo_manager")
    technician = User.objects.get(username="demo_technician")
    admin = User.objects.get(username="demo_admin")
    seed_full_distribution(manager=manager, technician=technician, admin=admin)
    assert seed_full_distribution(manager=manager, technician=technician, admin=admin) is False
    study_a = Study.objects.get(code="STUDY-A")
    assert study_a.consents.filter(status="withdrawn").count() == 1
    assert study_a.consents.filter(status="refused").count() == 1
    assert Study.objects.get(code="STUDY-B").consent_basis == "determination"
    assert Shipment.objects.filter(state="packed").count() == 1
    assert (
        study_a.consents.filter(
            status="consented", current_record__expires_on=timezone.localdate() + timedelta(days=30)
        ).count()
        == 1
    )
    assert SpecimenRequest.objects.filter(status="approved", allocations__isnull=True).count() == 1


def _created(obj):
    """When the record's first audit event says it was recorded."""
    return (
        AuditEvent.objects.filter(object_type=obj._meta.label_lower, object_id=str(obj.pk))
        .order_by("occurred_at")
        .values_list("occurred_at", flat=True)
        .first()
    )


def _executed(agreement):
    return (
        AuditEvent.objects.filter(
            object_type="distribution.agreement",
            object_id=str(agreement.pk),
            action="distribution.agreement_executed",
        )
        .values_list("occurred_at", flat=True)
        .first()
    )


def _references(event):
    """The records a backdated action uses, and the time each must be recorded by: (label,
    record, audit time). Shared catalogue entries (scope categories, specimen types) and the demo
    accounts come from the earlier seeds at the seed's own time (distribution.seed)."""
    obj = apps.get_model(event.object_type).objects.get(pk=event.object_id)
    if isinstance(obj, SpecimenRequest):
        used = [obj.investigator, obj.institution, *obj.studies.all()]
        used += [item.study for item in obj.items.all() if item.study_id]
        found = [(str(r), _created(r)) for r in used]
        if event.action == "distribution.request_agreement_linked":
            found += [(f"{obj.agreement} created", _created(obj.agreement))]
            found += [(f"{obj.agreement} executed", _executed(obj.agreement))]
        return found
    if isinstance(obj, Agreement):
        used = [obj.institution, *([obj.investigator] if obj.investigator_id else [])]
        return [(str(r), _created(r)) for r in used]
    if isinstance(obj, Investigator):
        return [(str(obj.institution), _created(obj.institution))]
    if isinstance(obj, Study | Institution):
        return []
    raise AssertionError(f"Backdated {event.action} on {event.object_type}: say what it uses.")


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh-full", "minimal-to-full"])
def test_backdated_history_never_uses_a_record_before_it_was_recorded(monkeypatch, upgrade):
    """Each action the full seed backdates (distribution.seed._recorded_at) happens after the
    audited creation of the institution, investigator, study and agreement it refers to, and
    after the agreement's execution when it links one."""
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-demo-password-1")
    if upgrade:
        call_command("seed_demo", stdout=None)
    earlier = set(AuditEvent.objects.values_list("pk", flat=True))
    started = timezone.now()
    call_command("seed_demo", "--full", stdout=None)
    # Events this seed recorded with a time before it started: its backdated history.
    history = list(
        AuditEvent.objects.filter(occurred_at__lt=started)
        .exclude(pk__in=earlier)
        .order_by("occurred_at")
    )
    assert {e.object_type for e in history} >= {
        "distribution.specimenrequest",
        "distribution.agreement",
        "distribution.study",
        "distribution.institution",
        "distribution.investigator",
    }
    linked = [e for e in history if e.action == "distribution.request_agreement_linked"]
    assert linked, "the timed dispatch's request links its agreement in the past"
    for event in history:
        for label, recorded in _references(event):
            assert recorded is not None and recorded <= event.occurred_at, (
                f"{event.action} on {event.object_type} {event.object_id} at "
                f"{event.occurred_at:%Y-%m-%d %H:%M} uses {label}, recorded "
                f"{recorded and f'{recorded:%Y-%m-%d %H:%M}'}"
            )
    # Seeding again adds nothing.
    count = AuditEvent.objects.count()
    call_command("seed_demo", "--full", stdout=None)
    assert AuditEvent.objects.count() == count
