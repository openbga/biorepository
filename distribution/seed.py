"""Synthetic demo distribution records, created through the services and idempotent by codes.

`seed_distribution` runs after the specimens and equipment demo seeds (`seed_demo`). With
obviously fake data it walks the distribution journey: scope categories, study DEMO-STUDY
governing collection DEMO under consent records, broad consent form DEMO-BROAD v1, participant
P-000123's consent (COMMERCIAL refused), institution EXU and investigator INV-001, an executed
material transfer agreement with a generated one-page synthetic PDF, a request created and
submitted by the technician and approved by the manager (who receives the explicit request
decision permission here, once), the stored DEMO specimens the gate allows (two after the
specimens demo; never the tube the aliquots came from) allocated, picked, packed (checked by
the manager), dispatched, the receipt recorded with one thawed vial, one returned and awaiting
review; and a second request awaiting a decision. Recognised by study DEMO-STUDY.

`seed_full_distribution` (for `seed_demo --full`, after the full specimens story) adds STUDY-A
governing COH-A under consent records (one participant withdrawn with holds, one refused),
STUDY-B governing COH-B under a study-level determination, PILOT left ungoverned, a second
institution with an agreement expiring within 60 days and a shipment packed awaiting dispatch
(one more tube of its request was marked not found at its location during picking).
One current consent expires in 30 days and another approved request, for Cohort A plasma, awaits
its first allocation.
For Repository indicators it adds request decisions spread over the last six months (approvals,
rejections and returns for changes, each request ending rejected or closed) and a STUDY-B request
approved days before its shipment is dispatched. Those earlier steps run through the services
under `recorded_at` (core.demo_clock), so their history reads as if recorded on those days, and
so do the records they refer to (the second institution, its investigator, STUDY-B and the
agreement), recorded before their first use (PARTIES_DAYS, AGREEMENT_DAYS). The demo accounts
and the shared catalogue entries (specimen types, scope categories) are recorded FOUNDED_DAYS
back when first created (seed_foundation, seed_demo), before all of it; existing records keep
their history.
The backdated requests are created before the present-day ones, so numbers follow time.
Recognised by study STUDY-A.

Nothing here is a real agreement, consent or person. Accessions are whatever the specimens seed
produced; nothing assumes a number.
"""

from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from core.demo_clock import FOUNDED_DAYS, recorded_at
from specimens import services as specimen_services
from specimens.models import (
    Collection,
    Participant,
    QuantityUnit,
    Specimen,
    SpecimenContainerType,
    SpecimenType,
)
from specimens.services import Registration
from storage.models import Occupancy

from . import queries, services
from .incoming_services import (
    close_incoming_shipment,
    record_discrepancy,
    record_incoming_shipment,
    record_verification,
    resolve_discrepancy,
)
from .models import (
    ConsentForm,
    ConsentScopeCategory,
    Institution,
    Investigator,
    ShipmentItem,
    Study,
)

CATEGORIES = (
    ("GENERAL", "General research use", True),
    ("GENETIC", "Genetic research, including whole genome sequencing", True),
    ("COMMERCIAL", "Commercial use", True),
    ("EXTERNAL", "Sharing with researchers outside the repository", True),
    ("RECONTACT", "Re-contact about future research", False),
)
DEMO_REASON = "Synthetic demonstration data"

# Earlier requests for Repository indicators: (days before the seed it was first submitted, the
# steps that follow as (hours after the previous step, action)). Every request ends final.
DECISION_HISTORY = (
    (172, ((98, "approve"), (72, "close"))),
    (141, ((30, "return"), (48, "submit"), (77, "approve"), (2, "close"))),
    (118, ((216, "reject"),)),
    (96, ((68, "approve"), (24, "close"))),
    (71, ((144, "return"), (24, "submit"), (27, "approve"), (1, "close"))),
    (49, ((290, "reject"),)),
    (34, ((76, "approve"), (2, "close"))),
    (19, ((121, "return"), (50, "submit"), (20, "reject"))),
)
# The records that history refers to are recorded before their first use, through the services
# under `recorded_at`, so the audit trail never shows a record used before it was created: the
# second institution, its investigator and STUDY-B this many days before the seed (before the
# earliest DECISION_HISTORY request), and the second institution's agreement, saved, filed and
# executed AGREEMENT_DAYS before it (before the timed dispatch's request links it).
PARTIES_DAYS = 180
AGREEMENT_DAYS = 20
# The demo accounts and the shared catalogues every request refers to are recorded FOUNDED_DAYS
# (core.demo_clock) before the seed: before PARTIES_DAYS and every backdated step.


