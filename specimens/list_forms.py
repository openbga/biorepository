"""Specimen list filters, catalogue edit form, import upload/commit forms and label selection.

Transport and input shape only: specimens.queries and specimens.services repeat every rule. A
filter form that does not validate yields no rows (never all rows).
"""

import uuid

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Func, IntegerField
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.roles import can_approve_disposal
from core import lookups
from core.grids import GridRequest
from core.register_dates import RegisterDateField, RegisterUntilField, validate_date_range
from storage.forms import GroupedForm
from storage.lists import RackOrShelfFilter, storage_unit_filter
from storage.models import Box

from . import arrivals
from .forms import IdentifierValueField, reason_field
from .importing import MAX_BYTES
from .labels import MAX_LABELS
from .models import (
    NO_IDENTIFYING_TEXT,
    Additive,
    Collection,
    CollectionMethod,
    DisposalCategory,
    DisposalRequest,
    ImportBatch,
    Participant,
    ProcessingMethod,
    QuantityUnit,
    RetentionReview,
    Specimen,
    SpecimenContainerType,
    SpecimenField,
    SpecimenType,
)
from .queries import (
    DISPOSAL_STATES,
    EVENT_KINDS,
    REVIEW_HORIZON_DAYS,
    SPECIMEN_SORTS,
    disposal_queryset,
)
from .services import CATALOGUE_FROZEN

PAGE_SIZES = [(size, f"{size} rows") for size in (25, 50, 100)]
YES_NO = [("", "Any"), ("yes", "Yes"), ("no", "No")]
DISPOSAL_STATE_LABELS = {
    "pending": "Awaiting approval",
    "approved": "Approved, not yet disposed",
    "stale": "Out of date",
    "rejected": "Rejected",
    "cancelled": "Cancelled",
    "executed": "Disposed",
}


class ListFilter(forms.Form):
    q = forms.CharField(label="Search", required=False, max_length=200)
    per_page = forms.TypedChoiceField(
        label="Rows per page", choices=PAGE_SIZES, coerce=int, required=False
    )
    sort = forms.CharField(required=False, widget=forms.HiddenInput())


class CodeChoiceField(forms.CharField):
    """A code typed by the user, resolved to one catalogue record (exact, case-insensitive)."""

    def __init__(self, model, noun, **kwargs):
        self.model, self.noun = model, noun
        kwargs.setdefault("required", False)
        kwargs.setdefault("max_length", 40)
        super().__init__(**kwargs)
        self.widget.attrs.update({"autocapitalize": "characters", "spellcheck": "false"})

    def clean(self, value):
        code = super().clean(value).strip().upper()
        if not code:
            return None
        obj = self.model.objects.filter(code=code).first()
        if obj is None:
            raise ValidationError(f"No {self.noun} has code {code}.", code="invalid")
        return obj


def _field_filters(definition):
    label = f"{definition.name} ({definition.code})"
    if not definition.is_active:
        label += " — retired"
    name = f"field_{definition.code}"
    if definition.field_type == "number":
        for bound, suffix in (("min", "from"), ("max", "to")):
            yield (
                f"field_{bound}_{definition.code}",
                forms.DecimalField(
                    label=f"{label} {suffix}",
                    required=False,
                    max_digits=18,
                    decimal_places=6,
                    widget=forms.NumberInput(
                        attrs={"inputmode": "decimal", "unit": definition.unit}
                    ),
                ),
            )
    elif definition.field_type == "text":
        yield (
            f"field_text_{definition.code}",
            forms.CharField(
                label=f"{label} contains",
                required=False,
                max_length=200,
                help_text="Omit identifying and clinical information.",
            ),
        )
    elif definition.field_type == "boolean":
        yield name, forms.ChoiceField(label=label, required=False, choices=YES_NO)
    else:
        choices = [
            ("", "Any"),
            *((k, f"{v} ({k})") for k, v in definition.options.items()),
            *((k, f"{v} ({k}) — retired") for k, v in definition.retired_options.items()),
        ]
        yield name, forms.ChoiceField(label=label, required=False, choices=choices)


