"""Storage forms. Transport and input shape only; storage.services repeats every rule."""

import json
import zoneinfo

from django import forms
from django.db.models import Count, F, Max, Q
from django.utils import timezone

from core.form_fields import RepositoryDateTimeField
from core.lookups import RemoteSelect

from .models import (
    ABSOLUTE_ZERO,
    MAX_DEPTH,
    Box,
    ContainerType,
    LayoutNode,
    Occupancy,
    Room,
    Site,
    StorageClass,
    StorageUnit,
)
from .recipes import CHILD_KINDS, MAX_SLOTS, MAX_TOP_LEVEL_SLOT

TIMEZONES = sorted(zoneinfo.available_timezones())


class StorageMapForm(forms.Form):
    """Jump to a box, or follow a map link to one active unit or branch."""

    unit = forms.ModelChoiceField(
        queryset=StorageUnit.objects.filter(is_active=True), required=False
    )
    node = forms.ModelChoiceField(
        queryset=LayoutNode.objects.filter(is_active=True, unit__is_active=True), required=False
    )
    item = forms.ModelChoiceField(
        queryset=Occupancy.objects.filter(
            position__box__is_active=True,
            position__box__node__is_active=True,
            position__box__node__unit__is_active=True,
        ).select_related("position__box__node"),
        required=False,
    )
    box = forms.ModelChoiceField(
        label="Find a box",
        empty_label="Code, name or rack path",
        queryset=Box.objects.filter(
            is_active=True, node__is_active=True, node__unit__is_active=True
        ).select_related("node"),
        widget=RemoteSelect("active-storage-boxes"),
        required=False,
    )

    def clean(self):
        data = super().clean()
        if sum(len(self.data.getlist(key)) for key in self.fields) > 1:
            raise forms.ValidationError("Choose one location at a time.")
        if any(key in self.data and not self.data[key] for key in self.fields):
            raise forms.ValidationError("Choose an active location.")
        return data


def apply_errors(form, error):
    """Show a service ValidationError on the form, under the field it names where it can."""
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            for item in errors:
                target = FIELD_ALIASES.get(name, name)
                form.add_error(target if target in form.fields else None, item)
    else:
        for item in error.error_list:
            form.add_error(None, item)


FIELD_ALIASES = {"position_id": None, "corrects": None}


class GroupedForm:
    groups = ()

    def grouped(self):
        return [
            (legend, [self[name] for name in names if name in self.fields])
            for legend, names in self.groups
            if any(name in self.fields for name in names)
        ]


def reason_field(label="Reason for the change", help_text="Kept in the history with the change."):
    return forms.CharField(
        label=label,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=help_text,
    )


def revision_field(value):
    return forms.IntegerField(widget=forms.HiddenInput, initial=value)


class CodeField(forms.CharField):
    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 40)
        kwargs.setdefault(
            "help_text",
            "Up to 40 letters, digits, '.', '_' or '-'. Stored in capitals; it can never be "
            "changed or reused.",
        )
        super().__init__(**kwargs)
        self.widget.attrs.update({"autocapitalize": "characters", "spellcheck": "false"})


def available_box_parents():
    return (
        LayoutNode.objects.filter(is_active=True, unit__is_active=True, box_slots__gt=0)
        .annotate(used=Count("boxes", filter=Q(boxes__is_active=True)))
        .filter(used__lt=F("box_slots"))
        .select_related("unit")
        .order_by("unit__code", "path")
    )


def available_node_parents(subtree_height=1):
    return (
        LayoutNode.objects.filter(
            is_active=True,
            unit__is_active=True,
            child_slots__gt=0,
            depth__lte=MAX_DEPTH - subtree_height,
        )
        .annotate(used=Count("children", filter=Q(children__is_active=True)))
        .filter(used__lt=F("child_slots"))
        .select_related("unit")
        .order_by("unit__code", "path")
    )


class NodeChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, node):
        holds = (
            f"{node.box_slots} box slots" if node.box_slots else f"{node.child_slots} node slots"
        )
        where = node.path.replace("/", " / ")
        return f"{node.unit.code} / {where} ({node.get_kind_display()}, {holds})"


class DefinitionForm(GroupedForm, forms.Form):
    """Create form; with an instance it becomes the reasoned edit form (create_only removed)."""

    create_only = ()

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance
        if instance is not None:
            for name in self.create_only:
                self.fields.pop(name, None)
            self.fields["reason"] = reason_field()
            self.fields["expected_revision"] = revision_field(instance.revision)
            for name in self.fields:
                if hasattr(instance, name) and name not in ("reason", "expected_revision"):
                    self.initial.setdefault(name, getattr(instance, name))


