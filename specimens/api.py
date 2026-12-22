"""Read-only specimen interface. Keep the response an explicit allow-list."""

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from accounts.roles import require_role
from accounts.tokens import bearer_token

from . import queries, services


def _record(actor, specimen):
    path = queries.locations_for(actor=actor, specimens=[specimen])[specimen.pk]
    queries.with_identifiers([specimen])
    return {
        "specimen_id": specimen.accession,
        "type": specimen.specimen_type.code,
        "container": specimen.container_type.code,
        "status": specimen.status,
        "quantity": str(specimen.quantity_on_hand),
        "unit": specimen.unit.code,
        "parent_id": specimen.parent.accession if specimen.parent_id else None,
        "storage": {
            "site": path["site"]["code"],
            "room": path["room"]["code"],
            "unit": path["unit"]["code"],
            "nodes": [node["code"] for node in path["nodes"]],
            "box": path["box"]["code"],
            "position": path["position"]["label"],
        }
        if path
        else None,
        "holds": list(services.active_holds(specimen).values_list("scope", flat=True)),
        "identifiers": [
            {"kind": identifier.kind.code, "value": identifier.value}
            for identifier in specimen.current_identifiers
        ],
    }


@csrf_exempt  # No cookie authority. Refuse every method except GET, including HEAD.
@never_cache
@transaction.atomic
def specimen_lookup(request, accession):
    token = bearer_token(request)
    request.api_access = (token.owner_id, token.pk, 0) if token else (None, None, 0)
    if request.method != "GET":
        return JsonResponse({"detail": "GET only."}, status=405, headers={"Allow": "GET"})
    now = timezone.now()
    if (
        not token
        or token.revoked_at
        or token.expires_at <= now
        or not token.owner.is_active
        or token.owner.credentials_locked
    ):
        return JsonResponse(
            {"detail": "A valid access token is required."},
            status=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        require_role(token.owner, *services.READ_ROLES)
        specimen = (
            queries.specimen_queryset({"accession": accession}).select_related("parent").first()
        )
        data = _record(token.owner, specimen) if specimen else None
    except PermissionDenied:
        return JsonResponse({"detail": "Staff role required."}, status=403)
    token.last_used_at = now
    token.save(update_fields=["last_used_at"])
    if data is None:
        return JsonResponse({"detail": "Specimen not found."}, status=404)
    response = JsonResponse(data)
    request.api_access = (token.owner_id, token.pk, 1)
    return response
