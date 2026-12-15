"""Record the first receipt of a delivery and its evidence, correct it by version, link the
specimens it brought, verify it against the sender's manifest, record and resolve discrepancies,
and close it.

Each runs in one transaction with its attributed audit event. Specimen links are written
inside the registration's or import commit's transaction (specimens.arrivals), which has
already taken the storage gate; the shipment row is locked after it.
"""

from django.core.exceptions import ValidationError
from django.db import connection, transaction

from accounts.roles import has_role, require_role
from core.attachments import store_attachment
from core.audit import record_event
from specimens.models import ImportBatch, Specimen

from .incoming_models import (
    IncomingDiscrepancy,
    IncomingDiscrepancyResolution,
    IncomingReceipt,
    IncomingReceiptAttachment,
    IncomingShipment,
    IncomingShipmentSpecimen,
    IncomingVerification,
)
from .models import Institution
from .services import MANAGE_ROLES, OPERATE_ROLES, TEXT_LIMIT, _moment, _text, _whole


@transaction.atomic
def record_incoming_shipment(
    *,
    actor,
    institution,
    sender_reference,
    received_at,
    received_by_name,
    packages_expected,
    packages_received,
    specimens_expected,
    specimens_received,
    package_condition,
    container_condition,
    refrigerant_on_arrival,
    courier="",
    tracking="",
    temperature_note="",
    attachments=(),
):
    require_role(actor, *OPERATE_ROLES)
    facts = _receipt_facts(
        sender_reference=sender_reference,
        received_at=received_at,
        received_by_name=received_by_name,
        packages_expected=packages_expected,
        packages_received=packages_received,
        specimens_expected=specimens_expected,
        specimens_received=specimens_received,
        package_condition=package_condition,
        container_condition=container_condition,
        refrigerant_on_arrival=refrigerant_on_arrival,
        courier=courier,
        tracking=tracking,
        temperature_note=temperature_note,
    )
    sender = _sender(institution)
    receipt = IncomingReceipt(institution=sender, recorded_by=actor, **facts)
    receipt.full_clean(exclude=["institution", "recorded_by", "supersedes"])
    receipt.save()
    shipment = IncomingShipment.objects.create(receipt=receipt)
    files = _attach(actor, receipt, attachments)
    record_event(
        actor=actor,
        action="distribution.incoming_shipment_recorded",
        obj=shipment,
        after={
            "status": shipment.status,
            "institution": str(sender),
            "institution_id": str(sender.pk),
            **_audit_facts(facts),
            "attachments": files,
        },
    )
    return shipment


RECEIPT_TEXT = {  # field: (limit, required)
    "sender_reference": (160, True),
    "received_by_name": (160, True),
    "courier": (80, False),
    "tracking": (80, False),
    "temperature_note": (160, False),
}
RECEIPT_COUNTS = (
    "packages_expected",
    "packages_received",
    "specimens_expected",
    "specimens_received",
)
RECEIPT_CHOICES = ("package_condition", "container_condition", "refrigerant_on_arrival")
RECEIPT_FIELDS = ("received_at", *RECEIPT_TEXT, *RECEIPT_COUNTS, *RECEIPT_CHOICES)
# What staff check against the sender's manifest when they verify a receipt: who sent it, its
# reference and the counts (product.md § 8.2). A correction to any of these, or a new manifest
# or other file, leaves the corrected version unverified; the arrival observations do not.
VERIFIED_FIELDS = ("institution", "sender_reference", *RECEIPT_COUNTS)


def _receipt_facts(**values):
    maximum = connection.ops.integer_field_range("PositiveIntegerField")[1]
    facts = {
        "received_at": _moment(values["received_at"], "received_at", label="when it was received")
    }
    for name, (limit, required) in RECEIPT_TEXT.items():
        facts[name] = _text(values.get(name, ""), name, limit, required=required)
    for name in RECEIPT_COUNTS:
        facts[name] = _whole(values[name], name, low=0, high=maximum, label="the count")
    for name in RECEIPT_CHOICES:
        facts[name] = values[name]
    return facts


def _audit_facts(facts):
    return {
        name: value.isoformat() if name == "received_at" else value for name, value in facts.items()
    }