def seed_foundation(*, manager):
    """Specimen types and consent scope categories, recorded FOUNDED_DAYS before now when they
    do not exist yet; existing entries (and their history) are left as they are. Run first, so
    the later seeds find them."""
    from specimens.seed import seed_specimen_types

    with recorded_at(timezone.now() - timedelta(days=FOUNDED_DAYS)):
        seed_specimen_types(actor=manager)
        _categories(manager)


def _pdf(text):
    """A minimal one-page PDF stating `text` (ASCII), built without a rendering library."""
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out


def _catalogue(actor, kind, model, code, **values):
    existing = model.objects.filter(code=code).first()
    if existing is not None:
        return existing
    return services.save_distribution_catalogue(
        actor=actor,
        kind=kind,
        object_id=None,
        expected_revision=None,
        values={"code": code, **values},
    )


def _categories(actor):
    return {
        code: _catalogue(actor, "category", ConsentScopeCategory, code, name=name, gates_use=gates)
        for code, name, gates in CATEGORIES
    }


def _study(actor, code, title, collection_code, *, created_at=None, **values):
    """The study, created at `created_at` when given (`recorded_at`), and its collection link,
    recorded now: the specimens seed creates the collections now."""
    study = Study.objects.filter(code=code).first()
    if study is None:
        with recorded_at(created_at) if created_at else nullcontext():
            study = services.save_study(
                actor=actor,
                study_id=None,
                expected_revision=None,
                values={"code": code, "title": title, **values},
            )
    collection = Collection.objects.get(code=collection_code)
    if not study.collection_links.filter(collection=collection, ended_at__isnull=True).exists():
        services.link_collection(
            actor=actor,
            study_id=study.pk,
            expected_revision=study.revision,
            collection_id=collection.pk,
            reason=f"{collection_code} governed under {code} ({DEMO_REASON.lower()})",
        )
        study.refresh_from_db()
    return study


def _form(actor, study, code, categories):
    form = ConsentForm.objects.filter(study=study, code=code, version="1").first()
    if form is not None:
        return form
    return services.save_distribution_catalogue(
        actor=actor,
        kind="consent_form",
        object_id=None,
        expected_revision=None,
        values={
            "study": study.pk,
            "code": code,
            "version": "1",
            "title": f"{code} consent form (synthetic)",
            "kind": "broad",
            "categories": [c.pk for c in categories.values()],
        },
    )


def _consent(
    actor,
    participant_code,
    study,
    form,
    categories,
    *,
    refused=(),
    decision="consented",
    expires_on=None,
):
    participant = Participant.objects.get(code=participant_code)
    answers = {}
    if decision == "consented":
        answers = {
            c.pk: ("refused" if code in refused else "permitted") for code, c in categories.items()
        }
    return services.record_consent(
        actor=actor,
        participant_id=participant.pk,
        study_id=study.pk,
        form_id=form.pk,
        decision=decision,
        answers=answers,
        consented_on=timezone.localdate() - timedelta(days=60),
        signer="participant",
        documentation="signed",
        source_reference="Consent binder, demonstration only",
        restrictions="",
        expires_on=expires_on,
        expected_revision=None,
        reason=f"Transcribed from the filed form ({DEMO_REASON.lower()})",
    )


def _parties(actor, code, name, investigator_code, investigator_name, email, phone):
    institution = _catalogue(
        actor,
        "institution",
        Institution,
        code,
        name=name,
        address=f"100 {name} Avenue, Example City (synthetic)",
        country="US",
    )
    investigator = _catalogue(
        actor,
        "investigator",
        Investigator,
        investigator_code,
        name=investigator_name,
        institution=institution.pk,
        email=email,
        phone=phone,
    )
    return institution, investigator


