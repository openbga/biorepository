"""The incoming shipment a new specimen arrived in, without specimens importing its owner.

Registering a specimen or committing an import can name an open incoming shipment. The app that
owns incoming shipments (distribution) registers one `Arrivals` in its AppConfig.ready; without
it the forms offer no shipment and the services refuse one. Specimens passes only ids and reads
plain values back.

- `open_choices(user)` -> [(id, label)]: the open shipments the user may name, [] for a user
  who may not.
- `link(actor, shipment_id, specimens, import_batch_id=None)`: runs inside the caller's
  registration or import transaction, so the links commit with the registration or not at all.
  It checks the actor's role, locks the shipment, refuses one that is not open with a
  ValidationError on FIELD, records the attributed audit event and returns the shipment's
  number.
- `shown(user, specimen)` -> {"label", "url", "status_label", "status_tone"} or None: the
  specimen record's link, None for a user who may not read incoming shipments.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django import forms
from django.core.exceptions import ValidationError

FIELD = "incoming_shipment"


@dataclass(frozen=True)
class Arrivals:
    open_choices: Callable
    link: Callable
    shown: Callable


ARRIVALS = []  # at most one Arrivals, appended by its owner's AppConfig.ready


def _hook():
    return ARRIVALS[0] if ARRIVALS else None


def available():
    return _hook() is not None


def open_choices(user):
    hook = _hook()
    return hook.open_choices(user) if hook else []


def link(actor, shipment_id, specimens, *, import_batch_id=None):
    """Link newly registered specimens to the named shipment; its number, or None if unnamed."""
    if not shipment_id:
        return None
    hook = _hook()
    if hook is None:
        raise ValidationError({FIELD: "Incoming shipments are not available here."})
    return hook.link(actor, shipment_id, specimens, import_batch_id=import_batch_id)


def shown(user, specimen):
    hook = _hook()
    return hook.shown(user, specimen) if hook else None


def add_field(form, actor):
    """Add the optional FIELD to a registration or import commit form when shipments exist.

    Its choices are the open shipments now, so a shipment closed since the form opened is
    refused on submit; the service repeats the check under lock.
    """
    if not available():
        return
    form.fields[FIELD] = forms.ChoiceField(
        label="Incoming shipment",
        required=False,
        choices=[("", "None"), *open_choices(actor)],
        help_text="Optional. The open incoming shipment the specimens arrived in.",
        error_messages={
            # Neutral: the choices are capped (newest first), so an older open shipment is
            # refused here as well as one closed since the form opened.
            "invalid_choice": "Choose one of the open incoming shipments listed."
        },
    )