def _sender(institution, *, keep=None):
    """The sending institution, rechecked under the row lock catalogue changes take.

    `keep` is the current version's sender, which a correction may keep after it was retired."""
    query = Institution.objects.select_for_update().filter(pk=getattr(institution, "pk", None))
    if keep is None or getattr(institution, "pk", None) != keep:
        query = query.filter(is_active=True)
    sender = query.first()
    if sender is None:
        raise ValidationError({"institution": "Choose an active sending institution."})
    return sender


def _attach(actor, receipt, uploads):
    files = []
    for upload in uploads:
        attachment = store_attachment(upload, actor=actor, field="attachments")
        IncomingReceiptAttachment.objects.create(receipt=receipt, attachment=attachment)
        files.append(
            {"id": str(attachment.pk), "name": attachment.name, "sha256": attachment.sha256}
        )
    return files


def receipt_versions(shipment):
    """Every version of the shipment's receipt, newest first (a correction is rare)."""
    versions = []
    receipt = shipment.receipt
    while receipt is not None:
        versions.append(receipt)
        receipt = (
            IncomingReceipt.objects.select_related("recorded_by", "institution")
            .filter(pk=receipt.supersedes_id)
            .first()
            if receipt.supersedes_id
            else None
        )
    return versions


@transaction.atomic
def correct_incoming_receipt(
    *,
    actor,
    shipment_id,
    expected_version,
    reason,
    institution,
    sender_reference,
    received_at,
    received_by_name,
    packages_expected,
    packages_received,
    specimens_expected,
    specimens_received,
    package_condition,
    container_condition,
    refrigerant_on_arrival,
    courier="",
    tracking="",
    temperature_note="",
    attachments=(),
):
    """Add a corrected version of the receipt with a reason; managers and admins only.

    The earlier version and its verification stay. When the correction changes anything staff
    verified (VERIFIED_FIELDS or a new file), the new version is unverified and a closed shipment
    reopens; otherwise the earlier verification is carried to it and the status stays.
    """
    require_role(actor, *MANAGE_ROLES)
    shipment = _lock(shipment_id)
    previous = shipment.receipt
    if expected_version is None or int(expected_version) != previous.version:
        raise ValidationError(
            f"The receipt of {shipment.number} was corrected since you opened it "
            f"(it is now version {previous.version}). Reload it and try again.",
            code="stale_revision",
        )
    reason = _text(reason, "reason", TEXT_LIMIT, required=True, label="the reason")
    facts = _receipt_facts(
        sender_reference=sender_reference,
        received_at=received_at,
        received_by_name=received_by_name,
        packages_expected=packages_expected,
        packages_received=packages_received,
        specimens_expected=specimens_expected,
        specimens_received=specimens_received,
        package_condition=package_condition,
        container_condition=container_condition,
        refrigerant_on_arrival=refrigerant_on_arrival,
        courier=courier,
        tracking=tracking,
        temperature_note=temperature_note,
    )
    sender = _sender(institution, keep=previous.institution_id)
    changed = [name for name in RECEIPT_FIELDS if getattr(previous, name) != facts[name]]
    if sender.pk != previous.institution_id:
        changed.insert(0, "institution")
    attachments = list(attachments)
    if not changed and not attachments:
        raise ValidationError("Nothing to save: no value changed.", code="invalid_transition")

    receipt = IncomingReceipt(
        institution=sender,
        recorded_by=actor,
        version=previous.version + 1,
        supersedes=previous,
        reason=reason,
        **facts,
    )
    receipt.full_clean(exclude=["institution", "recorded_by", "supersedes"])
    receipt.save()
    kept = list(previous.attachment_links.values_list("attachment_id", flat=True))
    IncomingReceiptAttachment.objects.bulk_create(
        IncomingReceiptAttachment(receipt=receipt, attachment_id=pk) for pk in kept
    )
    files = _attach(actor, receipt, attachments)

    verification = current_verification(shipment)
    reverify = bool(files) or any(name in VERIFIED_FIELDS for name in changed)
    # Verified before the corrected arrival time (compared to the second, as verifying is):
    # check it again.
    if verification is not None and verification.verified_at < receipt.received_at.replace(
        microsecond=0
    ):
        reverify = True
    if verification is not None and not reverify:
        IncomingVerification.objects.create(
            shipment=shipment,
            receipt=receipt,
            verified_at=verification.verified_at,
            note=verification.note,
            verified_by=verification.verified_by,
            carried_from=verification,
        )
    reopened = reverify and shipment.status == IncomingShipment.Status.CLOSED
    shipment.receipt = receipt
    if reopened:
        shipment.status = IncomingShipment.Status.OPEN
    shipment.save(update_fields=["receipt", "status"])

    def value(name, receipt_version):
        if name == "institution":
            return str(receipt_version.institution)
        current = getattr(receipt_version, name)
        return current.isoformat() if name == "received_at" else current

    before = {"receipt_version": previous.version}
    after = {"receipt_version": receipt.version}
    for name in changed:
        before[name], after[name] = value(name, previous), value(name, receipt)
    if files:
        after["attachments"] = files
    if verification is not None:
        after["verification"] = "needs_verifying" if reverify else "carried"
    if reopened:
        before["status"], after["status"] = IncomingShipment.Status.CLOSED, shipment.status
    record_event(
        actor=actor,
        action="distribution.incoming_receipt_corrected",
        obj=shipment,
        before=before,
        after=after,
        reason=reason,
    )
    return shipment