def _agreement(
    actor,
    institution,
    title,
    *,
    expires_in_days,
    reporting_in_days=180,
    data_level="coded",
    executed_days_ago=20,
    today=None,
):
    """An executed agreement, signed and effective `executed_days_ago` before the day it is
    recorded. Its expiry and reporting dates count from `today` (the seed's date), also when it
    is recorded earlier under `recorded_at`."""
    recorded = timezone.localdate()
    today = today or recorded
    agreement = services.save_agreement(
        actor=actor,
        agreement_id=None,
        expected_revision=None,
        values={
            "kind": "mta",
            "title": title,
            "institution": institution.pk,
            "data_level": data_level,
            "end_disposition": "destroy",
            "onward_transfer": "prohibited",
            "permitted_use": "Research use described in the linked requests (synthetic).",
            "provider_reference": "EX-MTA-PROVIDER (synthetic)",
            "reporting_due_on": today + timedelta(days=min(expires_in_days, reporting_in_days)),
        },
        permitted_categories=(),
    )
    upload = SimpleUploadedFile(
        "synthetic-mta.pdf",
        _pdf("Synthetic MTA (demonstration only, not an agreement)"),
        content_type="application/pdf",
    )
    services.add_agreement_document(
        actor=actor,
        agreement_id=agreement.pk,
        kind="executed",
        title="Synthetic MTA (demonstration only, not an agreement)",
        note="Generated by the demonstration seed.",
        upload=upload,
    )
    agreement.refresh_from_db()
    return services.execute_agreement(
        actor=actor,
        agreement_id=agreement.pk,
        expected_revision=agreement.revision,
        executed_on=recorded - timedelta(days=executed_days_ago),
        effective_on=recorded - timedelta(days=executed_days_ago),
        expires_on=today + timedelta(days=expires_in_days),
        document_reference="",
        reason="Signed by both parties (synthetic demonstration)",
    )


def _request(technician, investigator, specimen_type, title, categories, *, count, study=None):
    request = services.save_request(
        actor=technician,
        request_id=None,
        expected_revision=None,
        values={
            "title": title,
            "investigator": investigator.pk,
            "purpose": "Assay development on stored plasma (synthetic demonstration).",
            "ethics_reference": "EX-IRB-0001 (synthetic)",
            "received_via": "email",
            "use_categories": [c.pk for c in categories],
            "studies": [study.pk] if study else [],
        },
        items=(
            services.ItemSpec(
                line=1,
                specimen_type_id=specimen_type.pk,
                count=count,
                study_id=study.pk if study else None,
            ),
        ),
    )
    request.refresh_from_db()
    services.submit_request(
        actor=technician, request_id=request.pk, expected_revision=request.revision
    )
    request.refresh_from_db()
    return request


DECISION_REASONS = {
    "approve": "Within the consented scope (synthetic demonstration)",
    "reject": "Outside the consented scope (synthetic demonstration)",
    "return": "Clarify the number of specimens per participant (synthetic demonstration)",
}


def _decide(manager, request, decision):
    services.decide_request(
        actor=manager,
        request_id=request.pk,
        expected_revision=request.revision,
        submission_number=request.latest_submission,
        decision=decision,
        conditions="Report results to the repository within a year."
        if decision == "approve"
        else "",
        committee_reference="Access committee minute 1 (synthetic)",
        conflicts_note="None declared",
        reason=DECISION_REASONS[decision],
    )
    request.refresh_from_db()
    return request


def _approve(manager, request, agreement):
    _decide(manager, request, "approve")
    services.link_agreement(
        actor=manager,
        request_id=request.pk,
        expected_revision=request.revision,
        agreement_id=agreement.pk,
        reason="Covered by the umbrella MTA",
    )
    request.refresh_from_db()
    return request


def _candidates(request, item, count):
    """The first `count` stored specimens the gate allows for this line.

    Parents of derived specimens stay in storage: the demo sends aliquots and primaries without
    derivations, never the tube the aliquots came from.
    """
    queryset = (
        queries.candidate_queryset(request, item)
        .filter(open_checkout__isnull=True, children__isnull=True)
        .distinct()
    )
    stored = set(
        Occupancy.objects.filter(
            pk__in=queryset.values("occupancy_id"), position__isnull=False
        ).values_list("pk", flat=True)
    )
    rows = [s for s in queryset if s.occupancy_id in stored]
    found = queries.evaluate(request, [s.pk for s in rows], stage="allocate", item=item)
    chosen = []
    for specimen in rows:
        if found[specimen.pk]:
            continue
        if any(
            specimen_services.request_state(r, specimen) in ("pending", "approved")
            for r in specimen.disposals.all()
        ):
            continue
        chosen.append(specimen)
        if len(chosen) == count:
            break
    return chosen


