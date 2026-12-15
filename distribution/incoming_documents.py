"""The incoming shipment verification report: a PDF for the sender, built from the record.

It states the current receipt version (received date and time, tracking number, counts,
condition), the verification and who made it, and every discrepancy with its resolution. It names
specimens only by the sender's reference and the opaque specimen ID, never a participant code.
It is generated only for a closed shipment, whose current receipt version is verified and whose
discrepancies are all resolved; a correction that reopens the shipment withholds it until the
shipment closes again.

Rendered with WeasyPrint outside any transaction, from the application's template and stylesheet
with escaped data, external and file fetches refused (documents._pdf). Each successful render is
recorded (OutputRecord with identifiers and counts, never the bytes) and audited on the shipment.
Nothing is emailed: staff send the file through their usual channel.
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.roles import require_role
from core.timezones import format_recorded_time

from . import incoming_services as services
from .documents import _pdf, _record, repository_name
from .incoming_models import IncomingShipment
from .models import OutputRecord
from .services import READ_ROLES

TEMPLATE = "distribution/pdf/incoming_verification_report.html"
TEMPLATE_VERSION = 1


def _person(user):
    return (user.get_full_name() or user.get_username()) if user else ""


@transaction.atomic
def report_context(*, actor, shipment_id):
    """Everything the report shows; refused unless the shipment is closed."""
    require_role(actor, *READ_ROLES)
    # Hold the same lock as corrections and discrepancies only while collecting the
    # facts. A corrected version must never contribute rows to an earlier report.
    shipment = services._lock(shipment_id)
    blocker = services.report_blocker(shipment)
    if blocker:
        raise ValidationError(
            f"The verification report of {shipment.number} is not available yet. {blocker}",
            code="not_ready",
        )
    receipt = shipment.receipt
    sender = receipt.institution.name
    verification = services.current_verification(shipment)
    discrepancies = list(
        shipment.discrepancies.select_related(
            "specimen", "recorded_by", "resolution__resolved_by"
        ).order_by("sequence")
    )
    rows = [
        {
            "label": d.label,
            "kind": d.get_kind_display(),
            "subject": services.discrepancy_subject(d),
            "note": d.note,
            "recorded": format_recorded_time(d.recorded_at),
            "recorded_by": _person(d.recorded_by),
            "reason": d.resolution.reason,
            "resolved": format_recorded_time(d.resolution.resolved_at),
            "resolved_by": _person(d.resolution.resolved_by),
        }
        for d in discrepancies
    ]
    versions = services.receipt_versions(shipment)
    origin = verification.carried_from if verification and verification.carried_from_id else None
    while origin is not None and origin.carried_from_id:
        origin = origin.carried_from
    return {
        "shipment": shipment,
        "sender": sender,
        "receipt": receipt,
        "received_at": format_recorded_time(receipt.received_at),
        "verification": verification,
        "verified_at": format_recorded_time(verification.verified_at),
        "verified_by": _person(verification.verified_by),
        "verified_version": origin.receipt.version if origin else receipt.version,
        "discrepancies": rows,
        "corrections": [
            {
                "version": version.version,
                "recorded": format_recorded_time(version.recorded_at),
                "recorded_by": _person(version.recorded_by),
                "reason": version.reason,
            }
            for version in reversed(versions)
            if version.version > 1
        ],
        "specimens_registered": shipment.specimen_links.count(),
        "repository_name": repository_name(),
        "generated_at": format_recorded_time(timezone.now().replace(microsecond=0)),
        "generated_by": _person(actor),
    }


def report_html(*, actor, shipment_id):
    context = report_context(actor=actor, shipment_id=shipment_id)
    return context, render_to_string(TEMPLATE, context)


def render_verification_report(*, actor, shipment_id):
    """PDF bytes of the shipment's verification report; the generation is recorded and audited."""
    context, html = report_html(actor=actor, shipment_id=shipment_id)
    pdf = _pdf(html)
    shipment, receipt = context["shipment"], context["receipt"]
    _record_current(actor, shipment, receipt, len(context["discrepancies"]))
    return shipment, pdf


@transaction.atomic
def _record_current(actor, shipment, receipt, count):
    current = services._lock(shipment.pk)
    if current.receipt_id != receipt.pk or current.status != IncomingShipment.Status.CLOSED:
        raise ValidationError(
            "The receipt changed during printing. Check the current version and try again.",
            code="stale_revision",
        )
    _record(
        actor,
        OutputRecord.Kind.VERIFICATION,
        count,
        {
            "incoming_shipment": shipment.number,
            "receipt_version": receipt.version,
            "template_version": TEMPLATE_VERSION,
        },
        shipment,
        "distribution.incoming_report_generated",
        "Verification report generated (sending it is not recorded)",
    )