FIELD = "incoming_shipment"  # specimens.arrivals.FIELD
OPEN_CHOICES = 200  # open shipments offered at once; older ones are rarely still open


def shipment_label(shipment):
    receipt = shipment.receipt
    return f"{shipment.number} · {receipt.institution.name} · {receipt.sender_reference}"


def open_shipment_choices(user):
    """The open incoming shipments an operating role may name, newest arrival first."""
    if not has_role(user, *OPERATE_ROLES):
        return []
    shipments = (
        IncomingShipment.objects.filter(status=IncomingShipment.Status.OPEN)
        .select_related("receipt__institution")
        .order_by("-receipt__received_at", "-pk")[:OPEN_CHOICES]
    )
    return [(str(shipment.pk), shipment_label(shipment)) for shipment in shipments]


def link_specimens(actor, shipment_id, specimens, *, import_batch_id=None):
    """Link newly registered specimens to the open shipment they arrived in; its number.

    Only inside the registration's transaction, so a refused shipment or a failed registration
    leaves neither the specimens nor the links.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Link specimens inside their registration's transaction.")
    require_role(actor, *OPERATE_ROLES)
    try:
        pk = int(shipment_id)
    except TypeError, ValueError:
        pk = None
    if pk is not None and not 0 < pk < 2**63:
        pk = None
    # Lock the shipment row alone: a join would drop the row when a correction committed while
    # this waited (the re-checked row names a receipt version the join had not seen).
    shipment = IncomingShipment.objects.select_for_update().filter(pk=pk).first() if pk else None
    if shipment is None:
        raise ValidationError({FIELD: "Choose an incoming shipment that exists."})
    if shipment.status != IncomingShipment.Status.OPEN:
        raise ValidationError(
            {
                FIELD: f"{shipment.number} is {shipment.get_status_display().lower()}. "
                "Name an open incoming shipment, or leave it empty."
            }
        )
    specimens = list(specimens)
    if not specimens:
        return shipment.number
    before = shipment.specimen_links.count()
    IncomingShipmentSpecimen.objects.bulk_create(
        [
            IncomingShipmentSpecimen(
                shipment=shipment,
                specimen_id=specimen.pk,
                import_batch_id=import_batch_id,
                linked_by=actor,
            )
            for specimen in specimens
        ]
    )
    record_event(
        actor=actor,
        action="distribution.incoming_specimens_linked",
        obj=shipment,
        before={"specimens_registered": before},
        after={
            "specimens_registered": before + len(specimens),
            "specimens": [specimen.accession for specimen in specimens],
            **(
                {"import": ImportBatch.objects.get(pk=import_batch_id).name}
                if import_batch_id
                else {}
            ),
        },
    )
    return shipment.number


# --- verification, discrepancies and close -------------------------------------------------
#
# Each takes the shipment row lock link_specimens takes (after no other lock), rechecks that the
# shipment is open, writes its append-only row and records the attributed audit event on the
# shipment, all in one transaction. Nothing here changes a specimen, places a hold or judges the
# material: staff record what they found and decide what to do.

CLOSE_BLOCKERS_NAMED = 5  # unresolved discrepancies named in a refusal; the rest are counted


def _lock(shipment_id):
    # The row alone, as in link_specimens; its receipt is read after the lock is held.
    shipment = IncomingShipment.objects.select_for_update().filter(pk=shipment_id).first()
    if shipment is None:
        raise IncomingShipment.DoesNotExist
    return shipment


def _require_open(shipment, action):
    if shipment.status != IncomingShipment.Status.OPEN:
        raise ValidationError(
            f"{shipment.number} is {shipment.get_status_display().lower()}. "
            f"You can {action} only while it is open.",
            code="invalid_transition",
        )


def current_verification(shipment):
    """The verification of the shipment's current receipt, or None."""
    return (
        shipment.verifications.filter(receipt_id=shipment.receipt_id)
        .select_related("verified_by")
        .first()
    )


