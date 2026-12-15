"""Synthetic quality records for `seed_demo --full`: inventory audits, location checks (one
completed with a specimen not found and a deviation linked to it, one open), deviations,
training, and quality control tests with results on the DNA extracts and plasma, including a
plasma tube that can be allocated to the approved request awaiting allocation.

Everything is made through the quality services, so every record carries its audit events and the
same checks as work done in the application. Content is obviously synthetic. Idempotent: the
seed is recognised by one deviation's title (MARKER) and adds nothing when that exists; the
quality control tests and results by the test code QC_MARKER.

The deviations are recorded over the last four months (core.demo_clock.recorded_at), so
Repository indicators shows them created and closed in several months. The audits are recorded
at seed time: an audit freezes a box's contents, and the demonstration's boxes and specimens are
recorded at seed time too.
"""

from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from core.demo_clock import recorded_at
from specimens.models import DerivationChild, Specimen
from storage.models import Box, StorageUnit

from . import deviation_services, location_check_services, qc_services, services, training_services
from .models import Deviation, QualityTest

MARKER = "Synthetic freezer door left ajar (demonstration)"
QC_MARKER = "DNA-CONC"


def _audit_box(*, actor, exclude=()):
    """An active box with specimens, for an audit that compares something real."""
    candidates = [box for box in services.available_boxes(actor=actor) if box.pk not in exclude]
    for box in candidates:
        if Box.objects.filter(pk=box.pk, positions__occupancy__isnull=False).exists():
            return box
    return candidates[0] if candidates else None


def _observations(audit, *, drop_first=False):
    """What a technician saw: every position as expected, or the first expected one empty."""
    observed = {position["id"]: position["expected"] for position in audit.positions}
    if drop_first:
        first = next((p for p in audit.positions if p["expected"]), None)
        if first:
            observed[first["id"]] = ""
    return observed


def _audits(*, manager, technician):
    """Completed (all match), completed with a discrepancy, cancelled, and one open audit."""
    used = []
    box = _audit_box(actor=technician)
    if box is None:
        return {}
    used.append(box.pk)
    matched = services.create_audit(
        actor=technician, box_id=box.pk, reason="Quarterly spot check (synthetic demonstration)"
    )
    services.complete_audit(
        actor=technician,
        audit_id=matched.pk,
        observations=_observations(matched),
        reason="Every position checked against the snapshot (synthetic)",
    )
    second = _audit_box(actor=technician, exclude=used) or box
    used.append(second.pk)
    discrepancy = services.create_audit(
        actor=manager, box_id=second.pk, reason="Check after a reported mix-up (synthetic)"
    )
    services.complete_audit(
        actor=manager,
        audit_id=discrepancy.pk,
        observations=_observations(discrepancy, drop_first=True),
        reason="Physical check finished (synthetic)",
        discrepancy_explanation="One tube was not found at its position (synthetic example).",
    )
    third = _audit_box(actor=technician, exclude=used) or box
    used.append(third.pk)
    cancelled = services.create_audit(
        actor=technician, box_id=third.pk, reason="Started before a box move (synthetic)"
    )
    services.cancel_audit(
        actor=technician,
        audit_id=cancelled.pk,
        reason="The box was moved during the check; a new audit follows (synthetic)",
    )
    fourth = _audit_box(actor=technician, exclude=used) or box
    services.create_audit(
        actor=technician, box_id=fourth.pk, reason="Monthly check in progress (synthetic)"
    )
    return {"discrepancy": discrepancy}


