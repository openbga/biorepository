"""Location check form transport; the service enforces every rule again."""

from django import forms

from accounts.roles import require_role
from equipment.forms import DATE, GroupedForm
from storage.forms import apply_errors  # noqa: F401 -- shared view error adapter

from . import location_check_services as services
from .forms import reason_field
from .models import MAX_LOCATION_CHECK_SPECIMENS
from .services import TEXT_LIMIT


class UnitChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.code} · {obj.name}"


class LocationCheckCreateForm(GroupedForm):
    requested = forms.IntegerField(
        label="Specimens to check",
        min_value=1,
        max_value=MAX_LOCATION_CHECK_SPECIMENS,
        widget=forms.NumberInput(attrs={"unit": "specimens"}),
        help_text=f"1 to {MAX_LOCATION_CHECK_SPECIMENS}. The system chooses them at random.",
    )
    units = UnitChoiceField(
        queryset=None,
        required=False,
        label="Storage units",
        help_text="Optional. Leave empty to draw from all storage.",
    )
    registered_from = forms.DateField(
        label="Registered on or after",
        required=False,
        widget=DATE,
        help_text="Optional, in repository time, for example the date of the last check.",
    )
    reason = reason_field("Reason for the check")
    groups = (("Draw", ["requested", "units", "registered_from", "reason"]),)

    def __init__(self, *args, actor, **kwargs):
        require_role(actor, *services.OPERATE_ROLES)
        super().__init__(*args, **kwargs)
        self.fields["units"].queryset = services.scope_units(actor=actor)


class LocationCheckCancelForm(GroupedForm):
    reason = reason_field("Reason for cancellation")
    groups = (("Cancellation", ["reason"]),)


class LocationCheckCompleteForm(GroupedForm):
    """One row per sampled specimen; nothing is prefilled from the expected locations."""

    reason = reason_field("Completion reason")
    groups = (("Completion", ["reason"]),)

    def __init__(self, *args, check, **kwargs):
        super().__init__(*args, **kwargs)
        self.check = check
        for index, row in enumerate(check.specimens):
            accession = row["accession"]
            self.fields[f"result_{index}"] = forms.ChoiceField(
                label=f"{accession}: what was found",
                choices=[("", "Not yet recorded"), *services.RESULTS.items()],
                error_messages={"required": "Choose what was found."},
            )
            self.fields[f"observed_{index}"] = forms.CharField(
                label=f"{accession}: where it was found",
                required=False,
                max_length=services.OBSERVED_LIMIT,
                widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
            )
            self.fields[f"explanation_{index}"] = forms.CharField(
                label=f"{accession}: explanation",
                required=False,
                max_length=TEXT_LIMIT,
                widget=forms.TextInput(attrs={"autocomplete": "off"}),
            )

    def clean(self):
        cleaned = super().clean()
        results = {}
        for index, row in enumerate(self.check.specimens):
            result = cleaned.get(f"result_{index}")
            observed = cleaned.get(f"observed_{index}", "")
            explanation = cleaned.get(f"explanation_{index}", "")
            if result == "elsewhere" and not observed:
                self.add_error(f"observed_{index}", "Record where it was found.")
            if result and result != "elsewhere" and observed:
                self.add_error(
                    f"observed_{index}", "Clear this, or choose Found at another position."
                )
            if result in services.DISCREPANCIES and not explanation:
                self.add_error(f"explanation_{index}", "Explain the discrepancy.")
            results[row["specimen_id"]] = {
                "result": result,
                "observed_location": observed,
                "explanation": explanation,
            }
        cleaned["results"] = results
        return cleaned

    def specimen_rows(self):
        return [
            (
                index + 1,
                row,
                self[f"result_{index}"],
                self[f"observed_{index}"],
                self[f"explanation_{index}"],
            )
            for index, row in enumerate(self.check.specimens)
        ]


class LocationCheckFilterForm(forms.Form):
    status = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All statuses"),
            ("open", "Open"),
            ("completed", "Completed"),
            ("cancelled", "Cancelled"),
        ],
    )
