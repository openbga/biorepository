"""Location check form transport; the service enforces every rule again."""

from django import forms

from accounts.roles import require_role
from equipment.forms import DATE, GroupedForm
from storage.forms import apply_errors  # noqa: F401 -- shared view error adapter

from . import location_check_services as services
from .forms import reason_field
from .models import MAX_LOCATION_CHECK_SPECIMENS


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


class LocationCheckFilterForm(forms.Form):
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("open", "Open"), ("cancelled", "Cancelled")],
    )