def _deviations(*, manager, technician, audits):
    """Open, awaiting review, closed and closed after a return for revision, and before them two
    reports closed in earlier months, one of them reopened and closed again.

    The reports are recorded over the last four months: each step runs through the services under
    `recorded_at`, days before the seed, so Repository indicators has deviations created and
    closed in several months with days between. A backdated report uses only the demo accounts,
    which joined before it (core.demo_clock.FOUNDED_DAYS); the report raised from today's audit is
    recorded today. Created oldest first, so numbers follow time."""
    seeded = timezone.now()

    def on(days, hours=0):
        """The clock `days` before the seed, `hours` later in that day."""
        return recorded_at(seeded - timedelta(days=days) + timedelta(hours=hours))

    def report(days, title, description, *, observed_hours=3, **narrative):
        with on(days):
            return deviation_services.create_deviation(
                actor=technician,
                values={
                    "title": title,
                    "occurred_at": timezone.now() - timedelta(hours=observed_hours),
                    "description": description,
                    **narrative,
                },
                reason="Reported by the bench (synthetic)",
            )

    def submit(days, deviation, reason, hours=0):
        with on(days, hours):
            return deviation_services.submit_deviation(
                actor=technician,
                deviation_id=deviation.pk,
                expected_revision=deviation.revision,
                reason=reason,
            )

    def decide(days, deviation, decision, reason):
        with on(days):
            return deviation_services.review_deviation(
                actor=manager,
                deviation_id=deviation.pk,
                expected_revision=deviation.revision,
                decision=decision,
                reason=reason,
            )

    def revise(days, deviation, values, reason):
        with on(days):
            return deviation_services.update_deviation(
                actor=technician,
                deviation_id=deviation.pk,
                expected_revision=deviation.revision,
                values=values,
                reason=reason,
            )

    filed = report(
        128,
        "Synthetic shipment paperwork filed late (demonstration)",
        "A shipment's paperwork was filed two days after dispatch (synthetic).",
        immediate_action="Paperwork filed and the shipment record checked (synthetic).",
        investigation="The filing step was not on the dispatch checklist (synthetic).",
        corrective_action="Filing added to the dispatch checklist (synthetic).",
        effectiveness="The next three dispatches were filed the same day (synthetic).",
    )
    filed = submit(126, filed, "Investigation complete (synthetic)")
    # Reviewed 36 days after it was reported, so it is open at the end of a month whatever day
    # the seed runs.
    decide(92, filed, "close", "Checklist change reviewed after three dispatches (synthetic)")

    faded = report(
        86,
        "Synthetic rack label faded (demonstration)",
        "A rack label could not be read at retrieval (synthetic).",
        immediate_action="Rack relabelled from the storage record (synthetic).",
        investigation="The label stock was not rated for the freezer (synthetic).",
        corrective_action="Rack relabelled with cryogenic stock (synthetic).",
        effectiveness="Label read at the next retrieval (synthetic).",
    )
    faded = submit(84, faded, "Investigation complete (synthetic)")
    faded = decide(83, faded, "close", "Relabelling reviewed (synthetic)")
    with on(70):
        faded = deviation_services.reopen_deviation(
            actor=manager,
            deviation_id=faded.pk,
            expected_revision=faded.revision,
            reason="A second faded label was found on the same shelf (synthetic)",
        )
    faded = revise(
        68,
        faded,
        {"corrective_action": "Every rack on the shelf relabelled (synthetic)."},
        "Corrective action widened to the shelf (synthetic)",
    )
    faded = submit(66, faded, "Resubmitted after relabelling the shelf (synthetic)")
    decide(64, faded, "close", "Shelf checked; labels readable (synthetic)")

    returned = report(
        40,
        "Synthetic late check-in after processing (demonstration)",
        "A specimen was checked in later than planned (synthetic).",
        observed_hours=4,
        immediate_action="Time out of storage reviewed (synthetic).",
        investigation="Bench queue longer than usual (synthetic).",
        corrective_action="None needed yet (synthetic).",
        effectiveness="Not applicable (synthetic).",
    )
    returned = submit(38, returned, "Submitted (synthetic)")
    returned = decide(
        36, returned, "return", "Explain why no corrective action is needed (synthetic)"
    )
    returned = revise(
        35,
        returned,
        {"corrective_action": "Queue reviewed weekly; no change to the procedure (synthetic)."},
        "Corrective action explained (synthetic)",
    )
    returned = submit(35, returned, "Resubmitted (synthetic)", hours=2)
    decide(33, returned, "close", "Explanation accepted (synthetic)")

    closed = report(
        21,
        MARKER,
        "Freezer door found ajar at the start of the shift (synthetic).",
        immediate_action="Door closed; temperature log checked (synthetic).",
        investigation="Door alarm log reviewed; the latch did not engage (synthetic).",
        corrective_action="Latch replaced and door check added to the shift list (synthetic).",
        effectiveness="No recurrence over the following two weeks (synthetic).",
    )
    closed = submit(19, closed, "Investigation complete (synthetic)")
    decide(16, closed, "close", "Evidence reviewed; actions are effective (synthetic)")

    review = report(
        6,
        "Synthetic label printed with the wrong stock (demonstration)",
        "Labels came out on the smaller stock and were reprinted (synthetic).",
        observed_hours=2,
        immediate_action="Affected labels reprinted on the right stock (synthetic).",
        investigation="The printer tray had the wrong roll loaded (synthetic).",
        corrective_action="Tray labelled with the stock it takes (synthetic).",
        effectiveness="To be confirmed at the next print run (synthetic).",
    )
    submit(5, review, "Ready for review (synthetic)")

    deviation_services.create_deviation(
        actor=technician,
        values={
            "title": "Synthetic tube missing at audit (demonstration)",
            "occurred_at": seeded - timedelta(hours=5),
            "description": "An inventory audit found one position empty (synthetic).",
            "inventory_audit_id": audits["discrepancy"].pk if audits.get("discrepancy") else None,
        },
        reason="Raised from the audit discrepancy (synthetic)",
    )