def _allocate(manager, request, count):
    item = request.items.get(line=1)
    chosen = _candidates(request, item, count)
    if not chosen:
        return ()
    rows = services.allocate(
        actor=manager,
        request_id=request.pk,
        expected_revision=request.revision,
        item_id=item.pk,
        choices=tuple(services.Choice(s.pk, s.revision) for s in chosen),
        below_minimum_ok=True,
        occurred_at=timezone.now(),
        reason="Allocated for the approved request (synthetic demonstration)",
    )
    request.refresh_from_db()
    return rows


def _pick(technician, request, allocations, missing=()):
    """Pick the allocations; those in `missing` are marked "Not found at its location"."""
    absent = {allocation.pk for allocation in missing}
    lines = []
    for allocation in allocations:
        specimen = Specimen.objects.get(pk=allocation.specimen_id)
        occupancy = Occupancy.objects.get(pk=specimen.occupancy_id)
        lines.append(
            services.PickLine(
                allocation_id=allocation.pk,
                expected_revision=specimen.revision,
                expected_occupancy_revision=occupancy.revision,
                missing=allocation.pk in absent,
                note="Position empty at retrieval (synthetic)" if allocation.pk in absent else "",
            )
        )
    services.pick(
        actor=technician,
        request_id=request.pk,
        expected_revision=request.revision,
        lines=tuple(lines),
        recipient_id=technician.pk,
        occurred_at=timezone.now(),
        reason="Retrieved for shipment (synthetic demonstration)",
    )
    request.refresh_from_db()


def _pack(technician, manager, request, allocations):
    shipment = services.create_shipment(
        actor=technician, request_id=request.pk, expected_revision=request.revision, values={}
    )
    shipment = services.set_shipment_contents(
        actor=technician,
        shipment_id=shipment.pk,
        expected_revision=shipment.revision,
        allocation_ids=tuple(a.pk for a in allocations),
    )
    return services.pack_shipment(
        actor=technician,
        shipment_id=shipment.pk,
        expected_revision=shipment.revision,
        declaration=services.PackDeclaration(
            temperature_class="minus80c",
            refrigerant="dry_ice",
            dry_ice_kg="5.00",
            classification="exempt_specimen",
            classification_note="As declared by the shipper (synthetic demonstration)",
            package_count=1,
            emergency_contact="Repository duty phone +1 555 0199",
            logger_ids="LOGGER-01 (synthetic)",
            storage_instructions="Store at -80 °C on arrival.",
            include_participant_codes=False,
            training_confirmed=True,
        ),
        checked_by_id=manager.pk,
        occurred_at=timezone.now(),
        reason="Packed on dry ice (synthetic demonstration)",
    )


@transaction.atomic
def seed_visit_plan(*, manager):
    """Plan the visits before the first specimens arrive on a fresh demo."""
    if Study.objects.filter(code="DEMO-STUDY").exists():
        return None
    from specimens.seed import seed_catalogues

    seed_catalogues(actor=manager)
    study = _study(manager, "DEMO-STUDY", "Demonstration study (synthetic)", "DEMO")
    types = SpecimenType.objects.in_bulk(["PLASMA", "BUFFY-COAT"], field_name="code")
    for position, (code, name, offset) in enumerate(
        (("BASE", "Baseline", 0), ("M6", "Month 6", None), ("M12", "Month 12", None)), start=1
    ):
        services.save_study_visit(
            actor=manager,
            study_id=study.pk,
            expected_revision=study.revision,
            code=code,
            name=name,
            position=position,
            day_offset=offset,
            expected={types["PLASMA"].pk: 2, types["BUFFY-COAT"].pk: 1},
            reason=DEMO_REASON,
        )
        study.refresh_from_db()
    return study