class SpecimenFilter(ListFilter):
    """Pass validated register and specimen field filters through to the shared query."""

    status = forms.ChoiceField(
        label="Status", choices=[("", "Any status"), *Specimen.Status.choices], required=False
    )
    type = forms.ModelChoiceField(
        label="Specimen type",
        queryset=SpecimenType.objects.order_by("code"),
        required=False,
        empty_label="Any type",
    )
    held = forms.ChoiceField(
        label="On hold",
        choices=YES_NO,
        required=False,
        help_text="Any active hold: disposal, use or all-use.",
    )
    container = forms.ModelChoiceField(
        label="Specimen container",
        queryset=SpecimenContainerType.objects.order_by("code"),
        required=False,
        empty_label="Any container",
    )
    participant = CodeChoiceField(Participant, "participant", label="Participant code")
    participant_link = forms.ChoiceField(
        label="Participant link",
        choices=[("", "Any"), ("linked", "Has participant"), ("none", "No participant")],
        required=False,
    )
    collection = forms.ModelChoiceField(
        label="Collection",
        queryset=Collection.objects.order_by("code"),
        required=False,
        empty_label="Any collection",
    )
    collection_method = forms.ModelChoiceField(
        label="Collection method",
        queryset=CollectionMethod.objects.all(),
        required=False,
        empty_label="Any collection method",
    )
    additive = forms.ModelChoiceField(
        label="Additive or preservative",
        queryset=Additive.objects.all(),
        required=False,
        empty_label="Any additive or preservative",
    )
    processing_method = forms.ModelChoiceField(
        label="Processing method",
        queryset=ProcessingMethod.objects.all(),
        required=False,
        empty_label="Any processing method",
    )
    visit_label = forms.CharField(
        label="Visit label",
        max_length=40,
        required=False,
        help_text="Whole label, ignoring case. Omit identifying information.",
    )
    unit = forms.ModelChoiceField(
        label="Quantity unit",
        queryset=QuantityUnit.objects.order_by("code"),
        required=False,
        empty_label="Any quantity unit",
    )
    storage_unit = storage_unit_filter()
    node = RackOrShelfFilter()
    box = CodeChoiceField(Box, "box", label="Box code")
    checked_out = forms.ChoiceField(label="Checked out", choices=YES_NO, required=False)
    placed = forms.ChoiceField(label="In storage", choices=YES_NO, required=False)
    lineage = forms.ChoiceField(
        label="Lineage",
        choices=[
            ("", "Any lineage"),
            ("primary", "Primary specimens"),
            ("derived", "Aliquots and derivatives"),
            ("aliquot", "Aliquots"),
            ("derivative", "Derivatives"),
        ],
        required=False,
    )
    # Specimens with a custody event of this kind that occurred on these local dates (the
    # specimen flow indicator's drill-down, specimens.indicators). Its History lists each one.
    event = forms.ChoiceField(
        label="Custody event", choices=[("", "Any event"), *EVENT_KINDS], required=False
    )
    event_from = RegisterDateField("Event from")
    event_to = RegisterDateField("Event to")
    event_until = RegisterUntilField("Events up to", "Events")
    # Exact, as the top-bar lookup compares (it opens this list when several specimens match).
    identifier = IdentifierValueField(
        label="Other identifier",
        required=False,
        help_text="The whole value of a current identifier, exactly as printed.",
    )

    INLINE = ("status", "type", "held")
    VISIT_FILTERS = ("visit_study", "visit", "visit_link")
    MORE = (
        "container",
        "participant",
        "participant_link",
        "collection",
        "collection_method",
        "additive",
        "processing_method",
        "visit_label",
        "unit",
        "storage_unit",
        "node",
        "box",
        "identifier",
        "checked_out",
        "placed",
        "lineage",
        "event",
        "event_from",
        "event_to",
    )
    HIDDEN = ("event_until",)  # carried by a Repository indicators link; its chip removes it

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget = forms.TextInput(attrs={"placeholder": "Part of an ID or code"})
        self.definitions = list(SpecimenField.objects.order_by("code"))
        self.field_definitions = {}
        for definition in self.definitions:
            for name, control in _field_filters(definition):
                self.fields[name] = control
                self.field_definitions[name] = definition
        more = list(self.MORE)
        if "study-visits" in lookups.LOOKUPS:
            self.fields["visit_study"] = forms.ModelChoiceField(
                label="Visits in study",
                required=False,
                empty_label="Any study",
                queryset=lookups.model("distribution.Study").objects.only("code"),
            )
            self.fields["visit"] = forms.ModelChoiceField(
                label="Study visit",
                required=False,
                empty_label="Any study visit",
                queryset=lookups.study_visits(),
                widget=lookups.RemoteSelect("study-visits"),
            )
            self.fields["visit_link"] = forms.ChoiceField(
                label="Visit link",
                choices=[
                    ("", "Any"),
                    ("linked", "Has study visit"),
                    ("none", "No study visit"),
                    ("label_only", "Visit label only"),
                    ("blank", "No visit information"),
                ],
                required=False,
            )
            index = more.index("visit_label")
            more[index:index] = self.VISIT_FILTERS
        self.more = (*more, *self.field_definitions)

    def clean(self):
        cleaned = super().clean()
        if hasattr(self.data, "getlist"):
            for key in (
                "participant",
                "participant_link",
                "collection_method",
                "additive",
                "processing_method",
                "visit_label",
                *self.VISIT_FILTERS,
                *self.field_definitions,
            ):
                if key in self.fields and len(self.data.getlist(key)) > 1:
                    self.add_error(key, "Choose a single value.")
        if cleaned.get("participant") and cleaned.get("participant_link") == "none":
            self.add_error("participant_link", "Choose a participant code or No participant.")
        study, visit = cleaned.get("visit_study"), cleaned.get("visit")
        link = cleaned.get("visit_link")
        if (study or visit) and link in ("none", "label_only", "blank"):
            label = dict(self.fields["visit_link"].choices)[link]
            self.add_error("visit_link", f"Clear Visits in study and Study visit for {label}.")
        if link == "blank" and cleaned.get("visit_label"):
            self.add_error("visit_link", "Clear Visit label for No visit information.")
        if study and visit and visit.study_id != study.pk:
            self.add_error("visit", "Choose a visit from the selected study or clear Study visit.")
        if "visit" not in self.fields and any(key in self.data for key in self.VISIT_FILTERS):
            self.add_error(None, "Study visits are unavailable. Clear the filters and try again.")
        if any(key.startswith("field_") and key not in self.fields for key in self.data):
            self.add_error(
                None, "An unknown specimen field filter was supplied. Apply the filters again."
            )
        for definition in self.definitions:
            if definition.field_type == "number":
                lower = cleaned.get(f"field_min_{definition.code}")
                upper_key = f"field_max_{definition.code}"
                upper = cleaned.get(upper_key)
                if lower is not None and upper is not None and upper < lower:
                    self.add_error(
                        upper_key, "Enter an upper limit at least as large as the lower limit."
                    )
        validate_date_range(self, "event_from", "event_to")
        return cleaned

    def filters(self):
        """The cleaned filters for specimens.queries.specimen_queryset."""
        data = self.cleaned_data
        return {
            name: data[name]
            for name in ("q", *self.INLINE, *self.more, *self.HIDDEN)
            if data.get(name) not in (None, "")
        }

    def parameters(self, sort):
        # Rebind codes, IDs and exact numeric/date inputs as entered. Omit paging and layout.
        return {**{key: self.data[key] for key in self.filters()}, "sort": sort}