def _training(*, manager, technician, admin):
    """Assigned (one overdue), completed (one with renewal due soon), corrected and cancelled."""
    today = timezone.localdate()

    def assign(trainee, topic, due, reference=""):
        return training_services.create_training(
            actor=manager,
            trainee_id=trainee.pk,
            values={"topic": topic, "procedure_reference": reference, "due_on": due},
            reason="Assigned for the demonstration (synthetic)",
        )

    def complete(record, days_ago, renewal=None, assessment=""):
        return training_services.complete_training(
            actor=manager,
            training_id=record.pk,
            expected_revision=record.revision,
            values={
                "completed_on": today - timedelta(days=days_ago),
                "trainer_provider": "Example Training Co. (synthetic)",
                "completion_evidence": "Attendance sheet filed in the training binder (synthetic).",
                "competency_assessment": assessment,
                "renewal_due": renewal,
            },
            reason="Completion recorded (synthetic)",
        )

    assign(technician, "LN2 handling refresher", today + timedelta(days=14), "SOP-LN2-01 v3")
    assign(technician, "Shipping on dry ice", today - timedelta(days=5), "SOP-SHIP-02 v1")
    done = assign(technician, "Specimen check-out and check-in", today - timedelta(days=60))
    complete(done, 45, renewal=today + timedelta(days=320), assessment="Observed two check-ins.")
    soon = assign(admin, "Freezer alarm response", today - timedelta(days=380), "SOP-ALM-01 v2")
    soon = complete(soon, 360, renewal=today + timedelta(days=20))
    corrected = assign(manager, "Disposal approval duties", today - timedelta(days=90))
    corrected = complete(corrected, 80, renewal=today + timedelta(days=285))
    training_services.correct_training(
        actor=manager,
        training_id=corrected.pk,
        expected_revision=corrected.revision,
        values={"completed_on": today - timedelta(days=82)},
        reason="Completion date transcribed wrongly (synthetic)",
    )
    cancelled = assign(technician, "Duplicate assignment (synthetic)", today + timedelta(days=30))
    training_services.cancel_training(
        actor=manager,
        training_id=cancelled.pk,
        expected_revision=cancelled.revision,
        reason="Assigned twice by mistake (synthetic)",
    )


def _two_units():
    """The two active storage units with the most stored specimens, for a combined pool."""
    counts = Counter(
        location_check_services.stored_pool([], None).values_list(
            "occupancy__position__box__node__unit_id", flat=True
        )
    )
    units = {unit.pk for unit in StorageUnit.objects.filter(is_active=True)}
    return [pk for pk, _ in counts.most_common() if pk in units][:2]


