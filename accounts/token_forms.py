from allauth.mfa.adapter import get_adapter as mfa_adapter
from django import forms

from .tokens import MAX_DAYS


class TokenForm(forms.Form):
    name = forms.CharField(
        max_length=80,
        help_text="Choose a name you recognize. Leave out secrets and personal details.",
    )
    days = forms.IntegerField(
        label="Expires after",
        min_value=1,
        max_value=MAX_DAYS,
        initial=90,
        widget=forms.NumberInput(attrs={"unit": "days"}),
        help_text=f"Enter 1 to {MAX_DAYS} days.",
    )
    password = forms.CharField(
        label="Current password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    code = forms.CharField(
        label="Authentication code",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "one-time-code"}),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if mfa_adapter().is_mfa_enabled(user):
            self.fields["password"].required = False
            self.fields["password"].help_text = "Enter your password or a two-factor code below."
        else:
            del self.fields["code"]

    def clean(self):
        data = super().clean()
        if "code" in self.fields and bool(data.get("code")) == bool(data.get("password")):
            raise forms.ValidationError("Enter either your current password or a two-factor code.")
        return data


class RevokeForm(forms.Form):
    reason = forms.CharField(
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="The audit trail keeps this reason. Leave out secrets and personal details.",
    )