@transaction.atomic
def seed_distribution(*, manager, technician, study=None):
    """The first distribution journey; returns True when it added the data."""
    if study is None:
        study = seed_visit_plan(manager=manager)
    if study is None:
        return False
    manager.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="approve_distribution")
    )
    categories = _categories(manager)
    form = _form(manager, study, "DEMO-BROAD", categories)
    _consent(manager, "P-000123", study, form, categories, refused=("COMMERCIAL",))
    institution, investigator = _parties(
        manager,
        "EXU",
        "Example University",
        "INV-001",
        "Example Investigator",
        "investigator@example.invalid",
        "+1 555 0100",
    )
    agreement = _agreement(
        manager, institution, "Umbrella MTA with Example University", expires_in_days=365
    )
    plasma = Specimen.objects.filter(collection__code="DEMO").first().specimen_type
    wanted = [categories["GENERAL"], categories["EXTERNAL"]]
    request = _request(
        technician, investigator, plasma, "Plasma for assay development", wanted, count=3
    )
    request = _approve(manager, request, agreement)
    allocations = _allocate(manager, request, 3)
    if len(allocations) >= 2:
        picked = allocations[:2]
        _pick(technician, request, picked)
        shipment = _pack(technician, manager, request, picked)
        shipment.refresh_from_db()
        services.record_notification(
            actor=technician,
            shipment_id=shipment.pk,
            expected_revision=shipment.revision,
            kind="notified",
            occurred_at=timezone.now(),
            note="Shipping notice sent by email to the investigator (recorded, not sent by the "
            "system).",
        )
        shipment = services.dispatch_shipment(
            actor=technician,
            shipment_id=shipment.pk,
            expected_revision=shipment.revision,
            courier="Example Courier",
            tracking="EX-TRACK-0001",
            handed_to="Courier driver (synthetic)",
            occurred_at=timezone.now(),
            reason="Collected by the courier",
        )
        items = list(ShipmentItem.objects.filter(shipment=shipment).order_by("line"))
        services.record_receipt(
            actor=technician,
            shipment_id=shipment.pk,
            expected_revision=shipment.revision,
            values=services.ReceiptValues(
                received_at=timezone.now(),
                received_by_name="Example Receiving Desk",
                unpacked_by_name="Example Lab Technician",
                condition="discrepancy",
                refrigerant_on_arrival="adequate",
                temperature_note="Dry ice remaining on arrival",
                discrepancies="One vial arrived thawed (synthetic demonstration).",
                received_via="email",
                exceptions=((items[0].pk, "thawed", "Cap loose, contents thawed"),),
            ),
            reason="Recipient's verification email (synthetic)",
        )
        returned = Specimen.objects.get(pk=items[-1].specimen_id)
        services.record_return(
            actor=technician,
            item_id=items[-1].pk,
            expected_revision=returned.revision,
            quantity=items[-1].quantity,
            supplied_text=format(items[-1].quantity.normalize(), "f"),
            thaw_count=None,
            condition="Unopened, returned on dry ice",
            recipient_id=technician.pk,
            occurred_at=timezone.now(),
            reason="Not needed after all (synthetic demonstration)",
        )
    _request(
        technician,
        investigator,
        plasma,
        "Plasma for a pilot genetic study",
        [categories["GENETIC"], categories["EXTERNAL"]],
        count=2,
    )
    return True