def _location_checks(*, manager, technician):
    """A completed check of ten specimens from two units, with one specimen not found and
    explained and a deviation linked to it, then one open check of up to ten from all storage.

    Drawn as the application draws (SystemRandom), so the recorded method is true. Which
    specimens are sampled differs between seeds; tests that need a fixed draw pass their own
    generator to the service."""
    units = _two_units()
    pool = location_check_services.stored_pool(units, None).count() if len(units) == 2 else 0
    if pool >= 10:
        check = location_check_services.create_location_check(
            actor=manager,
            requested=10,
            unit_ids=units,
            reason="Quarterly random location check of two units (synthetic demonstration)",
        )
        missing = check.specimens[-1]
        results = {
            row["specimen_id"]: {"result": "found", "observed_location": "", "explanation": ""}
            for row in check.specimens
        }
        results[missing["specimen_id"]] = {
            "result": "not_found",
            "observed_location": "",
            "explanation": (
                "Not at its position; the box and the neighbouring boxes were searched (synthetic)."
            ),
        }
        location_check_services.complete_location_check(
            actor=technician,
            check_id=check.pk,
            results=results,
            reason="All ten specimens checked at the freezers (synthetic)",
        )
        deviation_services.create_deviation(
            actor=manager,
            values={
                "title": "Synthetic specimen not found at location check (demonstration)",
                "occurred_at": timezone.now(),
                "description": (
                    f"Location check {check.number} did not find {missing['accession']} at its "
                    "recorded position (synthetic)."
                ),
                "immediate_action": "Searched the unit; custody records reviewed (synthetic).",
                "location_check_id": check.pk,
            },
            reason="Raised from the location check (synthetic)",
        )
    pool = location_check_services.stored_pool([], None).count()
    if not pool:
        return None
    return location_check_services.create_location_check(
        actor=manager,
        requested=min(10, pool),
        reason="Monthly random location check (synthetic demonstration)",
    )


QC_TESTS = (
    # code, name, values (the catalogue entry as a manager defines it)
    (
        QC_MARKER,
        "DNA concentration",
        {"kind": "numeric", "unit": "ng/µL", "decimal_places": 1},
    ),
    (
        "A260-A280",
        "A260/A280 purity ratio",
        {"kind": "numeric", "no_unit": True, "decimal_places": 2},
    ),
    (
        "HEMOLYSIS",
        "Hemolysis grade",
        {"kind": "choice", "choices": ["None visible", "Slight", "Moderate", "Marked"]},
    ),
    (
        "RIN",
        "RNA integrity number",
        {"kind": "numeric", "no_unit": True, "decimal_places": 1},
    ),
)
# Synthetic values: DNA concentration (ng/µL) and A260/A280 for each extract, in creation order.
DNA_VALUES = (
    ("48.2", "1.86"),
    ("112.0", "1.91"),
    ("36.5", "1.79"),
    ("74.9", "1.88"),
    ("21.3", "1.72"),
    ("95.6", "1.83"),
)
HEMOLYSIS_GRADES = ("None visible", "Slight", "None visible", "Moderate", "None visible")