class SavedSpecimenFilter(SpecimenFilter):
    """Saved searches must not silently drop a filter or follow a retired choice."""

    def __init__(self, *args, references=None, **kwargs):
        self.expected_references = references
        super().__init__(*args, **kwargs)

    def references(self):
        # These filters take codes, which can be reassigned. An unused specimen field
        # can also change unit or type while an old search still refers to it.
        refs = {}
        for key, value in self.filters().items():
            if definition := self.field_definitions.get(key):
                refs[key] = [str(definition.pk), definition.field_type, definition.unit]
            elif isinstance(self.fields[key], CodeChoiceField):
                refs[key] = str(value.pk)
        return refs

    def clean(self):
        data = super().clean()
        if (
            set(self.data) - self.fields.keys()
            or data.get("sort", "").removeprefix("-") not in SPECIMEN_SORTS
        ):
            self.add_error(None, "A filter or sort is unavailable. Apply the filters again.")
        for key, value in list(data.items()):
            if getattr(value, "is_active", True) is False:
                self.add_error(key, "This entry is retired. Choose another or clear the filter.")
        for key, definition in self.field_definitions.items():
            value = data.get(key)
            if value not in (None, "") and (
                not definition.is_active or value in definition.retired_options
            ):
                self.add_error(key, "This field or choice is retired. Change or clear the filter.")
        if self.expected_references is not None and self.references() != self.expected_references:
            self.add_error(
                None, "A code, field or unit changed. Review the filters and apply them again."
            )
        return data