def registered_specimens(shipment):
    """The specimens registered from the shipment, for naming one in a discrepancy."""
    return Specimen.objects.filter(pk__in=shipment.specimen_links.values("specimen_id")).order_by(
        "accession"
    )


def discrepancy_subject(discrepancy):
    """What a discrepancy is about: the sender's reference, the registered specimen, or both."""
    parts = [discrepancy.sender_reference]
    if discrepancy.specimen_id:
        parts.append(discrepancy.specimen.accession)
    return " · ".join(part for part in parts if part)


def discrepancy_title(discrepancy):
    return (
        f"{discrepancy.label} ({discrepancy.get_kind_display()} · "
        f"{discrepancy_subject(discrepancy)})"
    )


def close_blockers(shipment):
    """Why the shipment cannot close now, as sentences; empty when it can."""
    blockers = []
    if current_verification(shipment) is None:
        blockers.append("Record the verification first.")
    unresolved = list(
        shipment.discrepancies.filter(resolution__isnull=True).select_related("specimen")
    )
    if unresolved:
        named = ", ".join(discrepancy_title(d) for d in unresolved[:CLOSE_BLOCKERS_NAMED])
        more = len(unresolved) - CLOSE_BLOCKERS_NAMED
        rest = f" and {more} more" if more > 0 else ""
        noun = "discrepancy" if len(unresolved) == 1 else "discrepancies"
        blockers.append(f"Resolve {len(unresolved)} {noun} first: {named}{rest}.")
    return blockers


def close_reason(shipment):
    """The short reason Close shipment is unavailable, beside the disabled button; "" if not."""
    missing_verification = current_verification(shipment) is None
    unresolved = shipment.discrepancies.filter(resolution__isnull=True).count()
    noun = "discrepancy" if unresolved == 1 else "discrepancies"
    if missing_verification and unresolved:
        return f"Record the verification and resolve {unresolved} {noun} first."
    if missing_verification:
        return "Record the verification first."
    if unresolved:
        return f"Resolve {unresolved} {noun} first."
    return ""


def report_blocker(shipment):
    """Why the verification report cannot be generated now; "" once the shipment is closed.

    Closed means the current receipt version is verified and every discrepancy is resolved, so a
    correction that reopens the shipment withholds the report until it closes again."""
    if shipment.status == IncomingShipment.Status.CLOSED:
        return ""
    return f"Close {shipment.number} first. The report covers a verified, closed receipt."


def _check_receipt_version(shipment, expected_version):
    if expected_version != shipment.receipt.version:
        raise ValidationError(
            f"The receipt changed to version {shipment.receipt.version}. Reopen the shipment "
            "and check the corrected receipt and manifest before saving.",
            code="stale_revision",
        )


