"""Quality control test and result forms: transport and input shape only; quality.qc_services
repeats every rule."""

from django import forms
from django.core.exceptions import ValidationError

from equipment.forms import (
    GroupedForm,
    StaffChoiceField,
    apply_errors,  # noqa: F401 -- shared view error adapter
    local,
    now_to_the_second,
    staff_choices,
    text_field,
    when_field,
)

from . import qc_services as services
from .forms import reason_field
from .models import QC_MAX_CHOICES, QC_MAX_PLACES, QC_UNIT_LENGTH, QC_VALUE_TEXT_LENGTH, QualityTest


class QualityTestForm(GroupedForm):
    code = forms.CharField(
        label="Code",
        max_length=40,
        help_text="Letters, digits, '.', '_' or '-'; stored in capitals.",
        widget=forms.TextInput(attrs={"autocapitalize": "characters", "spellcheck": "false"}),
    )
    name = forms.CharField(label="Name", max_length=160)
    kind = forms.ChoiceField(
        label="Result type",
        choices=[("", "Choose"), *QualityTest.Kind.choices],
        help_text="A number in a unit, or one of the values you list.",
    )
    unit = forms.CharField(
        label="Unit",
        max_length=QC_UNIT_LENGTH,
        required=False,
        help_text="Numeric tests: the unit values are entered in, for example ng/µL.",
        widget=forms.TextInput(attrs={"spellcheck": "false"}),
    )
    no_unit = forms.BooleanField(
        label="No unit",
        required=False,
        help_text="Numeric tests: a ratio or index, such as A260/A280.",
    )
    decimal_places = forms.IntegerField(
        label="Decimal places",
        required=False,
        min_value=0,
        max_value=QC_MAX_PLACES,
        widget=forms.NumberInput(attrs={"unit": "places"}),
        help_text=f"Numeric tests: the most decimal places staff enter, 0 to {QC_MAX_PLACES}. "
        "Values are never rounded.",
    )
    choices = forms.CharField(
        label="Listed values",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=f"Choice tests: one value per line, in the order offered, at most "
        f"{QC_MAX_CHOICES}.",
    )
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        initial=True,
        help_text="Clear it to stop offering the test for new results. Its results stay.",
    )
    reason = reason_field("Reason for the change")
    revision = forms.IntegerField(widget=forms.HiddenInput, required=False)

    groups = (
        ("Test", [("code", "name"), "kind"]),
        ("Numeric result", [("unit", "decimal_places"), "no_unit"]),
        ("Listed values", ["choices"]),
        ("Status", ["is_active", "reason"]),
    )

    def __init__(self, *args, instance=None, in_use=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance
        if instance is None:
            del self.fields["reason"]
            del self.fields["revision"]
            del self.fields["is_active"]
            return
        self.initial.update(
            code=instance.code,
            name=instance.name,
            kind=instance.kind,
            unit=instance.unit,
            no_unit=instance.no_unit,
            decimal_places=instance.decimal_places,
            choices="\n".join(instance.choices),
            is_active=instance.is_active,
            revision=instance.revision,
        )
        if in_use:
            for name in services.FROZEN_IN_USE:
                self.fields[name].disabled = True
                self.fields[name].help_text = "Fixed: results use this test."

    def test_values(self):
        data = self.cleaned_data
        values = {name: data.get(name) for name in services.TEST_FIELDS if name in data}
        if "is_active" not in self.fields:
            values["is_active"] = True
        return values


class TestChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        unit = f" ({obj.unit_display})" if obj.is_numeric else ""
        return f"{obj.name} {obj.code}{unit}"


class QualityResultForm(GroupedForm):
    """Record (no `result`) or correct a result. With a known test (chosen in the address or the
    result's own) only its value control is shown: a number with its unit, or its listed values."""

    test = TestChoiceField(
        label="Test", queryset=QualityTest.objects.none(), empty_label="Choose a test"
    )
    value = forms.CharField(
        label="Value",
        required=False,
        max_length=QC_VALUE_TEXT_LENGTH,
        # The house number widget: a text input (the exact string reaches the server) with the
        # unit as its addon once the test is known.
        widget=forms.NumberInput(attrs={"inputmode": "decimal"}),
        help_text="Numeric tests: as reported, for example 52.4. It is kept exactly as entered.",
    )
    choice = forms.ChoiceField(
        label="Listed value",
        required=False,
        help_text="Tests with listed values: the value observed.",
    )
    measured_at = when_field("Measured at")
    method = forms.CharField(
        label="Method or instrument",
        max_length=services.METHOD_LENGTH,
        required=False,
        help_text="Optional, for example the instrument or kit.",
    )
    performed_by = StaffChoiceField(
        label="Performed by",
        queryset=None,
        required=False,
        empty_label="Not a staff member",
        help_text="The staff member who measured it. Leave empty for an external laboratory.",
    )
    external_lab = forms.CharField(
        label="External laboratory",
        max_length=services.LAB_LENGTH,
        required=False,
        help_text="When another laboratory measured it.",
    )
    external_reference = forms.CharField(
        label="Laboratory reference",
        max_length=services.REFERENCE_LENGTH,
        required=False,
        help_text="Optional: the laboratory's report or sample reference.",
    )
    note = text_field("Note", rows=2, help_text="Optional. Do not enter identifying information.")
    reason = reason_field("Reason for the correction")
    revision = forms.IntegerField(widget=forms.HiddenInput, required=False)

    groups = (
        ("Result", ["test", "value", "choice", "measured_at", "method"]),
        ("Who measured it", ["performed_by", ("external_lab", "external_reference")]),
        ("Note", ["note"]),
        ("Correction", ["reason"]),
    )

    def __init__(self, *args, actor, specimen, test=None, result=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.specimen = specimen
        self.result = result
        # The other control's entry, kept when the test came from the posted choice so that a
        # number typed for a choice test (or a listed value picked for a numeric one) is
        # reported rather than dropped.
        self.stray = None
        from_post = False
        previous = result.current if result else None
        keep = previous.performed_by_id if previous else None
        self.fields["performed_by"].queryset = staff_choices(keep=keep)
        if result is not None:
            test = result.test
            del self.fields["test"]
            self.initial.update(
                value=previous.value_text if test.is_numeric else "",
                choice="" if test.is_numeric else previous.value_text,
                measured_at=local(previous.measured_at),
                method=previous.method,
                performed_by=previous.performed_by_id,
                external_lab=previous.external_lab,
                external_reference=previous.external_reference,
                note=previous.note,
                revision=result.revision,
            )
        else:
            del self.fields["reason"]
            del self.fields["revision"]
            tests = services.recordable_tests(actor=actor)
            self.fields["test"].queryset = tests
            self.initial.setdefault("measured_at", now_to_the_second())
            self.initial.setdefault("performed_by", actor.pk)
            if test is None and self.is_bound:
                try:
                    test = tests.filter(pk=self.data.get(self.add_prefix("test")) or None).first()
                except ValidationError:
                    test = None  # not a test id: the field reports an invalid choice
                from_post = test is not None
            if test is not None:
                self.initial["test"] = test.pk
        self.chosen_test = test
        self.fields["measured_at"].help_text = "Not in the future, not before collection."
        if from_post:
            other = "choice" if test.is_numeric else "value"
            if str(self.data.get(self.add_prefix(other)) or "").strip():
                self.stray = other
        if test is None or self.stray == "choice":
            # Any test: both controls, the listed values grouped by their test.
            self.fields["choice"].choices = [
                ("", "Choose a listed value"),
                *[
                    (f"{t.name} {t.code}", [(value, value) for value in t.choices])
                    for t in self.fields["test"].queryset
                    if not t.is_numeric
                ],
            ]
        if test is not None and test.is_numeric:
            if self.stray != "choice":
                del self.fields["choice"]
            self.fields["value"].required = True
            self.fields["value"].widget.attrs["unit"] = (
                previous.unit if previous else test.unit
            ) or "no unit"
            places = test.decimal_places
            hint = "As reported, kept exactly as entered; " + (
                "a whole number."
                if places == 0
                else f"at most {places} decimal place{'s' if places != 1 else ''}."
            )
            if previous and services.places_in(previous.value_text) > places:
                hint += (
                    f" The recorded value {previous.value_text} has more and can be kept as it is."
                )
            self.fields["value"].help_text = hint
        elif test is not None:
            if self.stray != "value":
                del self.fields["value"]
            self.fields["choice"].required = True
            listed = list(test.choices)
            if previous and previous.value_text not in listed:
                listed.append(previous.value_text)  # recorded before the list changed
            self.fields["choice"].choices = [("", "Choose a listed value")] + [
                (value, value) for value in listed
            ]

    def clean(self):
        cleaned = super().clean()
        if self.stray == "choice" and "choice" not in self.errors:
            self.add_error("choice", "This test takes a number. Clear the listed value.")
        if self.stray == "value" and "value" not in self.errors:
            self.add_error("value", "This test takes a listed value. Clear the number.")
        return cleaned

    def result_values(self):
        data = self.cleaned_data
        return {
            "value": data.get("value", ""),
            "choice": data.get("choice", ""),
            "measured_at": data.get("measured_at"),
            "method": data.get("method", ""),
            "performed_by": data.get("performed_by"),
            "external_lab": data.get("external_lab", ""),
            "external_reference": data.get("external_reference", ""),
            "note": data.get("note", ""),
        }


class WithdrawResultForm(GroupedForm):
    reason = reason_field("Reason for withdrawal")
    revision = forms.IntegerField(widget=forms.HiddenInput)
    groups = (("Withdrawal", ["reason"]),)