@transaction.atomic
def seed_full_distribution(*, manager, technician, admin):
    """The larger demonstration's governance and one packed shipment; returns True when added.

    `admin` records the withdrawal so another manager can reinstate it in the demonstration."""
    seed_distribution(manager=manager, technician=technician)
    if Study.objects.filter(code="STUDY-A").exists():
        return False
    if not Collection.objects.filter(code="COH-A").exists():
        return False
    seeded = timezone.now()
    from specimens.seed import COHORT_A

    categories = {c.code: c for c in ConsentScopeCategory.objects.all()}
    study_a = _study(manager, "STUDY-A", "Cohort A study (synthetic)", "COH-A")
    form_a = _form(manager, study_a, "STUDY-A-MAIN", categories)
    present = set(Participant.objects.filter(code__in=COHORT_A).values_list("code", flat=True))
    codes = [c for c in COHORT_A if c in present]
    for index, code in enumerate(codes[2:]):
        _consent(
            manager,
            code,
            study_a,
            form_a,
            categories,
            refused=("COMMERCIAL",),
            expires_on=timezone.localdate() + timedelta(days=30) if index == 0 else None,
        )
    if len(codes) >= 2:
        _consent(manager, codes[0], study_a, form_a, categories, refused=("COMMERCIAL",))
        _consent(manager, codes[1], study_a, form_a, categories, decision="refused")
        consent = study_a.consents.get(participant__code=codes[0])
        services.withdraw_consent(
            actor=admin,
            consent_id=consent.pk,
            expected_revision=consent.revision,
            kind="no_use",
            effective_on=timezone.localdate(),
            received_via="Letter to the repository (synthetic)",
            occurred_at=timezone.now(),
            reason="Participant asked that their samples are no longer used (synthetic)",
        )
    _study(
        manager,
        "STUDY-B",
        "Cohort B study (synthetic)",
        "COH-B",
        created_at=seeded - timedelta(days=PARTIES_DAYS),
        consent_basis="determination",
        determination_reference="EX-IRB-DET-0001 (synthetic)",
    )
    with recorded_at(seeded - timedelta(days=PARTIES_DAYS)):
        institution, investigator = _parties(
            manager,
            "EXV",
            "Example Valley Institute",
            "INV-002",
            "Second Example Investigator",
            "second.investigator@example.invalid",
            "+1 555 0101",
        )
        # The partner collection site that sends the demonstration's imports, for recording
        # their incoming shipments.
        partner = _catalogue(
            manager,
            "institution",
            Institution,
            "PSITE",
            name="Example Partner Site",
            address="200 Example Partner Site Road, Example City (synthetic)",
            country="US",
        )
    today = timezone.localdate(seeded)
    with recorded_at(seeded - timedelta(days=AGREEMENT_DAYS)):
        agreement = _agreement(
            manager,
            institution,
            "Project MTA with Example Valley Institute",
            expires_in_days=365,
            reporting_in_days=45,
            executed_days_ago=0,
            today=today,
        )
        # Keep an expiry example separate so the project can leave the reporting queue.
        _agreement(
            manager,
            institution,
            "Pilot MTA with Example Valley Institute",
            expires_in_days=45,
            executed_days_ago=0,
            today=today,
        )
        follow_up = _agreement(
            manager,
            institution,
            "Completed cohort B project (synthetic)",
            expires_in_days=365,
            executed_days_ago=0,
            today=today,
        )
    plasma = Specimen.objects.filter(collection__code="COH-A").first().specimen_type
    # The backdated requests first, so request numbers follow the order they were recorded in
    # and the newest requests are the open ones below.
    _decision_history(manager, technician, investigator, plasma, categories)
    _timed_dispatch(manager, technician, investigator, follow_up, categories)
    services.terminate_agreement(
        actor=manager,
        agreement_id=follow_up.pk,
        expected_revision=follow_up.revision,
        terminated_on=timezone.localdate(),
        reason="Project ended after dispatch (synthetic)",
    )
    request = _request(
        technician,
        investigator,
        plasma,
        "Cohort A plasma for biomarker work",
        [categories["GENERAL"], categories["EXTERNAL"]],
        count=4,
        study=study_a,
    )
    request = _approve(manager, request, agreement)
    allocations = _allocate(manager, request, 4)
    if len(allocations) >= 2:
        picked = allocations[:2]
        # The third tube was not at its position: marked not found, it stays allocated and in
        # the inventory, for Repository indicators' picking figure and a location check.
        _pick(technician, request, allocations[:3], missing=allocations[2:3])
        _pack(technician, manager, request, picked)
    # Plasma, so allocating it shows the quality control result quality.seed records on a
    # plasma candidate (product.md § 8.4 "Done means").
    unallocated = _request(
        technician,
        investigator,
        SpecimenType.objects.get(code="PLASMA"),
        "Cohort A reference specimens (synthetic)",
        [categories["GENERAL"], categories["EXTERNAL"]],
        count=2,
        study=study_a,
    )
    _approve(manager, unallocated, agreement)
    # Incoming shipments in the order they arrived: one closed, one part way through its check,
    # and the partner site's delivery whose import waits for its commit.
    _incoming_closed(technician, institution, seeded)
    _incoming_in_verification(technician, institution, seeded)
    _incoming_awaiting_import(technician, partner, seeded)
    return True


TRANSFER_POSITIONS_BOXES = ("MF03-B1", "MF01-B3", "BOX-005")  # never MF02-B4, the waiting import's


def _free_positions(count):
    """Free positions for the closed transfer's specimens, away from the waiting import's box."""
    from storage.models import Position

    for code in TRANSFER_POSITIONS_BOXES:
        free = list(
            Position.objects.filter(
                box__code=code, box__is_active=True, blocked=False, occupancy__isnull=True
            ).order_by("ordinal")[:count]
        )
        if len(free) == count:
            return free
    return [None] * count