@transaction.atomic
def record_verification(*, actor, shipment_id, expected_version, verified_at, note=""):
    """Record that staff checked the containers and labels against the sender's manifest."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "record its verification")
    _check_receipt_version(shipment, expected_version)
    if current_verification(shipment) is not None:
        raise ValidationError(
            f"The verification of {shipment.number} is already recorded.",
            code="invalid_transition",
        )
    verified_at = _moment(
        verified_at, "verified_at", label="when it was verified", floor=shipment.receipt.received_at
    )
    verification = IncomingVerification.objects.create(
        shipment=shipment,
        receipt=shipment.receipt,
        verified_at=verified_at,
        note=_text(note, "note", 500),
        verified_by=actor,
    )
    record_event(
        actor=actor,
        action="distribution.incoming_verification_recorded",
        obj=shipment,
        after={
            "verified_at": verification.verified_at.isoformat(),
            "receipt_version": shipment.receipt.version,
            **({"verification_note": verification.note} if verification.note else {}),
        },
    )
    return verification


@transaction.atomic
def record_discrepancy(
    *, actor, shipment_id, expected_version, kind, note, sender_reference="", specimen=None
):
    """Record one difference from the sender's manifest. It changes no specimen or hold."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "record a discrepancy")
    _check_receipt_version(shipment, expected_version)
    if kind not in IncomingDiscrepancy.Kind.values:
        raise ValidationError({"kind": "Choose the kind of discrepancy."})
    reference = _text(sender_reference, "sender_reference", 160)
    specimen_id = getattr(specimen, "pk", specimen)
    if specimen_id is not None:
        specimen = registered_specimens(shipment).filter(pk=specimen_id).first()
        if specimen is None:
            raise ValidationError(
                {"specimen": f"Choose a specimen registered from {shipment.number}."}
            )
    if not reference and specimen is None:
        raise ValidationError(
            "Enter the sender's specimen reference or choose the registered specimen.",
            code="no_subject",
        )
    note = _text(note, "note", 500, required=True, label="a note describing the difference")
    sequence = shipment.discrepancies.count() + 1  # under the shipment lock
    discrepancy = IncomingDiscrepancy.objects.create(
        shipment=shipment,
        receipt=shipment.receipt,
        sequence=sequence,
        kind=kind,
        sender_reference=reference,
        specimen=specimen,
        note=note,
        recorded_by=actor,
    )
    record_event(
        actor=actor,
        action="distribution.incoming_discrepancy_recorded",
        obj=shipment,
        after={
            "discrepancy": discrepancy.label,
            "discrepancy_kind": kind,
            **({"discrepancy_reference": reference} if reference else {}),
            **({"discrepancy_specimen": specimen.accession} if specimen else {}),
            "discrepancy_note": note,
        },
    )
    return discrepancy


@transaction.atomic
def resolve_discrepancy(*, actor, shipment_id, discrepancy_id, reason):
    """Record how a discrepancy was resolved, with the reason."""
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    discrepancy = (
        shipment.discrepancies.select_related("specimen").filter(pk=discrepancy_id).first()
    )
    if discrepancy is None:
        raise IncomingDiscrepancy.DoesNotExist
    _require_open(shipment, "resolve a discrepancy")
    if IncomingDiscrepancyResolution.objects.filter(discrepancy=discrepancy).exists():
        raise ValidationError(
            f"{discrepancy.label} is already resolved.", code="invalid_transition"
        )
    reason = _text(reason, "reason", TEXT_LIMIT, required=True, label="the reason")
    resolution = IncomingDiscrepancyResolution.objects.create(
        discrepancy=discrepancy, reason=reason, resolved_by=actor
    )
    record_event(
        actor=actor,
        action="distribution.incoming_discrepancy_resolved",
        obj=shipment,
        after={"discrepancy": discrepancy_title(discrepancy)},
        reason=reason,
    )
    return resolution


@transaction.atomic
def close_incoming_shipment(*, actor, shipment_id):
    """Close an open shipment once its verification is recorded and every discrepancy resolved.

    The row lock is the one link_specimens takes, so a registration naming the shipment either
    commits first (and is counted here) or waits and then finds it closed.
    """
    require_role(actor, *OPERATE_ROLES)
    shipment = _lock(shipment_id)
    _require_open(shipment, "close it")
    blockers = close_blockers(shipment)
    if blockers:
        raise ValidationError(
            f"{shipment.number} cannot close yet. " + " ".join(blockers), code="not_ready"
        )
    shipment.status = IncomingShipment.Status.CLOSED
    shipment.save(update_fields=["status"])
    record_event(
        actor=actor,
        action="distribution.incoming_shipment_closed",
        obj=shipment,
        before={"status": IncomingShipment.Status.OPEN},
        after={
            "status": shipment.status,
            "specimens_registered": shipment.specimen_links.count(),
            "discrepancies_resolved": shipment.discrepancies.count(),
        },
    )
    return shipment
