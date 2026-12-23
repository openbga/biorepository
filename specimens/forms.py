"""Specimen action forms and the derivation entry grid. Transport and input shape only.

specimens.services repeats every rule under lock; these forms only collect values, resolve a
box and position label to a Position, and show service errors under the field they concern.
"""

import json
from collections import Counter
from copy import deepcopy
from uuid import UUID

from django import forms
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES, has_role
from core.form_fields import RepositoryDateTimeField, prepare_correction_times
from core.lookups import RemoteSelect
from storage.models import Box, MoveEvent, Position
from storage.queries import free_positions

from . import arrivals, visits
from .models import (
    IDENTIFIER_MAX_LENGTH,
    NO_IDENTIFYING_TEXT,
    Additive,
    Collection,
    CollectionMethod,
    CustodyEvent,
    Derivation,
    DisposalCategory,
    Hold,
    IdentifierKind,
    Participant,
    ProcessingMethod,
    QuantityUnit,
    SpecimenContainerType,
    SpecimenType,
)
from .queries import movement_label, movement_reference, specimen_fields
from .services import (
    MAX_BASELINE_THAWS,
    MAX_BATCH,
    MAX_CHILDREN,
    TEXT_LIMIT,
    FieldInput,
    IdentifierInput,
)

SUGGESTIONS = 12

# Service error keys that differ from the form field showing them.
FIELD_ALIASES = {
    "position_id": "position_label",
    "recipient_id": "recipient",
    "from_custodian_id": "from_custodian",
    "to_custodian_id": "to_custodian",
}


def apply_errors(form, error):
    """Show a service ValidationError on the form, under the field it names where it can."""
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            target = FIELD_ALIASES.get(name, name)
            for item in errors:
                form.add_error(target if target in form.fields else None, item)
    else:
        for item in error.error_list:
            form.add_error(None, item)


def reason_field(label="Reason", help_text="Kept in the history with the change.", initial=None):
    return forms.CharField(
        label=label,
        max_length=TEXT_LIMIT,
        initial=initial,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"{help_text} {NO_IDENTIFYING_TEXT}",
    )


def amount_field(label, help_text=""):
    # Text, not a float field: the service parses it as an exact decimal and keeps the text.
    return forms.CharField(
        label=label,
        max_length=40,
        help_text=help_text,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"}),
    )


def staff_queryset(*keep):
    """Active users in any role group, plus any already-recorded people being corrected."""
    query = Q(is_active=True, groups__name__in=ROLES)
    keep = [pk for pk in keep if pk]
    if keep:
        query |= Q(pk__in=keep)
    return User.objects.filter(query).distinct().order_by("first_name", "last_name", "username")


class StaffChoiceField(forms.ModelChoiceField):
    def __init__(self, **kwargs):
        kwargs.setdefault("queryset", staff_queryset())
        super().__init__(**kwargs)

    def label_from_instance(self, user):
        return user.get_full_name() or user.get_username()


def catalogue(model, current=None):
    """Active catalogue entries; an inactive current value stays selectable for corrections."""
    query = Q(is_active=True)
    if current:
        query |= Q(pk=current)
    return model.objects.filter(query).order_by("code")


def box_choices():
    """(pk, "BOX-001 · VP-01 / T-01 / T-01-S1 (5 free)") for every active box, in path order."""
    boxes = (
        Box.objects.filter(is_active=True, node__is_active=True, node__unit__is_active=True)
        .select_related("node__unit")
        .annotate(
            free=Count(
                "positions",
                filter=Q(positions__blocked=False, positions__occupancy__isnull=True),
            )
        )
        .order_by("node__unit__code", "node__path", "code")
    )
    return [
        (
            str(box.pk),
            f"{box.code} · {box.node.unit.code} / {box.node.path.replace('/', ' / ')} "
            f"({box.free} free)",
        )
        for box in boxes
    ]


def suggestion_text(actor, box_id=None):
    """Up to 12 free positions, grouped by box, as help text. Nothing is reserved."""
    try:
        positions = free_positions(actor=actor, box_id=box_id or None, limit=SUGGESTIONS)
    except Exception:  # an unknown box id from a bad request: no suggestions
        positions = ()
    if not positions:
        return "No free positions" + (" in this box." if box_id else ".")
    grouped = {}
    for position in positions:
        grouped.setdefault(position.box.code, []).append(position.label)
    listing = "; ".join(f"{code} {', '.join(labels)}" for code, labels in grouped.items())
    return f"Free now: {listing}. The position is checked again when you save."


def resolve_position(form, data):
    """Turn the chosen box and typed label into data["position"] (None when both are blank)."""
    box_id = data.get("box")
    label = (data.get("position_label") or "").strip()
    data["position"] = None
    if not box_id and not label:
        return
    if not box_id:
        form.add_error("box", "Choose the box for this position.")
        return
    if not label:
        form.add_error("position_label", "Enter the position label, for example A1.")
        return
    box = Box.objects.filter(pk=box_id).first()
    if box is None:
        form.add_error("box", "Choose an existing box.")
        return
    position = Position.objects.filter(box=box, label__iexact=label).first()
    if position is None:
        positions = Position.objects.filter(box=box).order_by("ordinal")
        first, last = positions.first(), positions.last()
        span = f" Its labels run from {first.label} to {last.label}." if first else ""
        form.add_error("position_label", f"{box.code} has no position {label}.{span}")
        return
    data["position"] = position