def _quality_control(*, manager, technician):
    """Four tests (one without results yet) and results recorded at seed time: concentration and
    purity on each DNA extract after its extraction, one measured by an external laboratory, one
    corrected and one re-measured; hemolysis grades on plasma at processing, one withdrawn."""
    tests = {
        code: qc_services.save_test(
            actor=manager,
            values={"code": code, "name": name, **values},
            reason="Defined for the demonstration (synthetic)",
        )
        for code, name, values in QC_TESTS
    }
    extracts = list(
        Specimen.objects.filter(specimen_type__code="DNA-EXTRACT", parent__isnull=False)
        .exclude(status__in=[Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED])
        .order_by("accession")[: len(DNA_VALUES)]
    )
    extracted = dict(
        DerivationChild.objects.filter(child__in=extracts).values_list(
            "child_id", "derivation__occurred_at"
        )
    )

    def record(specimen, test, measured_at, *, actor=technician, **values):
        return qc_services.record_result(
            actor=actor,
            specimen_id=specimen.pk,
            test_id=tests[test].pk,
            values={"measured_at": measured_at, "performed_by": actor, **values},
        )

    for i, (specimen, (concentration, ratio)) in enumerate(zip(extracts, DNA_VALUES, strict=False)):
        measured = extracted.get(specimen.pk, specimen.collected_at) + timedelta(hours=2)
        if i == 2:
            record(
                specimen,
                QC_MARKER,
                measured + timedelta(days=1),
                performed_by=None,
                external_lab="Example Genomics Core (synthetic)",
                external_reference="EXT-SYN-0042",
                value=concentration,
                method="Fluorometric assay",
            )
        else:
            concentration_result = record(
                specimen,
                QC_MARKER,
                measured,
                value="482.0" if i == 0 else concentration,
                method="Spectrophotometer SP-01 (synthetic)",
            )
        record(
            specimen,
            "A260-A280",
            measured,
            value=ratio,
            method="Spectrophotometer SP-01 (synthetic)",
        )
        if i == 0:
            # Entered with the point in the wrong place, then corrected by the manager.
            qc_services.correct_result(
                actor=manager,
                result_id=concentration_result.pk,
                expected_revision=concentration_result.revision,
                values={
                    "value": concentration,
                    "measured_at": measured,
                    "performed_by": technician,
                    "method": "Spectrophotometer SP-01 (synthetic)",
                },
                reason="Transcription error: decimal point misplaced (synthetic)",
            )
        if i == 1:
            # Re-measured after cleanup: the later measurement is the latest result.
            record(
                specimen,
                "A260-A280",
                measured + timedelta(hours=3),
                value="1.94",
                method="Spectrophotometer SP-01 (synthetic)",
                note="Re-measured after column cleanup (synthetic)",
            )

    plasma = list(
        Specimen.objects.filter(specimen_type__code="PLASMA", parent__isnull=True)
        .exclude(status__in=[Specimen.Status.DISPOSED, Specimen.Status.DISTRIBUTED])
        .exclude(processing_completed_at__isnull=True)
        .order_by("accession")[: len(HEMOLYSIS_GRADES)]
    )
    for i, (specimen, grade) in enumerate(zip(plasma, HEMOLYSIS_GRADES, strict=False)):
        result = record(
            specimen,
            "HEMOLYSIS",
            specimen.processing_completed_at,
            choice=grade,
            method="Visual inspection against a color chart (synthetic)",
        )
        if i == len(HEMOLYSIS_GRADES) - 1:
            qc_services.withdraw_result(
                actor=manager,
                result_id=result.pk,
                expected_revision=result.revision,
                reason="Recorded on the wrong tube (synthetic)",
            )
    _allocation_candidate_result(tests, technician=technician, manager=manager)
    return tests


# The full demonstration's approved request that awaits its first allocation
# (distribution.seed.seed_full_distribution).
AWAITING_ALLOCATION = "Cohort A reference specimens (synthetic)"


def _allocation_candidate_result(tests, *, technician, manager):
    """A hemolysis grade on the first candidate that can be allocated to the approved request
    awaiting allocation, so allocating shows a result beside the remaining stock. A record only:
    the candidate stays eligible."""
    from distribution import queries as distribution_queries
    from distribution.models import SpecimenRequest

    request = SpecimenRequest.objects.filter(
        title=AWAITING_ALLOCATION, status=SpecimenRequest.Status.APPROVED
    ).first()
    item = request.items.order_by("line").first() if request else None
    if item is None:
        return None
    page, _ = distribution_queries.candidates(
        actor=manager, request_id=request.pk, item_id=item.pk, limit=50
    )
    candidate = next((c.specimen for c in page if not c.blockers), None)
    if candidate is None or qc_services.latest_results([candidate.pk]):
        return None
    return qc_services.record_result(
        actor=technician,
        specimen_id=candidate.pk,
        test_id=tests["HEMOLYSIS"].pk,
        values={
            "choice": "None visible",
            "measured_at": candidate.processing_completed_at or candidate.collected_at,
            "performed_by": technician,
            "method": "Visual inspection against a color chart (synthetic)",
        },
    )


def seed_full_quality(*, manager, technician, admin):
    """Add the quality records of the full demonstration, once. Returns True when it added any."""
    added = False
    if not Deviation.objects.filter(title=MARKER).exists():
        with transaction.atomic():
            audits = _audits(manager=manager, technician=technician)
            _location_checks(manager=manager, technician=technician)
            _deviations(manager=manager, technician=technician, audits=audits)
            _training(manager=manager, technician=technician, admin=admin)
        added = True
    if not QualityTest.objects.filter(code=QC_MARKER).exists():
        with transaction.atomic():
            _quality_control(manager=manager, technician=technician)
        added = True
    return added