def _incoming_closed(technician, institution, seeded):
    """A closed incoming shipment set up in order (product.md § 8.2 "Done means"): received twelve
    days ago, its three specimens registered naming it, verified against the manifest, one label
    that did not match the manifest recorded and resolved with a reason, then closed. Its
    verification report can be printed.

    The entered times (received, registered, verified) are in the past, but the steps are recorded
    now and in that order, not under `recorded_at`: the specimens use storage and catalogue
    entries the full specimens story records at seeding time, and backdated history never uses a
    record before it was recorded."""
    received = seeded - timedelta(days=12, hours=3)
    shipment = record_incoming_shipment(
        actor=technician,
        institution=institution,
        sender_reference="EXV-TRANSFER-0001 (synthetic)",
        received_at=received,
        received_by_name="Demo technician",
        courier="Example Courier",
        tracking="EXAMPLE-TRACK-0000",
        packages_expected=1,
        packages_received=1,
        specimens_expected=3,
        specimens_received=3,
        package_condition="as_expected",
        container_condition="as_expected",
        refrigerant_on_arrival="adequate",
        temperature_note="Logger read -80 °C on opening (synthetic)",
    )
    serum = SpecimenType.objects.filter(code="SERUM").first()
    vial = SpecimenContainerType.objects.filter(code="CRYOVIAL-2ML").first()
    ml = QuantityUnit.objects.filter(code="mL").first()
    collection = Collection.objects.filter(code="COH-B").first()
    from specimens.seed import COHORT_B

    participants = list(Participant.objects.filter(code__in=COHORT_B).order_by("code")[:3])
    specimens = []
    if serum and vial and ml:
        for index, position in enumerate(_free_positions(3)):
            registered = received + timedelta(hours=1, minutes=10 * index)
            participant = participants[index % len(participants)] if participants else None
            specimens.append(
                specimen_services.register_specimen(
                    actor=technician,
                    data=Registration(
                        specimen_type_id=serum.pk,
                        container_type_id=vial.pk,
                        quantity=Decimal("1.000000"),
                        supplied_text="1.000000",
                        unit_id=ml.pk,
                        collected_at=received - timedelta(days=4, hours=index),
                        participant_id=participant.pk if participant else None,
                        collection_id=collection.pk if collection else None,
                        baseline_thaws=0,
                        position_id=position.pk if position else None,
                    ),
                    occurred_at=registered,
                    reason="Received from Example Valley Institute (synthetic demo)",
                    incoming_shipment_id=shipment.pk,
                )
            )
    record_verification(
        actor=technician,
        shipment_id=shipment.pk,
        expected_version=shipment.receipt.version,
        verified_at=received + timedelta(hours=1, minutes=50),
        note="Container and three labels checked against the manifest (synthetic)",
    )
    discrepancy = record_discrepancy(
        expected_version=shipment.receipt.version,
        actor=technician,
        shipment_id=shipment.pk,
        kind="mismatch",
        sender_reference="EXV-T0-002",
        specimen=specimens[1] if len(specimens) > 1 else None,
        note="Label reads EXV-T0-002; the manifest lists EXV-T0-02 (synthetic)",
    )
    resolve_discrepancy(
        actor=technician,
        shipment_id=shipment.pk,
        discrepancy_id=discrepancy.pk,
        reason="The sender confirmed a typing error on the manifest; the label is right "
        "(synthetic)",
    )
    close_incoming_shipment(actor=technician, shipment_id=shipment.pk)
    return shipment


def _incoming_awaiting_import(technician, partner, seeded):
    """The partner site's delivery whose import (partner-site-shipment-2.csv, six rows) waits for
    its commit: received this morning with the sender's synthetic manifest of seven, six tubes in
    the box, not yet verified. Its page, the registered count and the open shipment offered when
    committing the import can be read before anyone acts; the live journey may record its own."""
    received = seeded - timedelta(hours=3)
    manifest = SimpleUploadedFile(
        "psite-ship-0002-manifest.pdf",
        _pdf("Synthetic manifest PSITE-SHIP-0002: SITE2-B-001 to SITE2-B-007, 7 serum vials"),
        content_type="application/pdf",
    )
    with recorded_at(received + timedelta(minutes=25)):
        return record_incoming_shipment(
            actor=technician,
            institution=partner,
            sender_reference="PSITE-SHIP-0002 (synthetic)",
            received_at=received,
            received_by_name="Demo technician",
            courier="Example Courier",
            tracking="EXAMPLE-TRACK-0002",
            packages_expected=1,
            packages_received=1,
            specimens_expected=7,
            specimens_received=6,
            package_condition="as_expected",
            container_condition="as_expected",
            refrigerant_on_arrival="adequate",
            temperature_note="Dry ice present on opening (synthetic)",
            attachments=[manifest],
        )