class SavedSearchForm(forms.Form):
    references = forms.JSONField(required=False, widget=forms.HiddenInput)
    name = forms.CharField(label="Search name", max_length=100, help_text=NO_IDENTIFYING_TEXT)
    shared = forms.BooleanField(
        label="Share with all staff",
        required=False,
        help_text="Staff will see the name and filter values, including any participant codes.",
    )

    def __init__(self, *args, search, current, **kwargs):
        super().__init__(*args, **kwargs)
        if current.is_valid():
            self.initial["references"] = current.references()
        if search:
            self.initial.update(name=search.name, shared=search.shared)
            if current.is_valid() or "replace" in self.data:
                self.fields["replace"] = forms.BooleanField(
                    label="Replace the saved filters and sort with the current ones", required=False
                )
            self.fields["expected_revision"] = forms.IntegerField(
                widget=forms.HiddenInput, initial=search.revision
            )


class RemoveSearchForm(forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)


class DisposalFilter(ListFilter):
    category = forms.ModelChoiceField(
        label="Reason category",
        queryset=DisposalCategory.objects.all(),
        empty_label="Any category",
        required=False,
    )
    state = forms.ChoiceField(
        label="State",
        choices=[("", "Any state"), *((s, DISPOSAL_STATE_LABELS[s]) for s in DISPOSAL_STATES)],
        required=False,
    )
    mine = forms.BooleanField(label="Requested by me", required=False)

    def __init__(self, *args, approver=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["q"].widget = forms.TextInput(attrs={"placeholder": "Specimen ID"})
        if approver:
            self.fields["awaiting_me"] = forms.BooleanField(
                label="Awaiting my approval", required=False
            )

    def clean(self):
        # An unchecked personal filter allows every requester. Omit it from the applied chips.
        return {name: value for name, value in super().clean().items() if value is not False}

    def filters(self):
        data = self.cleaned_data
        filters = {}
        if data.get("category"):
            filters["category"] = str(data["category"].pk)
        for name in ("q", "state", "mine", "awaiting_me"):
            if data.get(name):
                filters[name] = data[name]
        return filters


DISPOSAL_COLUMNS = {"recorded_at": "recorded_at", "specimen": "specimen__accession"}


def disposal_selection(actor, params):
    """Bind the register and download to the same actor, filters and total ordering."""
    grid = GridRequest.parse(params, DISPOSAL_COLUMNS, "-recorded_at")
    form = DisposalFilter(params, approver=can_approve_disposal(actor))
    if set(params) - (form.fields.keys() | {"page"}) or any(
        hasattr(params, "getlist") and len(params.getlist(key)) > 1 for key in params
    ):
        form.add_error(None, "This filter is unavailable. Clear the filters and try again.")
    if params.get("sort", grid.sort) != grid.sort:
        form.add_error(None, "Choose Request or Specimen to sort.")
    rows = (
        disposal_queryset({**form.filters(), "actor": actor})
        if form.is_valid()
        else DisposalRequest.objects.none()
    )
    return grid, form, grid.ordered(rows, DISPOSAL_COLUMNS)


IMPORT_COLUMNS = {"recorded_at": "recorded_at", "filename": "filename", "rows": "row_count"}


def import_selection(params):
    """One selection for the register and CSV, without loading the uploaded specimen rows."""
    grid = GridRequest.parse(params, IMPORT_COLUMNS, "-recorded_at")
    form = ListFilter(params)
    form.fields["q"].widget.attrs["placeholder"] = "File name"
    if set(params) - (form.fields.keys() | {"page"}):
        form.add_error(None, "This filter is unavailable. Clear the filters and try again.")
    if params.get("sort", grid.sort) != grid.sort:
        form.add_error(None, "Choose Import, Rows or Validated to sort.")
    rows = (
        ImportBatch.objects.select_related("actor", "commit")
        .only(
            "filename",
            "row_count",
            "recorded_at",
            "expires_at",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "commit__id",
        )
        .annotate(
            error_total=Coalesce(
                "error_count",
                Func("errors", function="jsonb_array_length"),
                output_field=IntegerField(),
            )
        )
    )
    if not form.is_valid():
        rows = rows.none()
    elif grid.query:
        rows = rows.filter(filename__icontains=grid.query)
    return grid, form, grid.ordered(rows, IMPORT_COLUMNS)


class RetentionReviewForm(GroupedForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reviewed_on = forms.DateField(
        label="Review date", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    outcome = forms.ChoiceField(
        label="Outcome", choices=[("", "Choose an outcome"), *RetentionReview.Outcome.choices]
    )
    next_review_on = forms.DateField(
        label="Next review date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Optional. Leave blank if the collection has no next review date.",
    )
    note = reason_field("Note", "Record the decision for this collection.")
    reason = reason_field("Reason for the correction")
    groups = (
        ("Review", ("reviewed_on", "outcome", "note", "next_review_on")),
        ("Correction", ("reason",)),
    )

    def __init__(self, *args, collection, review=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["expected_revision"] = collection.revision
        if review:
            for name in ("reviewed_on", "outcome", "note", "next_review_on"):
                self.initial[name] = getattr(review, name)
        else:
            self.fields.pop("reason")
            self.initial["reviewed_on"] = timezone.localdate()


class CatalogueFilter(ListFilter):
    active = forms.ChoiceField(
        label="Status",
        choices=[("", "Active and inactive"), ("true", "Active"), ("false", "Inactive")],
        required=False,
    )

    def __init__(self, *args, kind="participant", **kwargs):
        super().__init__(*args, **kwargs)
        if kind == "collection":
            self.fields["review_due"] = forms.BooleanField(
                label=f"Review due within {REVIEW_HORIZON_DAYS} days",
                required=False,
                help_text="Includes past dates.",
            )
        self.fields["q"].widget = forms.TextInput(
            attrs={"placeholder": "Code" if kind == "participant" else "Code or name"}
        )

    def filters(self):
        return {
            k: v for k, v in self.cleaned_data.items() if k in ("q", "active", "review_due") and v
        }


# --- catalogue edit form --------------------------------------------------------------------

PARTICIPANT_HELP = (
    "A coded identifier such as P-000123. Never a name, record number, birth date or any other "
    "identifying information."
)
CODE_HELP = "Up to 40 letters, digits, '.', '_' or '-'. Stored in capitals."
UNIT_CODE_HELP = "Up to 16 characters, starting with a letter. Unit codes keep their case (mL, uL)."


class OptionsField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(required=False, widget=forms.Textarea(attrs={"rows": 3}), **kwargs)

    def prepare_value(self, value):
        if isinstance(value, dict):
            return "\n".join(f"{key} {label}" for key, label in value.items())
        return value

    def clean(self, value):
        options = {}
        for line in super().clean(value).splitlines():
            if not line.strip():
                continue
            parts = line.split(maxsplit=1)
            if len(parts) != 2 or parts[0] in options:
                raise ValidationError("Use one distinct code and name per line, such as LOW Low.")
            options[parts[0]] = parts[1]
        return options


class CatalogueForm(GroupedForm, forms.Form):
    """Create or edit one specimen catalogue entry. Fields follow services.CATALOGUE_FIELDS."""

    def __init__(self, *args, kind, instance=None, in_use=False, **kwargs):
        self.kind, self.instance, self.in_use = kind, instance, in_use
        if instance is not None and "initial" not in kwargs:
            kwargs["initial"] = self.initial_for(kind, instance)
        super().__init__(*args, **kwargs)
        fields = {}
        if kind == "unit":
            fields["code"] = forms.CharField(label="Code", max_length=16, help_text=UNIT_CODE_HELP)
        else:
            fields["code"] = forms.CharField(
                label="Code",
                max_length=40,
                help_text=PARTICIPANT_HELP if kind == "participant" else CODE_HELP,
            )
            fields["code"].widget.attrs["autocapitalize"] = "characters"
        fields["code"].widget.attrs["spellcheck"] = "false"
        if kind != "participant":
            fields["name"] = forms.CharField(label="Name", max_length=80 if kind == "unit" else 160)
        if kind == "container_type":
            fields["nominal_capacity"] = forms.CharField(
                label="Nominal capacity",
                max_length=40,
                required=False,
                help_text="The vessel's stated capacity, as an exact decimal. Leave blank if none.",
            )
            fields["nominal_capacity"].widget.attrs["inputmode"] = "decimal"
            fields["capacity_unit"] = forms.ModelChoiceField(
                label="Capacity unit",
                queryset=QuantityUnit.objects.filter(is_active=True).order_by("code"),
                required=False,
                empty_label="No capacity",
            )
        if kind == "unit":
            fields["dimension"] = forms.ChoiceField(
                label="Dimension", choices=[("", "Choose"), *QuantityUnit.Dimension.choices]
            )
            fields["fractional"] = forms.BooleanField(
                label="Fractional amounts allowed",
                required=False,
                initial=True,
                help_text="Clear for whole-number units such as count.",
            )
        if kind == "specimen_field":
            fields.update(
                help_text=forms.CharField(
                    label="Help text",
                    max_length=500,
                    required=False,
                    help_text="Describe the specimen or its handling only. No clinical details. "
                    + NO_IDENTIFYING_TEXT,
                ),
                field_type=forms.ChoiceField(
                    label="Type", choices=[("", "Choose"), *SpecimenField.Kind.choices]
                ),
                specimen_types=forms.ModelMultipleChoiceField(
                    queryset=SpecimenType.objects.all(),
                    widget=forms.CheckboxSelectMultiple,
                    required=False,
                    help_text="Leave all unchecked to apply to every specimen type.",
                ),
                inherit=forms.BooleanField(
                    label="Pass the value to aliquots",
                    required=False,
                    help_text="Only active values carry over. Derivatives start without values.",
                ),
                unit=forms.CharField(
                    max_length=40,
                    required=False,
                    help_text="Required for numbers only, for example min.",
                ),
                decimal_places=forms.TypedChoiceField(
                    choices=[("", "Choose"), *((str(n), n) for n in range(7))],
                    coerce=int,
                    empty_value=None,
                    required=False,
                    help_text="Required for numbers only. Choose 0 for whole numbers.",
                ),
                options=OptionsField(
                    label="Options",
                    help_text="One code and name per line, for example LOW Low.",
                ),
                retired_options=OptionsField(
                    label="Retired options",
                    help_text="Move an option here with its code and name to stop offering it.",
                ),
            )
        if kind == "identifier_kind":
            fields["unique_values"] = forms.BooleanField(
                label="Unique values",
                required=False,
                initial=True,
                help_text="Two specimens cannot carry the same current value of this kind, for "
                "example a container barcode. Clear it when values may repeat, for example a "
                "sender's identifier shared by tubes from one sample.",
            )
        if instance is not None:
            fields["is_active"] = forms.BooleanField(
                label="Active",
                required=False,
                help_text="An inactive entry stays on existing specimens but is not offered for "
                "new ones.",
            )
        fields["reason"] = forms.CharField(
            label="Reason for the change" if instance else "Reason",
            max_length=2000,
            required=instance is not None,
            widget=forms.Textarea(attrs={"rows": 3}),
            help_text="Kept in the history with the change. " + NO_IDENTIFYING_TEXT
            if instance
            else "Optional. Kept in the history; blank reads “Initial definition”.",
        )
        fields["expected_revision"] = forms.IntegerField(widget=forms.HiddenInput, required=False)
        self.fields.update(fields)
        if in_use:
            for name in self.frozen_fields():
                # A field may have acquired its first value while this editor was open.
                # Pass submitted settings through to the locked in-use check in that case.
                if kind != "specimen_field" or name not in self.data:
                    self.fields[name].disabled = True

    def frozen_fields(self):
        return ["code", *CATALOGUE_FROZEN.get(self.kind, ())]

    @staticmethod
    def initial_for(kind, obj):
        data = {"code": obj.code, "is_active": obj.is_active, "expected_revision": obj.revision}
        for name in ("name", "dimension", "fractional", "unique_values"):
            if hasattr(obj, name):
                data[name] = getattr(obj, name)
        if kind == "specimen_field":
            for name in (
                "help_text",
                "field_type",
                "inherit",
                "unit",
                "decimal_places",
                "options",
                "retired_options",
            ):
                data[name] = getattr(obj, name)
            data["specimen_types"] = list(obj.specimen_types.all())
        if kind == "container_type":
            if obj.nominal_capacity is not None:
                data["nominal_capacity"] = format(obj.nominal_capacity.normalize(), "f")
            data["capacity_unit"] = obj.capacity_unit_id
        return data

    @property
    def groups(self):
        details = (
            "code",
            "name",
            "nominal_capacity",
            "capacity_unit",
            "dimension",
            "fractional",
            "unique_values",
        )
        if self.kind == "specimen_field":
            return (
                (
                    "Details",
                    (
                        "code",
                        "name",
                        "help_text",
                        "field_type",
                        "specimen_types",
                        "inherit",
                        "is_active",
                    ),
                ),
                ("Numbers", ("unit", "decimal_places")),
                ("Choices", ("options", "retired_options")),
                ("Reason", ("reason",)),
            )
        return (("Details", (*details, "is_active")), ("Reason", ("reason",)))

    def values(self):
        """The values for services.save_specimen_catalogue (frozen fields left out)."""
        data = self.cleaned_data
        skip = {k for k, control in self.fields.items() if control.disabled}
        if self.kind == "specimen_field":
            values = {
                k: v for k, v in data.items() if k not in skip | {"reason", "expected_revision"}
            }
            values["specimen_types"] = [t.pk for t in data["specimen_types"]]
            return values
        values = {}
        for name in ("code", "name", "nominal_capacity", "capacity_unit", "dimension"):
            if name in self.fields and name not in skip:
                value = data.get(name)
                if name == "capacity_unit":
                    value = value.pk if value else None
                elif name == "nominal_capacity":
                    value = (value or "").strip() or None
                values[name] = value
        for name in ("fractional", "unique_values"):
            if name in self.fields and name not in skip:
                values[name] = bool(data.get(name))
        if "is_active" in self.fields:
            values["is_active"] = bool(data.get("is_active"))
        return values


# --- imports --------------------------------------------------------------------------------


class ImportUploadForm(GroupedForm, forms.Form):
    groups = (("File", ("file",)),)

    file = forms.FileField(
        label="CSV file",
        help_text=(
            "UTF-8 CSV with all standard headers. Identifier and specimen field columns "
            "are optional. Up to 2 MiB and 1,000 rows."
        ),
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > MAX_BYTES:
            raise ValidationError("The file is larger than 2 MiB. Split it into smaller files.")
        if not upload.name.lower().endswith(".csv"):
            raise ValidationError("Upload a .csv file.")
        return upload


class ImportCommitForm(forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Kept in each specimen's history, for example the shipment or batch. "
        + NO_IDENTIFYING_TEXT,
    )
    expected_sha256 = forms.CharField(widget=forms.HiddenInput, max_length=64)

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        arrivals.add_field(self, actor)


# --- labels ---------------------------------------------------------------------------------


def label_ids(values, *, noun="specimen"):
    """Validated ids from repeated `id` parameters, in order (repeats are reprints)."""
    if not values:
        raise ValidationError(f"Choose at least one {noun} to print a label for.")
    if len(values) > MAX_LABELS:
        raise ValidationError(f"Print at most {MAX_LABELS} labels at a time.")
    ids = []
    for value in values:
        try:
            ids.append(uuid.UUID(str(value)))
        except ValueError:
            raise ValidationError(f"A label request names a {noun} that does not exist.") from None
    return ids