class SiteForm(DefinitionForm):
    code = CodeField(label="Code")
    name = forms.CharField(label="Name", max_length=160)
    timezone = forms.ChoiceField(
        label="Time zone",
        choices=[(name, name) for name in TIMEZONES],
        initial="America/New_York",
        help_text="IANA time zone of the site, recorded as a setup fact. Times in forms use the "
        "repository's time zone.",
    )
    create_only = ("code",)
    groups = (("Site", ["code", "name", "timezone"]), ("Change", ["reason"]))


class RoomForm(DefinitionForm):
    site = forms.ModelChoiceField(label="Site", queryset=Site.objects.filter(is_active=True))
    code = CodeField(label="Code", help_text="Unique within the site; never changed or reused.")
    name = forms.CharField(label="Name", max_length=160)
    create_only = ("site", "code")
    groups = (("Room", ["site", "code", "name"]), ("Change", ["reason"]))


class UnitForm(DefinitionForm):
    room = forms.ModelChoiceField(
        label="Room",
        queryset=Room.objects.filter(is_active=True).select_related("site"),
    )
    code = CodeField(label="Code")
    name = forms.CharField(label="Name", max_length=160)
    storage_class = forms.ModelChoiceField(
        label="Storage class", queryset=StorageClass.objects.filter(is_active=True)
    )
    technology = forms.ChoiceField(label="Technology", choices=StorageUnit.Technology.choices)
    nominal_temperature = forms.DecimalField(
        label="Nominal temperature",
        max_digits=6,
        decimal_places=2,
        min_value=ABSOLUTE_ZERO,
        widget=forms.NumberInput(attrs={"unit": "°C"}),
        help_text="The unit's nominal set point as stated, e.g. -160.00. A definition, not a "
        "measurement; it never blocks storing an item.",
    )
    create_only = ("room", "code", "technology")
    groups = (
        ("Storage unit", ["room", "code", "name", "technology"]),
        ("Conditions", ["storage_class", "nominal_temperature"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "room" in self.fields:
            self.fields["room"].label_from_instance = lambda r: (
                f"{r.site.code} / {r.code} ({r.name})"
            )
        if self.instance is not None:
            self.initial["storage_class"] = self.instance.storage_class_id
            # A class deactivated since stays selectable for this unit, so a rename still works.
            self.fields["storage_class"].queryset = StorageClass.objects.filter(
                Q(is_active=True) | Q(pk=self.instance.storage_class_id)
            )


class NodeForm(DefinitionForm):
    unit = forms.ModelChoiceField(
        label="Storage unit", queryset=StorageUnit.objects.filter(is_active=True)
    )
    parent = NodeChoiceField(
        label="Inside",
        queryset=available_node_parents(),
        error_messages={
            "invalid_choice": "Choose an available parent or the top level of the unit."
        },
        required=False,
        empty_label="Top level of the unit",
        help_text="A shelf holds racks; a rack, tower or canister holds shelves.",
    )
    kind = forms.ChoiceField(label="Kind", choices=LayoutNode.Kind.choices)
    code = CodeField(label="Code")
    name = forms.CharField(label="Name", max_length=160)
    slot = forms.IntegerField(
        label="Slot", min_value=1, help_text="Its numbered place in the unit or in its parent."
    )
    child_slots = forms.IntegerField(
        label="Node slots",
        min_value=0,
        max_value=MAX_SLOTS,
        initial=0,
        help_text="How many shelves or racks it holds. Give node slots or box slots, not both.",
    )
    box_slots = forms.IntegerField(
        label="Box slots",
        min_value=0,
        max_value=MAX_SLOTS,
        initial=0,
        help_text="How many boxes it holds directly.",
    )
    create_only = ("unit", "parent", "kind", "code", "slot")
    groups = (
        ("Where", ["unit", "parent", "slot"]),
        ("Rack or shelf", ["kind", "code", "name"]),
        ("Holds", ["child_slots", "box_slots"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, instance=instance, **kwargs)
        if instance is not None:
            field = "box_slots" if instance.box_slots else "child_slots"
            self.fields.pop("child_slots" if instance.box_slots else "box_slots")
            self.fields[field] = forms.IntegerField(
                label=self.fields[field].label,
                min_value=1,
                max_value=MAX_SLOTS,
                help_text=(
                    f"Enter the new total from 1 to {MAX_SLOTS}. "
                    "Only empty slots at the end can be removed."
                ),
            )

    def clean(self):
        data = super().clean()
        unit, parent = data.get("unit"), data.get("parent")
        if unit and parent and parent.unit_id != unit.pk:
            self.add_error("parent", "Choose a rack or shelf in the same storage unit.")
        if self.instance is None:
            nodes, boxes = data.get("child_slots") or 0, data.get("box_slots") or 0
            if (nodes > 0) == (boxes > 0):
                self.add_error("box_slots", "Give node slots or box slots: one of them, not both.")
        return data

    def retain_selected_parent(self):
        # A missing selected option would silently display the optional top-level choice.
        value = self["parent"].value()
        if value:
            parent = self.fields["parent"]
            choices = [choice for choice in parent.choices]
            if not any(str(pk) == str(value) for pk, _ in choices):
                choices.append((value, "Previous location (unavailable)"))
            parent.choices = choices


class BoxForm(DefinitionForm):
    node = NodeChoiceField(
        label="Rack or shelf",
        queryset=available_box_parents(),
        help_text="Choose a location with a free box slot.",
        error_messages={"invalid_choice": "Choose an available location with a free box slot."},
    )
    slot = forms.IntegerField(label="Box slot", min_value=1)
    container_type = forms.ModelChoiceField(
        label="Container type",
        queryset=ContainerType.objects.filter(is_active=True),
        help_text="The box grid. Every position is created with the box; the grid never changes.",
    )
    code = CodeField(label="Code")
    name = forms.CharField(
        label="Name", max_length=160, required=False, help_text="Optional; the code by default."
    )
    create_only = ("node", "slot", "container_type", "code")
    groups = (
        ("Where", ["node", "slot"]),
        ("Box", ["container_type", "code", "name"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "node" in self.fields:
            node = self.fields["node"]
            self.no_destinations = not node.queryset.exists()
            if self.no_destinations:
                node.empty_label = "No locations available"
                node.help_text = "Reopen this form when a location has a free box slot."


class ClassForm(DefinitionForm):
    code = CodeField(label="Code")
    name = forms.CharField(label="Name", max_length=160)
    description = forms.CharField(
        label="Description", max_length=500, required=False, widget=forms.Textarea({"rows": 3})
    )
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Inactive classes stay on existing units but cannot be chosen for new ones.",
    )
    create_only = ("code",)
    groups = (
        ("Storage class", ["code", "name", "description", "is_active"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, instance=instance, **kwargs)
        if instance is None:
            self.fields.pop("is_active")


class ContainerTypeForm(DefinitionForm):
    code = CodeField(
        label="Code",
        help_text="Up to 40 letters, digits, '.', '_' or '-'. An existing code adds a new version.",
    )
    name = forms.CharField(label="Name", max_length=160)
    rows = forms.IntegerField(label="Rows", min_value=1, max_value=100)
    columns = forms.IntegerField(label="Columns", min_value=1, max_value=100)
    label_scheme = forms.ChoiceField(
        label="Position labels", choices=ContainerType.LabelScheme.choices
    )
    fill_order = forms.ChoiceField(
        label="Numbering order",
        choices=ContainerType.FillOrder.choices,
        help_text="How positions are numbered from the labelled top-left corner (A1 or 1).",
    )
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Inactive types stay on existing boxes but cannot be chosen for new boxes.",
    )
    create_only = ("code",)
    groups = (
        ("Container type", ["code", "name", "is_active"]),
        ("Grid", ["rows", "columns", "label_scheme", "fill_order"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, instance=None, used=False, **kwargs):
        super().__init__(*args, instance=instance, **kwargs)
        if instance is None:
            self.fields.pop("is_active")
        elif used:
            for name in ("rows", "columns", "label_scheme", "fill_order"):
                self.fields.pop(name)


def _unique_recipe_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise forms.ValidationError(
                f"The key {json.dumps(key)} appears more than once in the same object. "
                "Keep one entry for this key."
            )
        result[key] = value
    return result


class JSONTextField(forms.CharField):
    widget = forms.Textarea

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.widget.attrs.update({"rows": 18, "spellcheck": "false", "class": "font-monospace"})

    def prepare_value(self, value):
        if isinstance(value, (dict, list)):
            return json.dumps(value, indent=2, ensure_ascii=False)
        return value

    def to_python(self, value):
        value = super().to_python(value)
        if not value:
            return value
        try:
            return json.loads(value, object_pairs_hook=_unique_recipe_keys)
        except json.JSONDecodeError as exc:
            message = f"Not valid JSON: {exc.msg} (line {exc.lineno})."
            raise forms.ValidationError(message) from None


class TemplateForm(DefinitionForm):
    code = CodeField(
        label="Code",
        help_text="Up to 40 letters, digits, '.', '_' or '-'. An existing code adds a new version.",
    )
    name = forms.CharField(label="Name", max_length=160)
    definition = JSONTextField(
        label="Layout recipe",
        help_text="JSON: storage class code, technology, nominal temperature as a quoted decimal "
        "and the tree of racks, shelves and boxes (see the page help).",
    )
    is_active = forms.BooleanField(
        label="Active", required=False, help_text="Inactive templates cannot be applied."
    )
    create_only = ("code",)
    groups = (
        ("Template", ["code", "name", "is_active"]),
        ("Layout", ["definition"]),
        ("Change", ["reason"]),
    )

    def __init__(self, *args, instance=None, used=False, **kwargs):
        super().__init__(*args, instance=instance, **kwargs)
        if instance is None:
            self.fields.pop("is_active")
        elif used:
            self.fields.pop("definition")


class MoveForm(GroupedForm, forms.Form):
    target = forms.ChoiceField(
        label="Move to",
        error_messages={
            "invalid_choice": "This destination is unavailable. Choose a location with a free slot."
        },
    )
    target_slot = forms.IntegerField(
        label="Slot",
        min_value=1,
        help_text="A free numbered slot in the destination (its page lists empty slots).",
    )
    occurred_at = RepositoryDateTimeField(label="Moved at")
    reason = reason_field(
        "Reason for the move", "Kept in the history of the container and of every item inside it."
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    expected_gate_revision = forms.IntegerField(widget=forms.HiddenInput)
    groups = (("Destination", ["target", "target_slot"]), ("Record", ["occurred_at", "reason"]))

    def __init__(self, *args, kind, obj, gate_revision, **kwargs):
        super().__init__(*args, **kwargs)
        self.kind = kind
        self.initial.setdefault("occurred_at", timezone.now())
        self.fields["occurred_at"].help_text = (
            f"Use {timezone.get_default_timezone_name()} time or include a UTC offset. "
            "A repeated hour needs its offset, for example 2026-11-01T01:30:00.123456-04:00. "
            "Use a time at or after the last movement of the container and its contents."
        )
        self.initial.setdefault("expected_revision", obj.revision)
        self.initial.setdefault("expected_gate_revision", gate_revision)
        choices = []
        if kind == "box":
            for node in available_box_parents():
                free = node.box_slots - node.used
                choices.append(
                    (
                        f"node:{node.pk}",
                        f"{node.unit.code} / {node.path.replace('/', ' / ')} "
                        f"({free} of {node.box_slots} box slots free)",
                    )
                )
        else:
            for unit in (
                StorageUnit.objects.filter(is_active=True)
                .annotate(
                    used=Count("nodes", filter=Q(nodes__parent__isnull=True, nodes__is_active=True))
                )
                .filter(used__lt=MAX_TOP_LEVEL_SLOT)
                .order_by("code")
            ):
                choices.append((f"unit:{unit.pk}", f"{unit.code}: top level"))
            descendants = Q(path__startswith=obj.path + "/")
            # A move carries retired descendants too, and preserves their relative depths.
            deepest = LayoutNode.objects.filter(descendants).aggregate(
                depth=Max("depth", default=obj.depth)
            )["depth"]
            subtree_height = deepest - obj.depth + 1
            parent_kinds = [
                parent for parent, children in CHILD_KINDS.items() if obj.kind in children
            ]
            for node in (
                available_node_parents(subtree_height)
                .filter(kind__in=parent_kinds)
                .exclude(Q(pk=obj.pk) | descendants)
            ):
                free = node.child_slots - node.used
                choices.append(
                    (
                        f"node:{node.pk}",
                        f"{node.unit.code} / {node.path.replace('/', ' / ')} "
                        f"({node.get_kind_display()}, {free} of {node.child_slots} node slots "
                        "free)",
                    )
                )
        target = self.fields["target"]
        target.choices = [("", "Choose…" if choices else "No destinations available"), *choices]
        self.no_destinations = not choices
        if self.no_destinations:
            for field in self.fields.values():
                field.widget.attrs["disabled"] = True
            target.help_text = (
                "No compatible location has a free slot. Reopen the form when a slot is available."
            )

    def clean_target(self):
        kind, _, pk = self.cleaned_data["target"].partition(":")
        return kind, pk


class BlockForm(GroupedForm, forms.Form):
    reason = reason_field()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    groups = (("", ["reason"]),)


class RetireForm(GroupedForm, forms.Form):
    reason = reason_field(
        "Reason for retirement", "Kept in the history. The record and its codes stay."
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    groups = (("", ["reason"]),)


class TemplateApplyForm(GroupedForm, forms.Form):
    room = forms.ModelChoiceField(
        label="Room", queryset=Room.objects.filter(is_active=True).select_related("site")
    )
    unit_code = CodeField(
        label="Unit code",
        help_text="Prefix of every generated code: rack T01 in unit VP-02 becomes VP-02-T01.",
    )
    unit_name = forms.CharField(label="Unit name", max_length=160)
    groups = (("New storage unit", ["room", "unit_code", "unit_name"]),)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["room"].label_from_instance = lambda r: f"{r.site.code} / {r.code} ({r.name})"


class TransferDestinationForm(forms.Form):
    destination = forms.ChoiceField(
        label="Destination unit",
        help_text="Check space and storage conditions. Capacity is not configured.",
    )
    nodes = forms.MultipleChoiceField(
        label="Racks and shelves",
        widget=forms.CheckboxSelectMultiple,
        help_text="Choose up to 200. Each moves with everything inside it.",
    )
    expected_gate_revision = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, source, nodes, gate, **kwargs):
        super().__init__(*args, **kwargs)
        destinations = (
            StorageUnit.objects.filter(is_active=True)
            .exclude(pk=source.pk)
            .select_related("storage_class")
            .annotate(
                used=Count("nodes", filter=Q(nodes__parent__isnull=True, nodes__is_active=True))
            )
        )
        choices = [
            (
                str(unit.pk),
                f"{unit.code} · {unit.storage_class.name} · {unit.nominal_temperature} "
                f"{unit.temperature_unit} · {unit.used} occupied slots",
            )
            for unit in destinations
        ]
        self.no_destinations = not choices
        self.fields["destination"].choices = [
            ("", "Choose…" if choices else "No other active units"),
            *choices,
        ]
        self.fields["nodes"].choices = [
            (str(n.pk), f"{n.code} · {n.get_kind_display()} · slot {n.slot}") for n in nodes
        ]
        self.initial["nodes"] = [str(n.pk) for n in nodes]
        self.initial["expected_gate_revision"] = gate


class TransferForm(forms.Form):
    destination_id = forms.UUIDField(widget=forms.HiddenInput)
    expected_gate_revision = forms.IntegerField(widget=forms.HiddenInput)
    occurred_at = RepositoryDateTimeField(label="Moved at")
    reason = reason_field("Reason for the move", "One reason for every selected rack or shelf.")

    def __init__(self, *args, destination, nodes, gate, originals=None, **kwargs):
        from .transfers import proposed_slots, top_level

        super().__init__(*args, **kwargs)
        self.initial.update(
            destination_id=destination.pk, expected_gate_revision=gate, occurred_at=timezone.now()
        )
        self.fields["occurred_at"].help_text = (
            f"Use {timezone.get_default_timezone_name()} time or include a UTC offset. "
            "Use a time at or after the last movement of every container and its contents."
        )
        occupied = dict(top_level(destination).values_list("slot", "code"))
        proposals = proposed_slots(nodes, occupied, originals)
        self.rows = []
        if self.is_bound:
            self.data = self.data.copy()
        for node in nodes:
            selected, slot, revision = f"take_{node.pk}", f"slot_{node.pk}", f"rev_{node.pk}"
            if self.is_bound and selected not in self.data:
                self.data.pop(slot, None)
            self.fields[selected] = forms.BooleanField(
                label=node.code,
                required=False,
                initial=True,
            )
            self.fields[revision] = revision_field(node.revision)
            self.fields[slot] = forms.IntegerField(
                label=f"Slot for {node.code}",
                min_value=1,
                max_value=MAX_TOP_LEVEL_SLOT,
                required=False,
                initial=proposals[node.pk],
            )
            original = originals.get(node.pk) if originals else None
            self.rows.append(
                (node, self[selected], self[slot], self[revision], original, occupied.get(original))
            )

    def clean(self):
        from .transfers import Placement

        data = super().clean()
        self.placements = []
        for node, selected, slot, revision, *_ in self.rows:
            if not data.get(selected.name):
                continue
            if slot.name in data and data[slot.name] is None:
                self.add_error(slot.name, f"Choose a free slot for {node.code}.")
            elif slot.name in data and revision.name in data:
                self.placements.append(Placement(node.pk, data[revision.name], data[slot.name]))
        if any(key.startswith("take_") and key not in self.fields for key in self.data):
            raise forms.ValidationError("The selected contents changed. Reopen the transfer.")
        if not self.errors and not self.placements:
            raise forms.ValidationError("Select at least one rack or shelf.")
        return data