def _incoming_in_verification(technician, institution, seeded):
    """An open incoming shipment part way through its check: received yesterday, one damaged tube
    recorded and not yet resolved, no verification yet. The waiting partner-site import stays for
    the live journey, which records its own receipt."""
    received = seeded - timedelta(days=1, hours=2)
    with recorded_at(received + timedelta(minutes=20)):
        shipment = record_incoming_shipment(
            actor=technician,
            institution=institution,
            sender_reference="EXV-TRANSFER-0002 (synthetic)",
            received_at=received,
            received_by_name="Demo technician",
            courier="Example Courier",
            tracking="EXAMPLE-TRACK-0001",
            packages_expected=1,
            packages_received=1,
            specimens_expected=4,
            specimens_received=4,
            package_condition="as_expected",
            container_condition="damaged",
            refrigerant_on_arrival="adequate",
            temperature_note="Logger read -78 °C on opening (synthetic)",
        )
    with recorded_at(received + timedelta(hours=1)):
        record_discrepancy(
            expected_version=shipment.receipt.version,
            actor=technician,
            shipment_id=shipment.pk,
            kind="damaged",
            sender_reference="EXV-T1-003",
            note="Tube cap cracked; contents frozen and intact (synthetic)",
        )
    return shipment


def _decision_history(manager, technician, investigator, specimen_type, categories):
    """Requests decided over the last six months, through the services at those times."""
    wanted = [categories["GENERAL"], categories["EXTERNAL"]]
    start = timezone.now()
    for number, (days, steps) in enumerate(DECISION_HISTORY, start=1):
        moment = start - timedelta(days=days)
        with recorded_at(moment):
            request = _request(
                technician,
                investigator,
                specimen_type,
                f"Earlier plasma request {number} (synthetic)",
                wanted,
                count=2,
            )
        for hours, action in steps:
            moment += timedelta(hours=hours)
            with recorded_at(moment):
                if action == "submit":
                    services.submit_request(
                        actor=technician, request_id=request.pk, expected_revision=request.revision
                    )
                    request.refresh_from_db()
                elif action == "close":
                    services.close_request(
                        actor=manager,
                        request_id=request.pk,
                        expected_revision=request.revision,
                        reason="Investigator no longer needs the material (synthetic)",
                    )
                else:
                    request = _decide(manager, request, action)


def _timed_dispatch(manager, technician, investigator, agreement, categories):
    """A STUDY-B request returned once, approved six days ago and dispatched now."""
    serum = SpecimenType.objects.filter(code="SERUM").first()
    study_b = Study.objects.get(code="STUDY-B")
    if serum is None:
        return
    start = timezone.now() - timedelta(days=11)
    with recorded_at(start):
        request = _request(
            technician,
            investigator,
            serum,
            "Cohort B serum for method comparison (synthetic)",
            [categories["GENERAL"], categories["EXTERNAL"]],
            count=2,
            study=study_b,
        )
    with recorded_at(start + timedelta(days=2, hours=3)):
        request = _decide(manager, request, "return")
    with recorded_at(start + timedelta(days=3)):
        services.submit_request(
            actor=technician, request_id=request.pk, expected_revision=request.revision
        )
        request.refresh_from_db()
    with recorded_at(start + timedelta(days=4, hours=22)):
        request = _approve(manager, request, agreement)
    allocations = _allocate(manager, request, 2)
    if not allocations:
        return
    _pick(technician, request, allocations)
    shipment = _pack(technician, manager, request, allocations)
    shipment.refresh_from_db()
    services.dispatch_shipment(
        actor=technician,
        shipment_id=shipment.pk,
        expected_revision=shipment.revision,
        courier="Example Courier",
        tracking="EX-TRACK-0002",
        handed_to="Courier driver (synthetic)",
        occurred_at=timezone.now(),
        reason="Collected by the courier",
    )