def add_position_fields(form, *, actor, choices, required, help_text=True):
    form.fields["box"] = forms.ChoiceField(
        label="Box",
        choices=[("", "Choose a box…"), *choices],
        required=required,
        help_text="Active boxes with their storage unit, rack and free positions.",
    )
    form.fields["box"].col = "col-md-7"
    box_id = form.data.get(form.add_prefix("box")) if form.is_bound else None
    form.fields["position_label"] = forms.CharField(
        label="Position",
        max_length=20,
        required=required,
        help_text=suggestion_text(actor, box_id) if help_text else "For example A1.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    form.fields["position_label"].col = "col-md-5"


# --- base -----------------------------------------------------------------------------------


class ActionForm(forms.Form):
    """Hidden revisions captured when the form opened, event time defaulting to now, groups.

    `groups` is ((legend, [name | (name, name)]), ...); a tuple is one row of short fields.
    """

    groups = ()
    has_times = False
    with_position = None  # None, "optional" or "required"

    def __init__(self, *args, actor, specimen=None, occupancy=None, choices=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.specimen = specimen
        if self.with_position:
            add_position_fields(
                self,
                actor=actor,
                choices=box_choices() if choices is None else choices,
                required=self.with_position == "required",
            )
        if specimen is not None:
            self.fields["expected_revision"] = forms.IntegerField(widget=forms.HiddenInput)
            self.initial.setdefault("expected_revision", specimen.revision)
        if occupancy is not None:
            self.fields["expected_occupancy_revision"] = forms.IntegerField(
                widget=forms.HiddenInput
            )
            self.initial.setdefault("expected_occupancy_revision", occupancy.revision)
        if field := self.fields.get("occurred_at"):
            self.initial.setdefault("occurred_at", timezone.now())
            if not field.help_text:
                field.help_text = (
                    f"Use {timezone.get_default_timezone_name()} time or include a UTC offset. "
                    "A repeated hour needs its offset, for example "
                    "2026-11-01T01:30:00.123456-04:00. "
                    "Use a time at or after the latest event and no later than now."
                )

    def grouped(self):
        sections = []
        for legend, names in self.groups:
            rows = []
            for item in names:
                names_in_row = item if isinstance(item, tuple) else (item,)
                row = [self[n] for n in names_in_row if n in self.fields]
                row = [bound for bound in row if not bound.is_hidden]
                if row:
                    rows.append(row)
            if rows:
                sections.append((legend, rows))
        return sections

    def clean(self):
        data = super().clean()
        if self.with_position:
            resolve_position(self, data)
        return data

    def disable(self):
        for field in self.fields.values():
            field.disabled = True


POSITION_ROW = ("box", "position_label")


# --- registration ---------------------------------------------------------------------------


INTAKE_FORM_VERSION = 5


class IntakeForm(ActionForm):
    """A form opened while versions overlap must not silently lose newer fields."""

    version_error = (
        "The form version changed. Nothing was saved. Close this page, reopen the form "
        "and check every value against the source."
    )
    intake_version = forms.CharField(
        widget=forms.HiddenInput, required=False, initial=str(INTAKE_FORM_VERSION)
    )

    def detail_selection_changed(self, post):
        """Never redraw a previous selection as blank, including after adding a split row."""
        for name, field in self.fields.items():
            if (isinstance(field, DetailChoiceField) or name == "visit_id") and (
                selected := post.get(name)
            ):
                # Render the very same choices we checked, even if the catalogue changes
                # between this check and Django rendering the select.
                choices = list(field.choices)
                if not any(str(value) == selected for value, _ in choices):
                    return True
                field.choices = choices
        return False

    @staticmethod
    def compatible(data):
        # Versions before the first marker only send the original fields.
        return data.get("intake_version") in (None, str(INTAKE_FORM_VERSION))

    def clean(self):
        data = super().clean()
        if not self.compatible(self.data):
            self.add_error(None, self.version_error)
        return data


DETAIL_GROUP = (
    "Collection and processing",
    [
        ("collection_method", "additive"),
        ("processing_method", "procedure_reference"),
        "visit_id",
        "visit_label",
    ],
)


class DetailChoiceField(forms.ModelChoiceField):
    """Keep the catalogue revision the operator saw, including on validation errors."""

    def prepare_value(self, value):
        if isinstance(value, self.queryset.model):
            return f"{value.pk}:{value.revision}"
        return super().prepare_value(value)

    def to_python(self, value):
        if value in self.empty_values:
            return None
        key, _, revision = str(value).partition(":")
        entry = super().to_python(key)
        if entry is None or revision != str(entry.revision):
            raise forms.ValidationError(
                "This catalogue entry changed. Check the list and choose again."
            )
        return entry


def _descriptor_control(definition, entry, *, registering):
    label = f"{definition.name} ({definition.code})"
    help_text = [definition.help_text]
    if definition.field_type in ("boolean", "choice"):
        choices = {"yes": "Yes", "no": "No"}
        if definition.field_type == "choice":
            choices = {k: f"{v} ({k})" for k, v in definition.options.items()}
            if entry:
                retired = " — retired" if entry.value not in choices else ""
                choices[entry.value] = entry.display + retired
        control = forms.ChoiceField(choices=[("", "Choose"), *choices.items()])
    else:
        control = forms.CharField(max_length=200)
        if definition.field_type == "number":
            control.widget.attrs["inputmode"] = "decimal"
            control.suffix = definition.unit
            help_text.append(f"Maximum decimal places: {definition.decimal_places}.")
        else:
            help_text.append("No clinical details. " + NO_IDENTIFYING_TEXT)
    if registering:
        control.widget.attrs["data-specimen-types"] = " ".join(
            str(t.pk) for t in definition.specimen_types.all()
        )
        if definition.type_codes:
            help_text.append(f"Applies to {definition.type_codes}.")
    control.label = label
    control.required = False
    control.help_text = " ".join(filter(None, help_text))
    return control


class SpecimenFieldsForm(IntakeForm):
    """Register new values, fill gaps on a record, or correct recorded values."""

    correcting = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.descriptors = {}
        for definition, entry, active in specimen_fields(actor=self.actor, specimen=self.specimen):
            if not active or bool(entry) != self.correcting:
                continue
            item = FieldInput(
                definition.pk,
                definition.revision,
                entry.value if entry else "",
                entry.pk if entry else None,
            )
            self.descriptors[item.field] = item
            self.fields[item.field] = _descriptor_control(
                definition, entry, registering=self.specimen is None
            )
            self.initial[item.field] = item.value
        names = list(self.descriptors)
        for name in self.data:
            if (
                name.startswith("descriptor_")
                and name not in self.descriptors
                and self.data.get(name)
            ):
                self.fields[name] = forms.CharField(label="Previous entry", required=False)
                names.append(name)
        self.groups = (*self.groups[:-1], ("Specimen fields", names), *self.groups[-1:])

    def clean(self):
        data = super().clean()
        values = []
        for key in self.data:
            if not key.startswith("descriptor_") or key not in data:
                continue
            item = self.descriptors.get(key)
            value = data[key]
            if not item:
                self.add_error(
                    key, "This field or its value changed. Reopen the form and check the record."
                )
            elif value != item.value:
                if not value:
                    self.add_error(key, "Enter a replacement value.")
                else:
                    values.append(
                        FieldInput(item.definition_id, item.revision, value, item.previous_id)
                    )
        data["field_values"] = tuple(values)
        return data


class SpecimenDetailsForm(SpecimenFieldsForm):
    collection_method = DetailChoiceField(
        label="Collection method", queryset=CollectionMethod.objects, required=False
    )
    additive = DetailChoiceField(
        label="Additive or preservative", queryset=Additive.objects, required=False
    )
    processing_method = DetailChoiceField(
        label="Processing method", queryset=ProcessingMethod.objects, required=False
    )
    procedure_reference = forms.CharField(
        label="Procedure reference",
        max_length=160,
        required=False,
        help_text=f"Procedure number and version. {NO_IDENTIFYING_TEXT}",
    )
    visit_label = forms.CharField(
        label="Visit label",
        max_length=40,
        required=False,
        help_text=f"For example, Baseline or Month 6. {NO_IDENTIFYING_TEXT}",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, model in (
            ("collection_method", CollectionMethod),
            ("additive", Additive),
            ("processing_method", ProcessingMethod),
        ):
            current = getattr(self.specimen, f"{name}_id", None)
            self.fields[name].queryset = catalogue(model, current)
            self.initial.setdefault(name, getattr(self.specimen, name, None))
        if self.specimen:
            self.initial.setdefault("procedure_reference", self.specimen.procedure_reference)
            if not self.specimen.visit_id:
                self.initial.setdefault("visit_label", self.specimen.visit_label)

        plans = visits.choices(self.actor)
        current = getattr(self.specimen, "visit_id", None)
        if plans or current or self.data.get("visit_id"):
            options = {"": "No study visit"}
            for entries in plans.values():
                for visit in entries:
                    options[visit.token] = f"{visit.name} ({visit.code}) · {visit.study}"
            if current:
                options["keep"] = f"Keep recorded visit · {self.specimen.visit_label}"
                self.initial["visit_id"] = "keep"
            self.fields["visit_id"] = forms.ChoiceField(
                label="Study visit",
                choices=options.items(),
                required=False,
                help_text="Optional. The visit name fills the visit label.",
                error_messages={
                    "invalid_choice": "The visit changed. Reopen the form to choose again."
                },
                widget=forms.Select(
                    attrs={
                        "data-study-visits": json.dumps(
                            {str(key): [v.token for v in entries] for key, entries in plans.items()}
                        )
                    }
                ),
            )
            self.fields[
                "visit_label"
            ].help_text = f"Only for collections without planned visits. {NO_IDENTIFYING_TEXT}"

    def clean_visit_id(self):
        token = self.cleaned_data["visit_id"]
        if token == "keep":
            return self.specimen.visit_id
        if token:
            key, revision = token.split(":")
            self.cleaned_data["visit_revision"] = int(revision)
            return UUID(key)
        return None


class RegisterForm(SpecimenDetailsForm):
    with_position = "optional"
    specimen_type = forms.ModelChoiceField(label="Specimen type", queryset=SpecimenType.objects)
    container_type = forms.ModelChoiceField(
        label="Specimen container", queryset=SpecimenContainerType.objects
    )
    quantity = amount_field("Amount", "Exact amount as measured, for example 1.5.")
    unit = forms.ModelChoiceField(label="Unit", queryset=QuantityUnit.objects)
    participant = forms.ModelChoiceField(
        label="Participant",
        queryset=Participant.objects,
        required=False,
        help_text=f"Coded participant identifier only. {NO_IDENTIFYING_TEXT}",
        widget=RemoteSelect("active-participants"),
    )
    collection = forms.ModelChoiceField(
        label="Collection",
        queryset=Collection.objects,
        required=False,
        help_text="Optional grouping of specimens.",
    )
    collected_at = RepositoryDateTimeField(label="Collected")
    processing_started_at = RepositoryDateTimeField(
        label="Processing started", help_text="Optional. At or after collection.", required=False
    )
    processing_completed_at = RepositoryDateTimeField(
        label="Processing completed", help_text="Optional. Requires a start time.", required=False
    )
    occurred_at = RepositoryDateTimeField(
        label="Registered", help_text="At or after collection and any completed processing."
    )
    baseline_thaws = forms.IntegerField(
        label="Prior thaws",
        min_value=0,
        max_value=MAX_BASELINE_THAWS,
        required=False,
        help_text="Thaws before registration, as stated by the sender.",
    )
    baseline_unknown = forms.BooleanField(
        label="Unknown",
        required=False,
        initial=True,
        help_text="Tick when the thaw history before registration is not known.",
    )
    custodian = StaffChoiceField(label="Custodian", help_text="Who has the specimen now.")
    reason = reason_field(initial="Received for storage")
    groups = (
        ("Specimen", ["specimen_type", "container_type", ("quantity", "unit")]),
        ("Origin", ["participant", "collection", arrivals.FIELD]),
        DETAIL_GROUP,
        (
            "Times",
            [
                "collected_at",
                ("processing_started_at", "processing_completed_at"),
                "occurred_at",
            ],
        ),
        ("Thaw history", [("baseline_thaws", "baseline_unknown")]),
        ("Custody and storage", ["custodian", POSITION_ROW]),
        ("Reason", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["collected_at"].help_text = (
            f"Enter times in {timezone.get_default_timezone_name()} or include a UTC offset, "
            "for example 2026-11-01T01:30:00.123456-04:00."
        )
        for name, model in (
            ("specimen_type", SpecimenType),
            ("container_type", SpecimenContainerType),
            ("unit", QuantityUnit),
            ("participant", Participant),
            ("collection", Collection),
        ):
            self.fields[name].queryset = catalogue(model)
        self.fields["custodian"].queryset = staff_queryset()
        self.initial.setdefault("custodian", self.actor.pk)
        arrivals.add_field(self, self.actor)
        self.identifier_kinds = {
            IdentifierInput.field_name(kind.pk, kind.revision): kind
            for kind in catalogue(IdentifierKind)
        }
        names = list(self.identifier_kinds)
        for name, kind in self.identifier_kinds.items():
            rule = "Unique to one specimen." if kind.unique_values else "Values may repeat."
            self.fields[name] = IdentifierValueField(
                label=f"{kind.name} ({kind.code})",
                required=False,
                help_text=f"{rule} As printed, up to 80 characters. No donor details.",
            )
        # Never silently drop a scan if a manager changed or deactivated its kind.
        self.stale_fields = [
            key
            for key in self.data
            if key.startswith("identifier_")
            and key not in self.identifier_kinds
            and self.data.get(key, "").strip()
        ]
        for name in self.stale_fields:
            self.fields[name] = IdentifierValueField(label="Previous identifier", required=False)
        self.groups = (
            self.groups[0],
            ("Other identifiers (optional)", [*names, *self.stale_fields]),
            *self.groups[1:],
        )
        self.fields["position_label"].help_text = (
            "Optional: store it now. " + self.fields["position_label"].help_text
        )

    def clean(self):
        data = super().clean()
        for name in self.stale_fields:
            self.add_error(name, "This kind changed. Clear this field and check the current kinds.")
        data["identifiers"] = tuple(
            IdentifierInput(kind.pk, kind.revision, data[name])
            for name, kind in self.identifier_kinds.items()
            if data.get(name)
        )
        if data.get("baseline_unknown"):
            if data.get("baseline_thaws") is not None:
                self.add_error(
                    "baseline_thaws", "Clear the number, or untick Unknown to give a count."
                )
            data["baseline_thaws"] = None
        elif data.get("baseline_thaws") is None and "baseline_thaws" not in self.errors:
            self.add_error("baseline_thaws", "Enter the number of prior thaws, or tick Unknown.")
        return data


# --- placement and custody ------------------------------------------------------------------


class PlaceForm(ActionForm):
    with_position = "required"
    occurred_at = RepositoryDateTimeField(label="Placed at")
    reason = reason_field(initial="Stored after processing")
    groups = (("Position", [POSITION_ROW]), ("Record", ["occurred_at", "reason"]))


class IntoBoxForm(ActionForm):
    """Several specimens into one box (Store, Check in, Relocate): the selection, the box, an
    optional start, and one time and reason. Subclasses add their fields and groups; the first
    group holds the box and start (the template puts Propose positions under it).

    The rows (StoreRowFormSet or CheckInRowFormSet) carry each specimen's revisions and its
    position label.
    """

    id_prefix = "store"
    id = forms.Field(required=False, widget=forms.MultipleHiddenInput)
    source = forms.CharField(required=False, max_length=80, widget=forms.HiddenInput)
    proposed_box = forms.CharField(required=False, max_length=40, widget=forms.HiddenInput)
    start = forms.CharField(
        label="Start at",
        max_length=20,
        required=False,
        help_text="Optional. The first position to fill, for example A1. Earlier positions are "
        "not proposed.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )

    def __init__(self, *args, choices=None, **kwargs):
        # Own ids: the dialog opens over the Specimens register, whose filters have a "box" field.
        kwargs.setdefault("auto_id", f"{self.id_prefix}_%s")
        super().__init__(*args, **kwargs)
        self.fields["box"] = forms.ChoiceField(
            label="Box",
            choices=[("", "Choose a box…"), *(box_choices() if choices is None else choices)],
            help_text="Active boxes with their storage unit, rack and free positions.",
        )
        self.fields["box"].col = "col-md-8"
        self.fields["start"].col = "col-md-4"
        self.order_fields(["box", "start"])

    def clean_id(self):
        value = self.cleaned_data.get("id") or []
        return [value] if isinstance(value, str) else list(value)


class StoreForm(IntoBoxForm):
    """Store specimens without a position in a box."""

    occurred_at = RepositoryDateTimeField(label="Stored at")
    reason = reason_field(initial="Stored after processing")
    groups = (
        ("Where to store", [("box", "start")]),
        ("Record", ["occurred_at", "reason"]),
    )


class RelocateSpecimensForm(IntoBoxForm):
    """Move stored specimens into another box, for example to consolidate part-empty boxes."""

    id_prefix = "relocate"
    occurred_at = RepositoryDateTimeField(label="Moved at")
    reason = reason_field()
    groups = (
        ("Where to move them", [("box", "start")]),
        ("Record", ["occurred_at", "reason"]),
    )


class StoreRowForm(forms.Form):
    """One specimen of a batch into a box: hidden revisions seen when the form opened, its
    position."""

    specimen = forms.UUIDField(widget=forms.HiddenInput)
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    expected_occupancy_revision = forms.IntegerField(widget=forms.HiddenInput)
    position_label = forms.CharField(
        label="Position",
        max_length=20,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )


StoreRowFormSet = forms.formset_factory(
    StoreRowForm,
    extra=0,
    max_num=MAX_BATCH,
    validate_max=True,
    absolute_max=MAX_BATCH,
)


class RelocateForm(ActionForm):
    with_position = "required"
    corrects = forms.ChoiceField(
        label="This corrects a wrong movement",
        required=False,
        help_text="Optional. Choose the earlier movement of this specimen that was recorded "
        "wrongly; this move is then recorded as its correction.",
    )
    occurred_at = RepositoryDateTimeField(label="Moved at")
    reason = reason_field()
    groups = (
        ("New position", [POSITION_ROW]),
        ("Record", ["corrects", "occurred_at", "reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_role(self.actor, "admin", "manager"):
            # Correcting movement history is for repository managers; others never see it.
            del self.fields["corrects"]
            self.groups = (
                ("New position", [POSITION_ROW]),
                ("Record", ["occurred_at", "reason"]),
            )
            return
        events = (
            MoveEvent.objects.filter(
                members__occupancy_id=self.specimen.occupancy_id,
                node__isnull=True,
                box__isnull=True,
                corrected_by__isnull=True,
            )
            .distinct()
            .order_by("-occurred_at", "-recorded_at")
        )
        labels = [(event, movement_label(event)) for event in events]
        counts = Counter(label for _, label in labels)
        choices = [("", "No, a new movement")]
        for event, label in labels:
            if counts[label] > 1:
                label = f"{label} · {movement_reference(event)}"
            choices.append((str(event.pk), label))
        self.fields["corrects"].choices = choices


class CheckOutForm(ActionForm):
    recipient = StaffChoiceField(label="Taken by", help_text="Who takes custody of it.")
    destination = forms.CharField(
        label="Destination", max_length=160, help_text="Where it is going, e.g. Processing bench 2."
    )
    occurred_at = RepositoryDateTimeField(label="Checked out at")
    reason = reason_field()
    groups = (("Check-out", ["recipient", "destination", "occurred_at", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = staff_queryset()
        self.initial.setdefault("recipient", self.actor.pk)


class CheckOutSpecimensForm(ActionForm):
    """Record one check-out for several specimens: the selection, the taker, the destination, one
    time and reason. The rows (CheckOutRowFormSet) carry each specimen's revisions and whether
    staff confirmed they took it."""

    id = forms.Field(required=False, widget=forms.MultipleHiddenInput)
    left_out = forms.Field(required=False, widget=forms.MultipleHiddenInput)
    recipient = StaffChoiceField(label="Taken by", help_text="Who takes custody of them.")
    destination = forms.CharField(
        label="Destination",
        max_length=160,
        help_text="Where they are going, e.g. Processing bench 2.",
    )
    occurred_at = RepositoryDateTimeField(label="Checked out at")
    reason = reason_field()
    groups = (
        ("Check-out", [("recipient", "destination")]),
        ("Record", ["occurred_at", "reason"]),
    )

    def __init__(self, *args, **kwargs):
        # Own ids: the dialog opens over pages whose filters may use the same field names.
        kwargs.setdefault("auto_id", "checkout_%s")
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = staff_queryset()
        self.initial.setdefault("recipient", self.actor.pk)
        self.fields["recipient"].col = "col-md-6"
        self.fields["destination"].col = "col-md-6"

    def clean_id(self):
        value = self.cleaned_data.get("id") or []
        return [value] if isinstance(value, str) else list(value)


class CheckOutRowForm(forms.Form):
    """One specimen of a batch check-out: hidden revisions seen when the form opened, and the
    confirmation that it was physically taken."""

    specimen = forms.UUIDField(widget=forms.HiddenInput)
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    expected_occupancy_revision = forms.IntegerField(widget=forms.HiddenInput)
    confirmed = forms.BooleanField(label="Taken", required=False)


CheckOutRowFormSet = forms.formset_factory(
    CheckOutRowForm,
    extra=0,
    max_num=MAX_BATCH,
    validate_max=True,
    absolute_max=MAX_BATCH,
)


THAW_CHOICES = (
    ("yes", "Yes, a thaw was observed"),
    ("no", "No thaw was observed"),
    ("unknown", "Not known"),
)
THAW_VALUES = {"yes": True, "no": False, "unknown": None}


class CheckInForm(ActionForm):
    with_position = "required"
    recipient = StaffChoiceField(label="Custodian after check-in")
    thaw_observed = forms.ChoiceField(
        label="Was a thaw observed while it was out?",
        choices=THAW_CHOICES,
        widget=forms.RadioSelect,
        help_text="Leaving storage is not a thaw. Record only what was observed.",
    )
    occurred_at = RepositoryDateTimeField(label="Checked in at")
    reason = reason_field()
    groups = (
        ("Position", [POSITION_ROW]),
        ("Check-in", ["recipient", "thaw_observed", "occurred_at", "reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = staff_queryset()
        self.initial.setdefault("recipient", self.actor.pk)

    def clean_thaw_observed(self):
        return THAW_VALUES[self.cleaned_data["thaw_observed"]]


THAW_ALL_CHOICES = (
    ("", "Choose…"),
    ("yes", "Yes, thaw observed"),
    ("no", "No thaw observed"),
    ("unknown", "Not known"),
)
# Short answers under the grid's "Thaw observed" heading, so the row stays in view at 390 px.
THAW_ROW_CHOICES = (("", "Choose…"), ("yes", "Yes"), ("no", "No"), ("unknown", "Not known"))


class CheckInSpecimensForm(IntoBoxForm):
    """Check in several checked-out specimens to one box. Each row answers the thaw question;
    "Same answer for all" (with its submit button) fills every row's answer and records nothing."""

    id_prefix = "checkin"
    recipient = StaffChoiceField(label="Custodian after check-in")
    thaw_all = forms.ChoiceField(
        label="Same answer for all",
        choices=THAW_ALL_CHOICES,
        required=False,
        help_text="Optional. Gives every specimen below this answer; you can still change any "
        "of them before saving. Leaving storage is not a thaw. Record only what was observed.",
    )
    occurred_at = RepositoryDateTimeField(label="Checked in at")
    reason = reason_field()
    groups = (
        ("Where to check in", [("box", "start")]),
        ("Record", ["recipient", "occurred_at", "reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = staff_queryset()
        self.initial.setdefault("recipient", self.actor.pk)


class CheckInRowForm(StoreRowForm):
    """One specimen of a batch check-in: its position and its own answer to the thaw question
    ("yes", "no" or "unknown"; blank until answered, which the save refuses)."""

    thaw_observed = forms.ChoiceField(
        label="Thaw observed", choices=THAW_ROW_CHOICES, required=False
    )


CheckInRowFormSet = forms.formset_factory(
    CheckInRowForm,
    extra=0,
    max_num=MAX_BATCH,
    validate_max=True,
    absolute_max=MAX_BATCH,
)


class TransferForm(ActionForm):
    recipient = StaffChoiceField(label="Hand over to")
    destination = forms.CharField(
        label="Destination", max_length=160, required=False, help_text="Optional."
    )
    occurred_at = RepositoryDateTimeField(label="Handed over at")
    reason = reason_field()
    groups = (("Custody transfer", ["recipient", "destination", "occurred_at", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient"].queryset = staff_queryset()


# --- quantity -------------------------------------------------------------------------------


class ConsumeForm(ActionForm):
    quantity = amount_field(
        "Amount used", "Exact amount taken from the specimen; the text you enter is kept."
    )
    occurred_at = RepositoryDateTimeField(label="Used at")
    reason = reason_field()
    groups = (("Consumption", ["quantity", "occurred_at", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"].suffix = self.specimen.unit.code


class AdjustForm(ActionForm):
    delta = amount_field(
        "Change in amount",
        "Signed: a positive amount adds, a negative amount removes, for example -0.25.",
    )
    occurred_at = RepositoryDateTimeField(label="Measured at")
    reason = reason_field()
    groups = (("Adjustment", ["delta", "occurred_at", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["delta"].suffix = self.specimen.unit.code


class ReasonForm(ActionForm):
    reason = reason_field()
    groups = (("", ["reason"]),)


class TimedReasonForm(ActionForm):
    occurred_at = RepositoryDateTimeField(label="When it happened")
    reason = reason_field()
    groups = (("", ["occurred_at", "reason"]),)


# --- holds and thaw -------------------------------------------------------------------------


class HoldForm(ActionForm):
    scope = forms.ChoiceField(
        label="Kind of hold",
        choices=(
            (Hold.Scope.DISPOSAL, "Disposal hold — blocks disposal only"),
            (
                Hold.Scope.USE,
                "Use hold — blocks check-out, splitting, use, hand-over and dispatch; not disposal",
            ),
            (Hold.Scope.ALL_USE, "All-use hold — blocks both use and disposal"),
        ),
        widget=forms.RadioSelect,
        help_text="A disposal hold keeps the material from being disposed of; a use hold keeps it "
        "unused but still lets it be disposed of; an all-use hold does both. A repository "
        "manager releases a hold.",
    )
    occurred_at = RepositoryDateTimeField(label="Placed at")
    reason = reason_field()
    groups = (("Hold", ["scope", "occurred_at", "reason"]),)


# --- other identifiers -----------------------------------------------------------------------

IDENTIFIER_HELP = (
    "As printed on the container or the sender's list, up to 80 characters. Spaces at either "
    "end are dropped; everything else is kept and compared exactly, capitals included. Never a "
    "value derived from a name, a record number or a birth date."
)


class IdentifierValueField(forms.CharField):
    """Validate the trimmed scan on the server. A browser length cap silently drops its tail."""

    def __init__(self, **kwargs):
        super().__init__(
            max_length=IDENTIFIER_MAX_LENGTH,
            widget=forms.TextInput(attrs={"spellcheck": "false", "autocomplete": "off"}),
            **kwargs,
        )
        self.widget.attrs.pop("maxlength", None)


class IdentifierForm(ActionForm):
    kind = forms.ModelChoiceField(
        label="Kind",
        queryset=IdentifierKind.objects.none(),
        empty_label="Choose a kind",
        help_text="Kinds are defined under Specimen catalogues. A specimen carries at most one "
        "current identifier of each kind.",
    )
    value = IdentifierValueField(label="Identifier", help_text=IDENTIFIER_HELP)
    groups = (("Identifier", ["kind", "value"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kind"].queryset = catalogue(IdentifierKind)
        self.fields["kind"].label_from_instance = lambda kind: (
            f"{kind.name} {kind.code}" + ("" if kind.unique_values else " (values may repeat)")
        )


class ThawCorrectForm(ActionForm):
    """An observed thaw counts 0 or 1; the baseline is a whole number or unknown."""

    count = forms.IntegerField(label="Thaws", min_value=0, max_value=MAX_BASELINE_THAWS)
    unknown = forms.BooleanField(label="Unknown", required=False)
    reason = reason_field()
    groups = (("Correction", [("count", "unknown"), "reason"]),)

    def __init__(self, *args, baseline, current, external=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.baseline = baseline or external
        if self.baseline:
            self.fields["count"].required = False
            self.fields["count"].label = (
                "Thaws while away" if external else "Thaws before registration"
            )
            self.fields["count"].help_text = (
                "As reported by the recipient: a whole number, or tick Unknown."
                if external
                else "A whole number, or tick Unknown."
            )
            self.initial.setdefault("count", current)
            self.initial.setdefault("unknown", current is None)
        else:
            self.fields.pop("unknown")
            self.fields["count"] = forms.TypedChoiceField(
                label="Did this thaw happen?",
                choices=(("1", "Yes, it happened (counts 1)"), ("0", "No, it did not (counts 0)")),
                coerce=int,
                widget=forms.RadioSelect,
            )
            self.initial.setdefault("count", "0" if current else "1")

    def clean(self):
        data = super().clean()
        if self.baseline:
            if data.get("unknown"):
                if data.get("count") is not None:
                    self.add_error("count", "Clear the number, or untick Unknown.")
                data["count"] = None
            elif data.get("count") is None and "count" not in self.errors:
                self.add_error("count", "Enter the number of thaws, or tick Unknown.")
        return data


class CustodyCorrectForm(ActionForm):
    """A dispatch has no staff recipient and a return no staff sender: those fields are left out."""

    destination = forms.CharField(label="Destination", max_length=160, required=False)
    from_custodian = StaffChoiceField(label="From", required=False)
    to_custodian = StaffChoiceField(label="To")
    reason = reason_field()
    groups = (("Correction", ["destination", ("from_custodian", "to_custodian"), "reason"]),)

    def __init__(self, *args, event, root_kind=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        queryset = staff_queryset(event.from_custodian_id, event.to_custodian_id)
        self.fields["from_custodian"].queryset = queryset
        self.fields["to_custodian"].queryset = queryset
        self.initial.setdefault("destination", event.destination)
        self.initial.setdefault("from_custodian", event.from_custodian_id)
        self.initial.setdefault("to_custodian", event.to_custodian_id)
        if root_kind == CustodyEvent.Kind.DISPATCH:
            del self.fields["to_custodian"]
            self.fields["destination"].help_text = "Where it was sent."
        elif root_kind == CustodyEvent.Kind.RETURN:
            del self.fields["from_custodian"]
            self.fields["destination"].label = "Returned from"
            self.fields["destination"].help_text = "Where it came back from."

    def changes(self):
        """Only the values that differ from the event, keyed as correct_custody expects."""
        data, event = self.cleaned_data, self.event
        values = {}
        if (data.get("destination") or "") != (event.destination or ""):
            values["destination"] = data.get("destination") or ""
        for name in ("from_custodian", "to_custodian"):
            user = data.get(name)
            if name in self.fields and user is not None and user.pk != getattr(event, f"{name}_id"):
                values[f"{name}_id"] = user.pk
        return values


CORRECT_LABELS = {
    "specimen_type": "Specimen type",
    "container_type": "Specimen container",
    "participant": "Participant",
    "collection": "Collection",
    "collected_at": "Collected",
    "processing_started_at": "Processing started",
    "processing_completed_at": "Processing completed",
    "collection_method": "Collection method",
    "additive": "Additive or preservative",
    "processing_method": "Processing method",
    "procedure_reference": "Procedure reference",
    "visit_label": "Visit label",
    "visit_id": "Study visit",
}
INHERITED = ("participant", "collection", "collected_at")


class CorrectForm(SpecimenDetailsForm):
    correcting = True
    has_times = True
    time_format = forms.CharField(widget=forms.HiddenInput, initial="iso8601")
    specimen_type = forms.ModelChoiceField(label="Specimen type", queryset=SpecimenType.objects)
    container_type = forms.ModelChoiceField(
        label="Specimen container", queryset=SpecimenContainerType.objects
    )
    participant = forms.ModelChoiceField(
        label="Participant",
        queryset=Participant.objects,
        required=False,
        help_text=f"Coded participant identifier only. {NO_IDENTIFYING_TEXT}",
        widget=RemoteSelect("active-participants"),
    )
    collection = forms.ModelChoiceField(
        label="Collection", queryset=Collection.objects, required=False
    )
    collected_at = RepositoryDateTimeField(
        label="Collected",
        help_text="Include the UTC offset if the local time occurred twice.",
    )
    processing_started_at = RepositoryDateTimeField(label="Processing started", required=False)
    processing_completed_at = RepositoryDateTimeField(label="Processing completed", required=False)
    reason = reason_field(help_text="Kept in the history with the earlier and new values.")
    groups = (
        ("Specimen", ["specimen_type", "container_type"]),
        ("Origin", ["participant", "collection"]),
        DETAIL_GROUP,
        ("Times", ["collected_at", ("processing_started_at", "processing_completed_at")]),
        ("Reason", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        specimen = self.specimen
        for name, model in (
            ("specimen_type", SpecimenType),
            ("container_type", SpecimenContainerType),
            ("participant", Participant),
            ("collection", Collection),
        ):
            current = getattr(specimen, f"{name}_id")
            self.fields[name].queryset = catalogue(model, current)
            self.initial.setdefault(name, current)
        prepare_correction_times(
            self, specimen, ("collected_at", "processing_started_at", "processing_completed_at")
        )
        if specimen.parent_id:
            for name in INHERITED:
                self.fields[name].disabled = True
                self.fields[
                    name
                ].help_text = "Comes from the parent specimen; correct the parent instead."

    def changes(self):
        """Names of the allow-listed fields whose submitted value differs from the record."""
        changed = []
        for name in CORRECT_LABELS:
            # An old client that never offered these fields must not clear them.
            if (
                name
                in (
                    "collection_method",
                    "additive",
                    "processing_method",
                    "procedure_reference",
                    "visit_label",
                    "visit_id",
                )
                and name not in self.data
            ):
                continue
            if name not in self.cleaned_data or self.fields[name].disabled:
                continue
            new = self.cleaned_data[name]
            if name == "visit_label" and self.specimen.visit_id and not new:
                continue  # the stored label is a snapshot, never an editable default
            old = getattr(self.specimen, name)
            if hasattr(old, "pk"):
                old = old.pk
            if hasattr(new, "pk"):
                new = new.pk
            # Re-selecting a renamed visit refreshes the label. "Keep" preserves it.
            if old != new or (name == "visit_id" and "visit_revision" in self.cleaned_data):
                changed.append(name)
        return changed


# --- disposal -------------------------------------------------------------------------------


class DisposalRequestForm(ActionForm):
    category = forms.ChoiceField(
        label="Reason category",
        required=False,
        help_text="Optional. The code and name are kept as selected, even if the category changes.",
        error_messages={
            "invalid_choice": "Choose an active category. Reopen the form to see changes."
        },
    )
    method = forms.CharField(
        label="Method", max_length=160, help_text="For example: autoclave, then clinical waste."
    )
    destination = forms.CharField(
        label="Destination", max_length=160, help_text="Where the material goes."
    )
    reason = reason_field(help_text="Why it is disposed. Kept with the request.")
    groups = (("Disposal", ["method", "destination", "category", "reason"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = [
            ("", "No category"),
            *(
                (f"{entry.pk}:{entry.revision}", str(entry))
                for entry in DisposalCategory.objects.filter(is_active=True)
            ),
        ]

    def clean_category(self):
        value = self.cleaned_data["category"]
        if not value:
            return None, None
        pk, revision = value.split(":")
        return pk, int(revision)


DECISION_LABELS = {
    "approve": "Approve disposal",
    "reject": "Reject disposal request",
    "cancel": "Cancel disposal request",
}


class DecideForm(ActionForm):
    decision = forms.ChoiceField(label="Decision", widget=forms.RadioSelect)
    reason = reason_field(help_text="Kept with the decision.")
    groups = (("Decision", ["decision", "reason"]),)

    def __init__(self, *args, options, fixed=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["decision"].choices = [(o, DECISION_LABELS[o]) for o in options]
        if fixed:
            self.fields["decision"].widget = forms.HiddenInput()
            self.initial["decision"] = fixed
            self.groups = (("Decision", ["reason"]),)


# --- derivation entry grid ------------------------------------------------------------------


class DeriveForm(IntakeForm):
    kind = forms.ChoiceField(
        label="What are you making?",
        choices=(
            (Derivation.Kind.ALIQUOT, "Aliquots: same type and unit as the parent"),
            (Derivation.Kind.DERIVATIVE, "Derivatives: a different material"),
        ),
        widget=forms.RadioSelect,
        initial=Derivation.Kind.ALIQUOT,
    )
    consumed = amount_field(
        "Taken from the parent",
        "Aliquot amounts must add up to it. Record process loss separately as consumption.",
    )
    procedure = forms.CharField(
        label="Procedure",
        max_length=160,
        required=False,
        help_text=(
            "Each new specimen takes this reference. Leave blank to copy the parent’s reference. "
            f"{NO_IDENTIFYING_TEXT}"
        ),
    )
    processing_method = DetailChoiceField(
        label="Processing method for derivatives",
        queryset=ProcessingMethod.objects,
        required=False,
        help_text="Optional. Leave blank for aliquots, which keep the parent’s method.",
    )
    occurred_at = RepositoryDateTimeField(label="Made at")
    reason = reason_field()
    groups = (
        ("Split", ["kind", "consumed", "procedure", "processing_method"]),
        ("Record", ["occurred_at", "reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["consumed"].suffix = self.specimen.unit.code
        self.fields["processing_method"].queryset = catalogue(ProcessingMethod)


class ChildForm(forms.Form):
    """One row of the entry grid: a new aliquot or derivative and its optional position."""

    specimen_type = forms.ModelChoiceField(label="Specimen type", queryset=SpecimenType.objects)
    container_type = forms.ModelChoiceField(
        label="Specimen container", queryset=SpecimenContainerType.objects
    )
    quantity = amount_field("Amount")
    unit = forms.ModelChoiceField(label="Unit", queryset=QuantityUnit.objects)
    identifier_kind = forms.ChoiceField(
        label="Identifier kind",
        required=False,
        error_messages={
            "invalid_choice": "This kind changed. Check the current kinds and choose again."
        },
    )
    identifier_value = IdentifierValueField(label="Identifier", required=False)

    def __init__(self, *args, actor=None, choices=(), catalogues=None, **kwargs):
        super().__init__(*args, **kwargs)
        catalogues = catalogues or {}
        self.identifier_kinds = catalogues.get("identifier_kinds", {})
        self.fields["identifier_kind"].choices = [
            ("", "No identifier"),
            *((key, str(kind)) for key, kind in self.identifier_kinds.items()),
        ]
        for name, model in (
            ("specimen_type", SpecimenType),
            ("container_type", SpecimenContainerType),
            ("unit", QuantityUnit),
        ):
            self.fields[name].queryset = catalogues.get(name, catalogue(model))
        add_position_fields(self, actor=actor, choices=choices, required=False, help_text=False)
        for name in ("box", "position_label"):
            self.fields[name].help_text = ""

    def clean(self):
        data = super().clean()
        resolve_position(self, data)
        key, value = data.get("identifier_kind"), data.get("identifier_value")
        if key and value:
            kind = self.identifier_kinds[key]
            data["identifier"] = IdentifierInput(kind.pk, kind.revision, value)
        elif key and "identifier_value" not in self.errors:
            self.add_error("identifier_value", "Enter the identifier or clear the kind.")
        elif value and "identifier_kind" not in self.errors:
            self.add_error("identifier_kind", "Choose a kind for this identifier.")
        return data


ChildFormSet = forms.formset_factory(
    ChildForm,
    extra=0,
    min_num=1,
    validate_min=True,
    max_num=MAX_CHILDREN,
    validate_max=True,
)
CHILD_FIELDS = (*ChildForm.base_fields, "box", "position_label")


class SplitBatchForm(ActionForm):
    selection = forms.CharField(widget=forms.HiddenInput)
    review = forms.CharField(required=False, widget=forms.HiddenInput)
    parents = forms.MultipleChoiceField(
        label="Parents",
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": "Include at least one parent."},
    )
    kind = deepcopy(DeriveForm.base_fields["kind"])
    count = forms.IntegerField(
        label="Children per parent",
        min_value=1,
        max_value=MAX_CHILDREN,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
    )
    container_type = forms.ModelChoiceField(
        label="Child container", queryset=SpecimenContainerType.objects
    )
    quantity = amount_field("Amount per child", "For aliquots, this is in each parent’s own unit.")
    specimen_type = forms.ModelChoiceField(
        label="Child type", queryset=SpecimenType.objects, required=False
    )
    unit = forms.ModelChoiceField(label="Child unit", queryset=QuantityUnit.objects, required=False)
    consumed = amount_field(
        "Taken from each parent", "In each parent’s own unit. For derivatives only."
    )
    consumed.required = False
    procedure = deepcopy(DeriveForm.base_fields["procedure"])
    processing_method = deepcopy(DeriveForm.base_fields["processing_method"])
    box = forms.ModelChoiceField(
        label="Box",
        queryset=Box.objects.filter(
            is_active=True, node__is_active=True, node__unit__is_active=True
        ),
        widget=RemoteSelect("active-storage-boxes"),
        required=False,
        help_text="Optional. Review splits to propose free positions in this box.",
    )
    occurred_at = deepcopy(DeriveForm.base_fields["occurred_at"])
    reason = deepcopy(DeriveForm.base_fields["reason"])
    groups = (
        ("Recipe", ["kind", ("count", "container_type", "quantity"), "procedure"]),
        ("Derivatives only", [("specimen_type", "unit"), ("consumed", "processing_method")]),
        ("Storage", ["box"]),
        ("Record", ["occurred_at", "reason"]),
    )

    def __init__(self, *args, parent_choices, **kwargs):
        super().__init__(*args, auto_id="split_%s", **kwargs)
        self.fields["parents"].choices = parent_choices
        for name in ("container_type", "specimen_type", "unit", "processing_method"):
            field = self.fields[name]
            field.queryset = catalogue(field.queryset.model)

    def clean(self):
        data = super().clean()
        count = data.get("count", 0) * len(data.get("parents", []))
        if count > MAX_BATCH:
            self.add_error(
                "count", f"Make at most {MAX_BATCH} children in one split ({count} planned)."
            )
        derivative = data.get("kind") == Derivation.Kind.DERIVATIVE
        for name in ("specimen_type", "unit", "consumed", "processing_method"):
            if name in self.errors:
                continue
            if derivative and not data.get(name):
                self.add_error(name, "Complete this field for derivatives.")
            if not derivative and data.get(name):
                self.add_error(name, "Clear this field for aliquots.")
        return data


class SplitPositionForm(forms.Form):
    position_label = deepcopy(StoreRowForm.base_fields["position_label"])


SplitPositionFormSet = forms.formset_factory(
    SplitPositionForm, extra=0, max_num=MAX_BATCH, validate_max=True, absolute_max=MAX_BATCH
)
