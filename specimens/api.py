"""Bearer-only inventory reads. Keep response fields and log metadata explicit."""

import json
from base64 import urlsafe_b64encode
from functools import wraps

from cryptography.fernet import Fernet, InvalidToken
from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.db.models.functions import Length
from django.http import JsonResponse, QueryDict
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from accounts.roles import require_role
from accounts.tokens import bearer_token
from storage.lists import ACTIVE_POSITIONS
from storage.models import Position

from . import exports, queries, services
from .list_forms import SpecimenFilter
from .models import Specimen
from .openapi import description


def _read_only(view):
    @csrf_exempt  # No cookie authority. Refuse every method except GET, including HEAD.
    @never_cache
    @transaction.atomic
    @wraps(view)
    def authorized(request, **kwargs):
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
            response = view(request, token, **kwargs)
        except PermissionDenied:
            return JsonResponse({"detail": "Staff role required."}, status=403)
        token.last_used_at = now
        token.save(update_fields=["last_used_at"])
        return response

    return authorized


def _success(request, token, data, count):
    response = JsonResponse(data)
    request.api_access = (token.owner_id, token.pk, count)
    return response


def _page(queryset):
    # Load the entire page together, including current holds in their history order.
    return list(
        queryset.select_related("parent").annotate(
            scopes=ArraySubquery(services.active_holds(OuterRef("pk")).values("scope"))
        )
    )


def _records(actor, rows):
    paths = queries.locations_for(actor=actor, specimens=rows)
    queries.with_identifiers(rows)
    return [_record(row, paths[row.pk]) for row in rows]


def _record(specimen, path):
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
        "holds": specimen.scopes,
        "identifiers": [
            {"kind": identifier.kind.code, "value": identifier.value}
            for identifier in specimen.current_identifiers
        ],
    }


@_read_only
def specimen_lookup(request, token, accession):
    rows = _page(queries.specimen_queryset({"accession": accession})[:1])
    if not rows:
        return JsonResponse({"detail": "Specimen not found."}, status=404)
    return _success(request, token, _records(token.owner, rows)[0], 1)


def _invalid(*fields):
    # Form messages can quote supplied participant codes or other private input.
    return JsonResponse({"detail": "Invalid parameters.", "fields": fields}, status=400)


@_read_only
def specimen_list(request, token):
    # The filters and sort key can include private text or a collection time.
    # Keep them inside an authenticated, encrypted cursor tied to this token.
    key = salted_hmac("specimens.api.v1.cursor", token.digest, algorithm="sha256")
    cipher = Fernet(urlsafe_b64encode(key.digest()))
    params = request.GET
    cutoff = None
    after = None
    if "cursor" in params:
        if len(params) != 1 or len(params.getlist("cursor")) != 1:
            return _invalid("cursor")
        try:
            query, cutoff, after = json.loads(cipher.decrypt(params["cursor"]))
        except InvalidToken, ValueError:
            return _invalid("cursor")
        params = QueryDict(mutable=True)
        params.update(query)

    form = SpecimenFilter(params)
    if params.keys() - form.fields.keys():
        return _invalid("query")
    errors = {name for name in params if len(params.getlist(name)) != 1}
    errors.update(form.errors)
    sort = params.get("sort", "accession")
    column = queries.SPECIMEN_SORTS.get(sort.removeprefix("-"))
    if not column:
        errors.add("sort")
    if errors:
        return _invalid(*sorted(errors))

    size = form.cleaned_data["per_page"] or 25
    rows = queries.specimen_queryset(form.filters(), sort).alias(width=Length("accession"))
    # Registration, imports and splits allocate VP numbers under the same storage
    # gate. Only a committed number is a safe boundary: an in-flight import can
    # already have registration timestamps. Compare length first past VP-999999.
    if cutoff is None:
        cutoff = rows.order_by("-width", "-accession").values_list("accession", flat=True).first()
        if cutoff is None:
            return _success(request, token, {"count": 0, "next": None, "results": []}, 0)
    rows = rows.filter(Q(width__lt=len(cutoff)) | Q(width=len(cutoff), accession__lte=cutoff))
    count = rows[: exports.MAX_ROWS + 1].count()
    if count > exports.MAX_ROWS:
        return JsonResponse(
            {"detail": f"Narrow the filters to {exports.MAX_ROWS} specimens or fewer."}, status=400
        )

    # Match the register's ordering: the selected column, then ascending UUID even
    # for descending sorts. Resume past the last pair, never at a shifting offset.
    rows = rows.annotate(sort_value=F(column[0]))
    if after:
        value, pk = after
        beyond = Q(sort_value__lt=value) if sort.startswith("-") else Q(sort_value__gt=value)
        rows = rows.filter(beyond | Q(sort_value=value, pk__gt=pk))
    page = _page(rows[: size + 1])
    next_url = None
    if len(page) > size:
        page.pop()
        last = page[-1]
        # Encode text once, without percent escapes or form padding.
        query = {k: v.strip() for k, v in params.items() if v.strip()}
        state = [query, cutoff, [str(last.sort_value), str(last.pk)]]
        cursor = cipher.encrypt(json.dumps(state, ensure_ascii=False).encode()).decode()
        next_url = reverse("api-specimens", query={"cursor": cursor})
        if len(f"GET {next_url} HTTP/1.1".encode()) > 8190:  # Gunicorn limit in Dockerfile
            return JsonResponse({"detail": "Shorten the filters to page results."}, status=400)
    results = _records(token.owner, page)
    return _success(
        request, token, {"count": count, "next": next_url, "results": results}, len(results)
    )


@_read_only
def box_lookup(request, token, code):
    # Read the active grid, its path, claims and specimen IDs in one snapshot.
    occupant = Specimen.objects.filter(occupancy_id=OuterRef("occupancy__pk"))
    cells = (
        Position.objects.filter(ACTIVE_POSITIONS, box__code=code.upper())
        .select_related("box__node__unit__room__site", "box__container_type")
        .annotate(claim=F("occupancy__pk"), specimen_id=Subquery(occupant.values("accession")))
        .order_by("row", "column")
    )
    if not cells:
        return JsonResponse({"detail": "Active box not found."}, status=404)
    box = cells[0].box
    unit = box.node.unit
    positions = [
        {
            "row": cell.row,
            "column": cell.column,
            "label": cell.label,
            "state": "occupied" if cell.claim else "blocked" if cell.blocked else "free",
            "specimen_id": cell.specimen_id,
        }
        for cell in cells
    ]
    data = {
        "path": {
            "site": unit.room.site.code,
            "room": unit.room.code,
            "unit": unit.code,
            "nodes": box.node.path.split("/"),
            "box": box.code,
        },
        "grid": {"rows": box.container_type.rows, "columns": box.container_type.columns},
        "positions": positions,
    }
    return _success(request, token, data, len(positions))


@_read_only
def openapi(request, token):
    return _success(request, token, description(), 1)
