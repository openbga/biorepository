"""OpenAPI 3.1 description of the read-only inventory routes."""

from django import forms

from .list_forms import SpecimenFilter
from .models import Hold, Specimen
from .queries import SPECIMEN_SORTS

TEXT = {"type": "string"}
OPTIONAL_TEXT = {"type": ["string", "null"]}
INTEGER = {"type": "integer"}


def _array(items):
    return {"type": "array", "items": items}


def _object(**fields):
    return {"type": "object", "required": list(fields), "properties": fields}


PATH = {"site": TEXT, "room": TEXT, "unit": TEXT, "nodes": _array(TEXT), "box": TEXT}
SPECIMEN = _object(
    specimen_id=TEXT,
    type=TEXT,
    container=TEXT,
    status={"type": "string", "enum": Specimen.Status.values},
    quantity={"type": "string", "description": "Exact decimal in the recorded unit."},
    unit=TEXT,
    parent_id=OPTIONAL_TEXT,
    storage={"oneOf": [_object(**PATH, position=TEXT), {"type": "null"}]},
    holds=_array({"type": "string", "enum": Hold.Scope.values}),
    identifiers=_array(_object(kind=TEXT, value=TEXT)),
)
BOX = _object(
    path=_object(**PATH),
    grid=_object(rows=INTEGER, columns=INTEGER),
    positions=_array(
        _object(
            row=INTEGER,
            column=INTEGER,
            label=TEXT,
            state={"type": "string", "enum": ["free", "blocked", "occupied"]},
            specimen_id=OPTIONAL_TEXT,
        )
    ),
)
PAGE = _object(
    count=INTEGER,
    next={
        **OPTIONAL_TEXT,
        "description": "Follow this relative URL unchanged with the same token.",
    },
    results=_array({"$ref": "#/components/schemas/Specimen"}),
)


def _filter_schema(name, field):
    if name == "sort":
        sorts = [prefix + key for key in SPECIMEN_SORTS for prefix in ("", "-")]
        return {"type": "string", "enum": sorts, "default": "accession"}
    if isinstance(field, forms.ModelChoiceField):
        return {"type": "string", "format": "uuid"}
    if isinstance(field, forms.ChoiceField):
        choices = [key for key, _ in field.choices if key != ""]
        if name == "per_page":
            return {"type": "integer", "enum": choices, "default": 25}
        return {"type": "string", "enum": choices}
    if isinstance(field, forms.DateTimeField):
        return {"type": "string", "format": "date-time"}
    if isinstance(field, forms.DateField):
        return {"type": "string", "format": "date"}
    if isinstance(field, forms.DecimalField):
        return {"type": "string", "description": "Exact decimal, up to six fractional digits."}
    return TEXT


def _parameters():
    # Publish codes and accepted values, never staff-entered names or record lists.
    return [
        {"name": name, "in": "query", "schema": _filter_schema(name, field)}
        for name, field in SpecimenFilter().fields.items()
    ] + [
        {
            "name": "cursor",
            "in": "query",
            "description": "From next. Use alone, without additional filters.",
            "schema": TEXT,
        }
    ]


def _response(description, schema):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _get(summary, schema, *, parameter=None, listing=False):
    error = _object(detail=TEXT)
    responses = {
        "200": _response(summary, schema),
        "401": _response("Valid token required", error),
        "403": _response("Staff role required", error),
        "405": _response("GET only", error),
    }
    parameters = []
    if parameter:
        parameters.append({"name": parameter, "in": "path", "required": True, "schema": TEXT})
        responses["404"] = _response("Record not found", error)
    if listing:
        parameters = _parameters()
        responses["400"] = _response(
            "Invalid parameters, excessive link length or too many matches",
            {
                "type": "object",
                "required": ["detail"],
                "properties": {"detail": TEXT, "fields": _array(TEXT)},
            },
        )
    return {"get": {"summary": summary, "parameters": parameters, "responses": responses}}


def description():
    return {
        "openapi": "3.1.0",
        "info": {"title": "OpenBGA Biorepository", "version": "1.0.0"},
        "security": [{"bearer": []}],
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "schemas": {"Specimen": SPECIMEN},
        },
        "paths": {
            "/api/v1/specimens/": _get("List matching specimens", PAGE, listing=True),
            "/api/v1/specimens/{accession}/": _get(
                "Look up a specimen",
                {"$ref": "#/components/schemas/Specimen"},
                parameter="accession",
            ),
            "/api/v1/boxes/{code}/": _get("Read active box positions", BOX, parameter="code"),
            "/api/v1/openapi.json": _get("Read the OpenAPI description", {"type": "object"}),
        },
    }
