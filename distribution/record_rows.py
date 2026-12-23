"""The specimen record's Distribution rows (specimens.record_links): presentation only.

The requests that allocated the specimen and the participant's consents, each with its status,
and the end of use of its shipped items, for a user with distribution read access.
`specimen_arrival` is the incoming shipment the specimen arrived in (specimens.arrivals).
"""

from django.urls import reverse

from accounts.roles import has_role

from . import queries
from .incoming_models import IncomingShipmentSpecimen
from .models import Allocation, Consent, ShipmentItem, StudyVisit
from .services import READ_ROLES
from .templatetags.distribution import MODELS, TONES


def specimen_rows(user, specimen):
    if not has_role(user, *READ_ROLES):
        return []
    rows, seen = [], set()
    if specimen.visit_id:
        visit = StudyVisit.objects.select_related("study").get(pk=specimen.visit_id)
        rows.append(
            {
                "label": f"{visit.study.code} · {visit.code} · {specimen.visit_label}",
                "url": reverse("distribution:study-detail", args=[visit.study_id])
                + "#visits-heading",
                "status_label": "Study visit" if visit.is_active else "Retired visit",
                "status_tone": "neutral",
            }
        )
    allocations = (
        Allocation.objects.filter(specimen_id=specimen.pk)
        .select_related("request")
        .order_by("allocated_at", "pk")
    )
    for allocation in allocations:
        request = allocation.request
        if request.pk in seen:
            continue
        seen.add(request.pk)
        rows.append(
            {
                "label": request.number,
                "url": reverse("distribution:request-detail", args=[request.pk]),
                "status_label": MODELS["request"](request.status).label,
                "status_tone": TONES["request"][request.status],
            }
        )
    if seen:
        shipped = ShipmentItem.objects.filter(specimen=specimen).select_related("shipment")
        for item in queries.with_end_of_use(shipped).order_by("shipment__dispatched_at"):
            if not (label := queries.end_of_use_label(item)):
                continue
            if item.destruction_id and not item.returned_id:
                url = reverse("distribution:consent-detail", args=[item.destruction_consent_id])
                url += f"#follow-up-{item.destruction_id}"
            else:
                url = reverse("distribution:shipment-detail", args=[item.shipment_id])
                url += f"#end-of-use-{item.pk}"
            rows.append(
                {
                    "label": f"{item.shipment.number} · End of use",
                    "url": url,
                    "status_label": label,
                    "status_tone": "neutral",
                }
            )
    if specimen.participant_id:
        consents = (
            Consent.objects.filter(participant_id=specimen.participant_id)
            .select_related("participant", "study")
            .order_by("study__code")
        )
        for consent in consents:
            rows.append(
                {
                    "label": f"{consent.participant.code} · {consent.study.code}",
                    "url": reverse("distribution:consent-detail", args=[consent.pk]),
                    "status_label": MODELS["consent"](consent.status).label,
                    "status_tone": TONES["consent"][consent.status],
                }
            )
    return rows


def specimen_arrival(user, specimen):
    if not has_role(user, *READ_ROLES):
        return None
    link = (
        IncomingShipmentSpecimen.objects.filter(specimen_id=specimen.pk)
        .select_related("shipment")
        .first()
    )
    if link is None:
        return None
    shipment = link.shipment
    return {
        "label": shipment.number,
        "url": reverse("distribution:incoming-shipment-detail", args=[shipment.pk]),
        "status_label": shipment.get_status_display(),
        "status_tone": shipment.status_tone,
    }
