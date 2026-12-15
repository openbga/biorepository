"""One definition per list of the request and shipment pages: filters, query, sorts, search and
CSV columns. The list pages (request_views) and the CSV exports (distribution.exports) both read
these specs, so a download always matches what the list shows. An invalid filter returns no rows,
never all of them. Every role that can read distribution pages reads every row (no row-level
scoping: the pages are staff-only).
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from django import forms
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from accounts.roles import can_decide_requests
from core.register_dates import RegisterDateField, on_local_dates, validate_date_range
from specimens.queries import normalize_accession

from . import queries
from .models import (
    Agreement,
    Allocation,
    Institution,
    Investigator,
    RequestDecision,
    RequestSubmission,
    ReturnReview,
    Shipment,
    ShipmentItem,
    ShipmentReceipt,
    SpecimenRequest,
    SpecimenReturn,
)

PAGE_SIZES = [(size, f"{size} rows") for size in (25, 50, 100)]
REQUEST_NUMBER = re.compile(r"^(?:RQ-?)?0*(\d{1,12})$", re.I)
SHIPMENT_NUMBER = re.compile(r"^(?:SH-?)?0*(\d{1,12})$", re.I)


def person(user):
    return (user.get_full_name() or user.get_username()) if user else ""


def local(value):
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S") if value else ""


# --- filter forms ---------------------------------------------------------------------------


class ListFilter(forms.Form):
    q = forms.CharField(label="Search", required=False, max_length=200)
    per_page = forms.TypedChoiceField(
        label="Rows per page", choices=PAGE_SIZES, coerce=int, required=False
    )
    sort = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user


def _choice(label, choices, any_label):
    return forms.ChoiceField(label=label, choices=[("", any_label), *choices], required=False)


def _specimen_field():
    return forms.CharField(
        label="Specimen",
        required=False,
        max_length=40,
        help_text="Specimen ID, for example VP-000123.",
    )


def _until_field(label, records):
    """An instant (ISO 8601 with its UTC offset) the list stops at, inclusive. Repository
    indicators' current-month links set it to the moment their figures were calculated, so the
    list holds the records counted, not those recorded later that day. No control shows it: it
    is carried by the toolbar and the CSV download and removed from its chip."""
    return forms.DateTimeField(
        label=label,
        required=False,
        widget=forms.HiddenInput(),
        help_text=f"{records} recorded at or before this moment.",
    )


REQUEST_STATUS = [
    ("open", "Open (not final)"),
    *SpecimenRequest.Status.choices,
]


class RequestFilter(ListFilter):
    decided_from = RegisterDateField("Decision from")
    decided_to = RegisterDateField("Decision to")
    decided_until = _until_field("Decision up to", "Decisions")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget = forms.SearchInput(
            attrs={"placeholder": "Request number or title"}
        )
        self.fields["status"] = _choice("Status", REQUEST_STATUS, "Any status")
        self.fields["investigator"] = forms.ModelChoiceField(
            label="Investigator",
            queryset=Investigator.objects.order_by("code"),
            required=False,
            empty_label="Any investigator",
        )
        self.fields["institution"] = forms.ModelChoiceField(
            label="Institution",
            queryset=Institution.objects.order_by("code"),
            required=False,
            empty_label="Any institution",
        )
        self.fields["specimen"] = _specimen_field()
        self.fields["specimen"].help_text += " Requests that have allocated it."
        self.fields["to_pick"] = forms.BooleanField(
            label="Specimens to pick",
            required=False,
            help_text="Requests with allocated specimens not yet picked.",
        )
        self.fields["unallocated"] = forms.BooleanField(
            label="Approved with nothing allocated",
            required=False,
            help_text="Approved requests with no allocated, picked or shipped specimens.",
        )
        if self.user is not None and can_decide_requests(self.user):
            self.fields["awaiting_me"] = forms.BooleanField(
                label="Awaiting my decision",
                required=False,
                help_text="Submitted requests you did not create or submit.",
            )

    def clean(self):
        cleaned = super().clean()
        validate_date_range(self, "decided_from", "decided_to")
        if "awaiting_me" in self.data and "awaiting_me" not in self.fields:
            raise forms.ValidationError(
                "Awaiting my decision requires request decision permission. "
                "Apply the available filters to continue."
            )
        return cleaned

    def clean_specimen(self):
        return normalize_accession(self.cleaned_data.get("specimen") or "")


SHIPMENT_STATES = [
    ("open", "In preparation (draft or packed)"),
    *Shipment.State.choices,
]


class ShipmentFilter(ListFilter):
    agreement = forms.ModelChoiceField(
        label="Agreement",
        queryset=Agreement.objects.order_by("-pk"),
        empty_label="Any agreement",
        required=False,
    )
    end_use = _choice(
        "End of use", [("pending", "Missing under an ended agreement")], "Any end of use"
    )
    dispatched_from = RegisterDateField("Dispatch from")
    dispatched_to = RegisterDateField("Dispatch to")
    dispatched_until = _until_field("Dispatch up to", "Dispatches")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget = forms.SearchInput(
            attrs={"placeholder": "Shipment or request number, tracking, institution"}
        )
        self.fields["state"] = _choice("State", SHIPMENT_STATES, "Any state")
        self.fields["institution"] = forms.ModelChoiceField(
            label="Institution",
            queryset=Institution.objects.order_by("code"),
            required=False,
            empty_label="Any institution",
            help_text="The request's institution.",
        )
        self.fields["specimen"] = _specimen_field()
        self.fields["specimen"].help_text += " Shipments that contain or contained it."

    def clean(self):
        cleaned = super().clean()
        for key in self.data:
            if key not in self.fields and key != "page":
                raise forms.ValidationError("Unknown shipment filter. Clear the filters and retry.")
            if hasattr(self.data, "getlist") and len(self.data.getlist(key)) > 1:
                raise forms.ValidationError("Choose only one value for each shipment filter.")
        validate_date_range(self, "dispatched_from", "dispatched_to")
        return cleaned

    def clean_specimen(self):
        return normalize_accession(self.cleaned_data.get("specimen") or "")


RETURN_STATES = [
    ("awaiting", "Awaiting review"),
    ("kept", "Kept on hold"),
    ("released", "Released for use"),
]


class ReturnFilter(ListFilter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget = forms.SearchInput(
            attrs={"placeholder": "Specimen ID or shipment number"}
        )
        self.fields["review"] = _choice("Review", RETURN_STATES, "Any review state")


# --- queries --------------------------------------------------------------------------------


def _on_local_dates(queryset, timestamp_field, start, end, until=None):
    """Rows whose timestamp falls on the local dates `start` to `end` (TIME_ZONE, both
    inclusive) and, when given, at or before the instant `until`."""
    if until is not None:
        queryset = queryset.filter(**{f"{timestamp_field}__lte": until})
    return on_local_dates(queryset, timestamp_field, start, end)


def request_rows(cleaned, user):
    queryset = SpecimenRequest.objects.select_related("investigator", "institution").annotate(
        line_count=Count("items", distinct=True),
        open_count=Count(
            "allocations",
            filter=Q(allocations__state__in=Allocation.OPEN),
            distinct=True,
        ),
        shipped_count=Count(
            "allocations", filter=Q(allocations__state=Allocation.State.SHIPPED), distinct=True
        ),
    )
    status = cleaned.get("status")
    if status == "open":
        queryset = queryset.exclude(status__in=SpecimenRequest.FINAL)
    elif status:
        queryset = queryset.filter(status=status)
    if cleaned.get("investigator"):
        queryset = queryset.filter(investigator=cleaned["investigator"])
    if cleaned.get("institution"):
        queryset = queryset.filter(institution=cleaned["institution"])
    if cleaned.get("specimen"):
        queryset = queryset.filter(
            pk__in=Allocation.objects.filter(specimen__accession=cleaned["specimen"]).values(
                "request_id"
            )
        )
    if cleaned.get("to_pick"):
        queryset = queryset.filter(
            Exists(
                Allocation.objects.filter(request=OuterRef("pk"), state=Allocation.State.ALLOCATED)
            )
        )
    if cleaned.get("unallocated"):
        taken = Allocation.objects.filter(request=OuterRef("pk")).exclude(
            state=Allocation.State.RELEASED
        )
        queryset = queryset.filter(~Exists(taken), status=SpecimenRequest.Status.APPROVED)
    if cleaned.get("awaiting_me"):
        queryset = awaiting_decision(user, queryset)
    decided = [cleaned.get(name) for name in ("decided_from", "decided_to", "decided_until")]
    decisions = RequestDecision.objects.filter(submission__request=OuterRef("pk"))
    if any(decided):
        # One decision meets every bound (Exists): the dates and the instant.
        decisions = _on_local_dates(decisions, "recorded_at", *decided)
        queryset = queryset.filter(Exists(decisions))
    # Decided: the latest decision, or the latest one that meets the decision filters, so a
    # filtered row shows why it matched.
    latest = decisions.order_by("-recorded_at", "-pk").values("recorded_at")[:1]
    return queryset.annotate(decided_at=Subquery(latest))


def awaiting_decision(user, queryset=None):
    """Submitted requests this user may decide: not created by them, latest submission not
    theirs (the service repeats both checks under lock). The dashboard queue counts these rows."""
    latest = RequestSubmission.objects.filter(
        request=OuterRef("pk"), number=OuterRef("latest_submission")
    )
    queryset = SpecimenRequest.objects.all() if queryset is None else queryset
    return (
        queryset.filter(status=SpecimenRequest.Status.SUBMITTED)
        .exclude(created_by=user)
        .exclude(Exists(latest.filter(submitted_by=user)))
    )


def search_requests(queryset, text):
    match = REQUEST_NUMBER.match(text.strip())
    condition = Q(title__icontains=text)
    if match:
        condition |= Q(pk=int(match.group(1)))
    return queryset.filter(condition)


def _effective_condition():
    return Subquery(
        ShipmentReceipt.objects.filter(shipment=OuterRef("pk"), corrected_by__isnull=True)
        .order_by("-recorded_at", "-id")
        .values("condition")[:1]
    )


def counted_dispatches(queryset):
    """Shipments whose dispatch counts: dispatched (a dispatch time is recorded) and not cancelled.
    The Shipments register's dispatch-date filter and the approval-to-dispatch indicator
    (distribution.indicators) both select dispatches with this, so a linked count and the rows
    it opens agree."""
    return queryset.filter(dispatched_at__isnull=False).exclude(state=Shipment.State.CANCELLED)


def shipment_rows(cleaned, user):
    queryset = Shipment.objects.select_related("request", "request__institution").annotate(
        planned_count=Count("allocations", distinct=True),
        item_count=Count("items", distinct=True),
        receipt_condition=_effective_condition(),
    )
    state = cleaned.get("state")
    if state == "open":
        queryset = queryset.filter(state__in=(Shipment.State.DRAFT, Shipment.State.PACKED))
    elif state:
        queryset = queryset.filter(state=state)
    if cleaned.get("institution"):
        queryset = queryset.filter(request__institution=cleaned["institution"])
    if cleaned.get("specimen"):
        accession = cleaned["specimen"]
        queryset = queryset.filter(
            Q(pk__in=ShipmentItem.objects.filter(accession=accession).values("shipment_id"))
            | Q(
                pk__in=Allocation.objects.filter(
                    specimen__accession=accession, shipment__isnull=False
                ).values("shipment_id")
            )
        )
    if cleaned.get("agreement"):
        queryset = queryset.filter(
            Q(dispatched_under=cleaned["agreement"])
            | Q(dispatched_at__isnull=True, request__agreement=cleaned["agreement"])
        )
    if cleaned.get("end_use") == "pending":
        queryset = queries.awaiting_end_of_use(queryset)
    dispatched = [
        cleaned.get(name) for name in ("dispatched_from", "dispatched_to", "dispatched_until")
    ]
    if any(dispatched):
        queryset = _on_local_dates(counted_dispatches(queryset), "dispatched_at", *dispatched)
    return queryset


def search_shipments(queryset, text):
    condition = Q(tracking__icontains=text) | Q(ship_to_institution__icontains=text)
    shipment = SHIPMENT_NUMBER.match(text.strip())
    if shipment and not text.strip().upper().startswith("RQ"):
        condition |= Q(pk=int(shipment.group(1)))
    request = REQUEST_NUMBER.match(text.strip())
    if request and not text.strip().upper().startswith("SH"):
        condition |= Q(request_id=int(request.group(1)))
    return queryset.filter(condition)


def with_review_state(queryset):
    released = ReturnReview.objects.filter(specimen_return=OuterRef("pk"), decision="release")
    reviewed = ReturnReview.objects.filter(specimen_return=OuterRef("pk"))
    return queryset.annotate(is_released=Exists(released), is_reviewed=Exists(reviewed))


def review_state(row):
    if row.is_released:
        return "released"
    return "kept" if row.is_reviewed else "awaiting"


def return_rows(cleaned, user):
    queryset = with_review_state(
        SpecimenReturn.objects.select_related("shipment", "item", "unit", "actor", "specimen")
    )
    review = cleaned.get("review")
    if review == "awaiting":
        queryset = queryset.filter(is_reviewed=False)
    elif review == "kept":
        queryset = queryset.filter(is_reviewed=True, is_released=False)
    elif review == "released":
        queryset = queryset.filter(is_released=True)
    return queryset


def search_returns(queryset, text):
    condition = Q(item__accession__icontains=text.strip())
    shipment = SHIPMENT_NUMBER.match(text.strip())
    if shipment:
        condition |= Q(shipment_id=int(shipment.group(1)))
    return queryset.filter(condition)


# --- CSV columns ----------------------------------------------------------------------------


def _amount(value):
    return format(value.normalize(), "f") if value is not None else ""


REVIEW_LABELS = dict(RETURN_STATES)

EXPORT = {
    "request": (
        ("request", lambda o: o.number),
        ("status", lambda o: o.get_status_display()),
        ("title", lambda o: o.title),
        ("investigator", lambda o: o.investigator.code),
        ("institution", lambda o: o.institution.code),
        ("received_via", lambda o: o.get_received_via_display()),
        ("lines", lambda o: o.line_count),
        ("allocated_or_picked", lambda o: o.open_count),
        ("shipped", lambda o: o.shipped_count),
        ("needed_by", lambda o: o.needed_by.isoformat() if o.needed_by else ""),
        ("agreement", lambda o: f"AG-{o.agreement_id:06d}" if o.agreement_id else ""),
        ("created_at", lambda o: local(o.created_at)),
        # Appended last so readers of the file by position keep their columns.
        ("decided_at", lambda o: local(o.decided_at)),
    ),
    "shipment": (
        ("shipment", lambda o: o.number),
        ("state", lambda o: o.get_state_display()),
        ("request", lambda o: o.request.number),
        ("ship_to_institution", lambda o: o.ship_to_institution),
        ("courier", lambda o: o.courier),
        ("tracking", lambda o: o.tracking),
        ("specimens", lambda o: o.item_count if o.is_sent else o.planned_count),
        ("temperature_class", lambda o: o.get_temperature_class_display()),
        ("refrigerant", lambda o: o.get_refrigerant_display()),
        ("dry_ice_kg", lambda o: _amount(o.dry_ice_kg)),
        ("classification_declared_by_shipper", lambda o: o.get_classification_display()),
        ("package_count", lambda o: o.package_count if o.package_count is not None else ""),
        ("packed_at", lambda o: local(o.packed_at)),
        ("dispatched_at", lambda o: local(o.dispatched_at)),
        (
            "receipt_condition",
            lambda o: dict(ShipmentReceipt.Condition.choices).get(o.receipt_condition or "", ""),
        ),
    ),
    "return": (
        ("specimen", lambda o: o.item.accession),
        ("shipment", lambda o: o.shipment.number),
        ("returned_at", lambda o: local(o.occurred_at)),
        ("quantity", lambda o: _amount(o.quantity)),
        ("unit", lambda o: o.unit.code),
        ("thaws_reported", lambda o: o.thaw_count if o.thaw_count is not None else "not known"),
        ("review", lambda o: REVIEW_LABELS[review_state(o)]),
        ("recorded_by", lambda o: person(o.actor)),
    ),
}


# --- specs ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ListSpec:
    key: str
    title: str
    noun: str
    build: Callable  # (cleaned, user) -> queryset
    empty: Callable  # no rows, with every annotation a sort column names
    columns: dict  # sort key -> ORM ordering field
    default_sort: str
    form_class: type
    search: Callable
    inline: tuple = ()
    more: tuple = ()
    carried: tuple = ()  # filters without a control, carried as hidden inputs (_until_field)
    export_columns: tuple = field(default=())
    blank_last: tuple = ()  # sort keys whose value can be empty; empty values sort last


SPECS = {
    "request": ListSpec(
        key="request",
        title="Requests",
        noun="requests",
        build=request_rows,
        # The empty list keeps the Decided annotation, so sorting by it still works.
        empty=lambda: request_rows({}, None).none(),
        columns={
            "number": "id",
            "status": "status",
            "title": "title",
            "investigator": "investigator__code",
            "needed": "needed_by",
            "decided": "decided_at",
            "created": "created_at",
        },
        default_sort="-number",
        form_class=RequestFilter,
        search=search_requests,
        inline=("status", "investigator", "institution"),
        more=("decided_from", "decided_to", "specimen", "to_pick", "unallocated", "awaiting_me"),
        carried=("decided_until",),
        export_columns=EXPORT["request"],
        blank_last=("needed", "decided"),
    ),
    "shipment": ListSpec(
        key="shipment",
        title="Shipments",
        noun="shipments",
        build=shipment_rows,
        empty=Shipment.objects.none,
        columns={
            "number": "id",
            "state": "state",
            "request": "request_id",
            "institution": "ship_to_institution",
            "packed": "packed_at",
            "dispatched": "dispatched_at",
        },
        default_sort="-number",
        form_class=ShipmentFilter,
        search=search_shipments,
        inline=("state", "institution"),
        more=("dispatched_from", "dispatched_to", "specimen", "agreement", "end_use"),
        carried=("dispatched_until",),
        export_columns=EXPORT["shipment"],
        blank_last=("packed", "dispatched"),
    ),
    "return": ListSpec(
        key="return",
        title="Shipments",
        noun="returns",
        build=return_rows,
        empty=SpecimenReturn.objects.none,
        columns={
            "specimen": "item__accession",
            "shipment": "shipment_id",
            "returned": "occurred_at",
        },
        default_sort="-returned",
        form_class=ReturnFilter,
        search=search_returns,
        inline=("review",),
        export_columns=EXPORT["return"],
    ),
}

# URL kind (distribution:export) -> list spec key.
EXPORT_KINDS = {"requests": "request", "shipments": "shipment", "returns": "return"}


def filtered(spec, data, user):
    """(form, queryset) for request-style filter data; an invalid form yields no rows."""
    form = spec.form_class(data, user=user)
    if not form.is_valid():
        return form, spec.empty()
    cleaned = form.cleaned_data
    queryset = spec.build(cleaned, user)
    if cleaned.get("q"):
        queryset = spec.search(queryset, cleaned["q"])
    return form, queryset


def ordered(spec, queryset, sort):
    """Apply an allowlisted sort with the primary key as the stable tie-break. Rows with no
    value in a `blank_last` column come last in both directions."""
    key = (sort or spec.default_sort).removeprefix("-")
    if key not in spec.columns:
        sort = spec.default_sort
        key = sort.removeprefix("-")
    prefix = "-" if sort.startswith("-") else ""
    column = prefix + spec.columns[key]
    if key in spec.blank_last:
        value = F(spec.columns[key])
        column = value.desc(nulls_last=True) if prefix else value.asc(nulls_last=True)
    return queryset.order_by(column, prefix + "pk")
