"""Links to individual entries in a paginated equipment record."""

from django.urls import reverse


def service_event_url(equipment_id, event_id):
    return reverse(
        "equipment:equipment-detail",
        args=[equipment_id],
        query={"service_page": f"event-{event_id}"},
        fragment=f"service-{event_id}",
    )
