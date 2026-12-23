"""Specimen action forms and the derivation entry grid.

Each view is an Action form (docs/ui-standards.md section 2) rendered in the shared form dialog
with a full-page fallback. Views handle transport only: role check at entry, revisions captured
when the form opened, calling specimens.services and showing its errors under the fields they
concern. The services repeat every rule under lock; a form shown as unavailable here is a
courtesy, not the gate.
"""

import uuid
from dataclasses import dataclass

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse as url
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.roles import can_approve_disposal, has_role, staff_role_required
from core.timezones import format_recorded_time
from storage.models import Box, Occupancy, Position
from storage.queries import fill_proposal, locations
from storage.services import position_path

from . import arrivals, pull_list, services
from .forms import (
    CHILD_FIELDS,
    DECISION_LABELS,
    THAW_VALUES,
    AdjustForm,
    CheckInForm,
    CheckInRowFormSet,
    CheckInSpecimensForm,
    CheckOutForm,
    CheckOutRowFormSet,
    CheckOutSpecimensForm,
    ChildFormSet,
    ConsumeForm,
    CorrectForm,
    CustodyCorrectForm,
    DecideForm,
    DeriveForm,
    DisposalRequestForm,
    HoldForm,
    IdentifierForm,
    IntakeForm,
    PlaceForm,
    ReasonForm,
    RegisterForm,
    RelocateForm,
    RelocateSpecimensForm,
    SpecimenFieldsForm,
    SplitBatchForm,
    SplitPositionFormSet,
    StoreForm,
    StoreRowFormSet,
    ThawCorrectForm,
    TimedReasonForm,
    TransferForm,
    apply_errors,
    box_choices,
    catalogue,
    suggestion_text,
)
from .models import (
    CustodyEvent,
    Derivation,
    DisposalRequest,
    Hold,
    IdentifierKind,
    ImportCommit,
    QuantityEntry,
    QuantityUnit,
    Specimen,
    SpecimenContainerType,
    SpecimenIdentifier,
    SpecimenType,
    ThawEvent,
)
from .services import MANAGE_ROLES as MANAGE
from .services import OPERATE_ROLES as OPERATE
from .templatetags.specimens import amount

ACTION_METHODS = require_http_methods(["GET", "POST"])
FORM_TEMPLATE = "specimens/actions/form.html"
DERIVE_TEMPLATE = "specimens/actions/derive.html"


# --- shared ---------------------------------------------------------------------------------


def _specimen(pk):
    return get_object_or_404(
        Specimen.objects.select_related("unit", "custodian", "open_checkout__to_custodian"), pk=pk
    )


def _occupancy(specimen):
    return Occupancy.objects.select_related("position").get(pk=specimen.occupancy_id)


def _detail(specimen):
    return url("specimens:specimen-detail", args=[specimen.pk])


def _context(specimen, occupancy):
    """The compact block at the top of every action dialog (actions/_context.html).

    `checkout` is the open period in hand: a check-out, or the return that brought the specimen
    back (`returned`). A distributed specimen has neither a position nor a custodian.
    """
    checkout = specimen.open_checkout
    return {
        "specimen": specimen,
        "location": position_path(occupancy.position) if occupancy.position_id else None,
        "checkout": checkout,
        "returned": _returned(specimen),
        "holds": list(services.active_holds(specimen)),
    }


def _returned(specimen):
    """True while the open period in hand is a return from outside (not a check-out)."""
    checkout = specimen.open_checkout
    return checkout is not None and checkout.kind == CustodyEvent.Kind.RETURN


def _crumbs(specimen, title):
    return [
        ("Specimens", url("specimens:specimen-list")),
        (specimen.accession, _detail(specimen)),
        (title, None),
    ]


def _who(user):
    return user.get_full_name() or user.get_username() if user else ""


def _when(value):
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M") if value else ""


def _status(request, form, blocked, formset=None):
    if request.method != "POST":
        return 200
    if blocked:
        return 409
    if form.errors or (formset is not None and formset.total_error_count()):
        return 422
    return 200


def _page(
    request,
    form,
    *,
    title,
    submit,
    back_url,
    crumbs,
    specimen=None,
    occupancy=None,
    blocked="",
    notes=(),
    facts=(),
    destructive=False,
    template=FORM_TEMPLATE,
    extra=None,
):
    context = {
        "page_title": title,
        "form": form,
        "submit_label": submit,
        "back_url": back_url,
        "crumbs": crumbs,
        "blocked": blocked,
        "notes": notes,
        "facts": facts,
        "destructive": destructive,
        **(_context(specimen, occupancy) if specimen is not None else {}),
        **(extra or {}),
    }
    if isinstance(form, IntakeForm) and request.method == "POST":
        # Retrying a form that cannot show an original field or choice would silently
        # omit it. Row controls on a split also redraw an unbound form from the POST.
        if not form.compatible(request.POST):
            context["change_notice"] = form.version_error
        elif form.detail_selection_changed(request.POST):
            context["change_notice"] = (
                "A collection or processing choice changed. Nothing was saved. "
                "Reopen the form and check the current catalogue against the source."
            )
        if "change_notice" in context:
            return render(request, "specimens/actions/intake_changed.html", context, status=409)
    status = _status(request, form, blocked, (extra or {}).get("formset"))
    return render(request, template, context, status=status)


def _detail_revisions(data):
    revisions = {
        key: data[key].revision
        for key in ("collection_method", "additive", "processing_method")
        if data.get(key)
    }
    if "visit_revision" in data:
        revisions["visit_id"] = data["visit_revision"]
    return revisions


def _action(
    request,
    specimen,
    form_class,
    *,
    title,
    submit,
    run,
    success,
    blocked="",
    occupancy=True,
    form_kwargs=None,
    back_url=None,
    crumbs=None,
    done_url=None,
    notes=(),
    facts=(),
    destructive=False,
):
    """GET shows the form; POST validates, calls `run(cleaned_data)` and redirects on success."""
    occ = _occupancy(specimen)
    form = form_class(
        request.POST if request.method == "POST" else None,
        actor=request.user,
        specimen=specimen,
        occupancy=occ if occupancy else None,
        **(form_kwargs or {}),
    )
    if blocked:
        form.disable()
    elif request.method == "POST" and form.is_valid():
        try:
            result = run(form.cleaned_data)
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(request, success(result) if callable(success) else success)
            return redirect(done_url or _detail(specimen))
    return _page(
        request,
        form,
        title=title,
        submit=submit,
        back_url=back_url or _detail(specimen),
        crumbs=crumbs or _crumbs(specimen, title),
        specimen=specimen,
        occupancy=occ,
        blocked=blocked,
        notes=notes,
        facts=facts,
        destructive=destructive,
    )


def _revisions(data):
    return {
        "expected_revision": data["expected_revision"],
        "expected_occupancy_revision": data["expected_occupancy_revision"],
    }


def _position_id(data):
    position = data.get("position")
    return position.pk if position else None


def refusal(check, *args):
    """The message a services check raises for the current state, or "" when it passes.

    Reuses the service's own rule and wording for the courtesy `blocked` notice; the service
    repeats the check under lock when the form is submitted.
    """
    try:
        check(*args)
    except ValidationError as exc:
        return " ".join(exc.messages)
    return ""


def _disposed(specimen):
    return refusal(services.require_not_disposed, specimen)


def _away(specimen):
    """Physical steps need the material here: refused when disposed or distributed."""
    return refusal(services.require_in_custody, specimen)


def _use_hold(specimen, doing):
    """A use or all-use hold blocks check-out, splitting, use and hand-over."""
    return refusal(services.require_no_use_hold, specimen, doing)


def _disposal_hold(specimen):
    """A disposal or all-use hold blocks disposal; a use hold does not."""
    return refusal(services.require_no_disposal_hold, specimen)


def _not_in_hand(specimen, occupancy, doing):
    if specimen.open_checkout_id or (
        occupancy.position_id is None and services.never_stored(specimen)
    ):
        return ""
    if occupancy.position_id is None:
        return f"Specimen {specimen.accession} is not in hand. It must be checked out first."
    return f"Specimen {specimen.accession} is in storage. Record a check-out before it is {doing}."


def _first(*reasons):
    return next((reason for reason in reasons if reason), "")


# --- registration ---------------------------------------------------------------------------


@staff_role_required(*OPERATE)
@ACTION_METHODS
def register(request):
    title = "Register specimen"
    form = RegisterForm(request.POST if request.method == "POST" else None, actor=request.user)
    # The incoming shipment's record opens this form with the shipment already named.
    if request.method == "GET" and arrivals.FIELD in form.fields:
        named = request.GET.get(arrivals.FIELD, "")
        if named in dict(form.fields[arrivals.FIELD].choices):
            form.initial[arrivals.FIELD] = named
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        registration = services.Registration(
            specimen_type_id=data["specimen_type"].pk,
            container_type_id=data["container_type"].pk,
            quantity=data["quantity"],
            supplied_text=data["quantity"],
            unit_id=data["unit"].pk,
            collected_at=data["collected_at"],
            processing_started_at=data.get("processing_started_at"),
            processing_completed_at=data.get("processing_completed_at"),
            collection_method_id=getattr(data["collection_method"], "pk", None),
            additive_id=getattr(data["additive"], "pk", None),
            processing_method_id=getattr(data["processing_method"], "pk", None),
            detail_revisions=_detail_revisions(data),
            procedure_reference=data["procedure_reference"],
            visit_label=data["visit_label"],
            visit_id=data.get("visit_id"),
            participant_id=data["participant"].pk if data.get("participant") else None,
            collection_id=data["collection"].pk if data.get("collection") else None,
            baseline_thaws=data.get("baseline_thaws"),
            custodian_id=data["custodian"].pk,
            position_id=_position_id(data),
            identifiers=data["identifiers"],
            field_values=data["field_values"],
        )
        try:
            specimen = services.register_specimen(
                actor=request.user,
                data=registration,
                occurred_at=data["occurred_at"],
                reason=data["reason"],
                incoming_shipment_id=data.get(arrivals.FIELD) or None,
            )
        except ValidationError as exc:
            apply_errors(form, exc)
        else:
            messages.success(request, f"Registered {specimen.accession}.")
            return redirect(_detail(specimen))
    list_url = url("specimens:specimen-list")
    return _page(
        request,
        form,
        title=title,
        submit=title,
        back_url=list_url,
        crumbs=[("Specimens", list_url), (title, None)],
        notes=(
            "The system assigns the specimen identifier. It carries no location, participant "
            "or study meaning.",
        ),
    )


# --- placement and custody ------------------------------------------------------------------


def placement_refusal(specimen, occupancy):
    """Why Place in storage (and so Store specimens in a box) refuses this specimen now, or "".

    The courtesy reason for a disabled form or row; place_specimen repeats the rules under lock.
    """
    return _first(
        _away(specimen),
        specimen.open_checkout_id
        and (
            "This specimen is in hand after its return. Record a check-in to store it."
            if _returned(specimen)
            else "This specimen is checked out. Record a check-in to return it to storage."
        ),
        occupancy.position_id
        and "This specimen is already in storage. Use Relocate specimen to move it.",
        specimen.status != Specimen.Status.AVAILABLE
        and "Only material with an amount on hand is placed.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def place(request, pk):
    specimen = _specimen(pk)
    blocked = placement_refusal(specimen, _occupancy(specimen))
    return _action(
        request,
        specimen,
        PlaceForm,
        title="Place in storage",
        submit="Place in storage",
        blocked=blocked,
        run=lambda d: services.place_specimen(
            actor=request.user,
            specimen_id=specimen.pk,
            position_id=_position_id(d),
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            **_revisions(d),
        ),
        success=f"Placed {specimen.accession} in storage.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def relocate(request, pk):
    specimen = _specimen(pk)
    blocked = relocation_refusal(specimen, _occupancy(specimen))
    return _action(
        request,
        specimen,
        RelocateForm,
        title="Relocate specimen",
        submit="Relocate specimen",
        blocked=blocked,
        run=lambda d: services.relocate_specimen(
            actor=request.user,
            specimen_id=specimen.pk,
            position_id=_position_id(d),
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            corrects_id=d.get("corrects") or None,
            **_revisions(d),
        ),
        success=f"Relocated {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def check_out(request, pk):
    specimen = _specimen(pk)
    occupancy = _occupancy(specimen)
    blocked = services.checkout_refusal(specimen, occupancy)
    return _action(
        request,
        specimen,
        CheckOutForm,
        title="Record check-out",
        submit="Record check-out",
        blocked=blocked,
        notes=("Checking out frees the position and starts the time-out-of-storage clock.",),
        run=lambda d: services.check_out(
            actor=request.user,
            specimen_id=specimen.pk,
            recipient_id=d["recipient"].pk,
            destination=d["destination"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            **_revisions(d),
        ),
        success=f"Recorded check-out of {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def check_in(request, pk):
    specimen = _specimen(pk)
    blocked = checkin_refusal(specimen, _occupancy(specimen))
    notes = ()
    if _returned(specimen):
        source = specimen.open_checkout.destination
        notes = (
            "This stores the specimen returned to the repository"
            + (f" from {source}" if source else "")
            + ". Time since its return counts as time out of storage; thaws reported for the "
            "time away are already recorded.",
        )
    return _action(
        request,
        specimen,
        CheckInForm,
        title="Record check-in",
        submit="Record check-in",
        blocked=blocked,
        notes=notes,
        run=lambda d: services.check_in(
            actor=request.user,
            specimen_id=specimen.pk,
            position_id=_position_id(d),
            recipient_id=d["recipient"].pk,
            thaw_observed=d["thaw_observed"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            **_revisions(d),
        ),
        success=f"Recorded check-in of {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def transfer(request, pk):
    specimen = _specimen(pk)
    blocked = _first(_away(specimen), _use_hold(specimen, "handed over for use"))
    return _action(
        request,
        specimen,
        TransferForm,
        title="Record custody transfer",
        submit="Record custody transfer",
        blocked=blocked,
        notes=("The specimen stays where it is; only the person responsible for it changes.",),
        run=lambda d: services.transfer_custody(
            actor=request.user,
            specimen_id=specimen.pk,
            recipient_id=d["recipient"].pk,
            destination=d["destination"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            **_revisions(d),
        ),
        success=f"Recorded custody transfer of {specimen.accession}.",
    )


# --- quantity -------------------------------------------------------------------------------


@staff_role_required(*OPERATE)
@ACTION_METHODS
def consume(request, pk):
    specimen = _specimen(pk)
    occupancy = _occupancy(specimen)
    blocked = _first(
        _away(specimen),
        specimen.status != Specimen.Status.AVAILABLE
        and f"Specimen {specimen.accession} has nothing left on hand.",
        _use_hold(specimen, "used"),
        _not_in_hand(specimen, occupancy, "used"),
    )
    return _action(
        request,
        specimen,
        ConsumeForm,
        title="Record consumption",
        submit="Record consumption",
        blocked=blocked,
        occupancy=False,
        run=lambda d: services.consume_quantity(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            quantity=d["quantity"],
            supplied_text=d["quantity"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
        ),
        success=f"Recorded consumption from {specimen.accession}.",
    )


@staff_role_required(*MANAGE)
@ACTION_METHODS
def adjust(request, pk):
    specimen = _specimen(pk)
    return _action(
        request,
        specimen,
        AdjustForm,
        title="Adjust amount",
        submit="Adjust amount",
        blocked=_away(specimen),
        occupancy=False,
        notes=("A measured correction of the amount on hand. The earlier entries stay.",),
        run=lambda d: services.adjust_quantity(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            delta=d["delta"],
            supplied_text=d["delta"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
        ),
        success=f"Adjusted the amount of {specimen.accession}.",
    )


@staff_role_required(*MANAGE)
@ACTION_METHODS
def reverse(request, pk):
    entry = get_object_or_404(QuantityEntry.objects.select_related("actor", "unit"), pk=pk)
    specimen = _specimen(entry.specimen_id)
    blocked = _first(
        _away(specimen),
        entry.kind not in (QuantityEntry.Kind.CONSUME, QuantityEntry.Kind.ADJUST)
        and "Only a consumed or adjusted amount can be reversed.",
        QuantityEntry.objects.filter(reverses=entry).exists()
        and "This entry was already reversed.",
    )
    return _action(
        request,
        specimen,
        ReasonForm,
        title="Reverse entry",
        submit="Reverse entry",
        blocked=blocked,
        occupancy=False,
        facts=(
            ("Entry", entry.get_kind_display()),
            ("Change", amount(entry.delta, entry.unit)),
            ("Recorded", f"{_when(entry.occurred_at)} by {_who(entry.actor)}"),
            ("Reason", entry.reason),
        ),
        notes=("The reversal is a new entry at the current time; the original stays.",),
        run=lambda d: services.reverse_quantity(
            actor=request.user,
            entry_id=entry.pk,
            expected_revision=d["expected_revision"],
            reason=d["reason"],
        ),
        success=f"Reversed an entry of {specimen.accession}.",
    )


# --- holds and thaw -------------------------------------------------------------------------


@staff_role_required(*OPERATE)
@ACTION_METHODS
def hold_add(request, pk):
    specimen = _specimen(pk)
    return _action(
        request,
        specimen,
        HoldForm,
        title="Place hold",
        submit="Place hold",
        blocked=_disposed(specimen),
        occupancy=False,
        run=lambda d: services.place_hold(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            scope=d["scope"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
        ),
        success=f"Placed a hold on {specimen.accession}.",
    )


@staff_role_required(*MANAGE)
@ACTION_METHODS
def hold_release(request, pk):
    hold = get_object_or_404(Hold.objects.select_related("actor"), pk=pk)
    specimen = _specimen(hold.specimen_id)
    released = hasattr(hold, "release")
    blocked = _first(
        released and "This hold was already released.",
        hold.reference
        and f"This hold belongs to “{hold.reference}” and is released through that workflow.",
    )
    return _action(
        request,
        specimen,
        TimedReasonForm,
        title="Release hold",
        submit="Release hold",
        blocked=blocked,
        occupancy=False,
        facts=(
            ("Hold", hold.get_scope_display()),
            *((("For", hold.reference),) if hold.reference else ()),
            ("Placed", f"{_when(hold.occurred_at)} by {_who(hold.actor)}"),
            ("Reason", hold.reason),
        ),
        run=lambda d: services.release_hold(
            actor=request.user,
            hold_id=hold.pk,
            expected_revision=d["expected_revision"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
        ),
        success=f"Released a hold on {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def record_fields(request, pk):
    specimen = _specimen(pk)
    return _action(
        request,
        specimen,
        SpecimenFieldsForm,
        title="Record fields",
        submit="Record fields",
        occupancy=False,
        blocked=_away(specimen),
        notes=("Fill in missing specimen fields. A manager can correct a recorded value.",),
        run=lambda d: services.record_specimen_fields(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            field_values=d["field_values"],
        ),
        success=f"Recorded fields for {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def identifier_add(request, pk):
    specimen = _specimen(pk)
    no_kinds = (
        ""
        if IdentifierKind.objects.filter(is_active=True).exists()
        else "No identifier kinds are defined yet. A repository manager adds them under "
        "Specimen catalogues, Identifier kinds."
    )
    return _action(
        request,
        specimen,
        IdentifierForm,
        title="Add identifier",
        submit="Add identifier",
        blocked=_first(_disposed(specimen), no_kinds),
        occupancy=False,
        notes=(
            "For a barcode already on the container or the sender's own number, so the "
            "specimen can be found by it. The specimen ID stays its identifier on labels, pick "
            "lists and manifests.",
        ),
        run=lambda d: services.add_identifier(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            kind_id=d["kind"].pk,
            value=d["value"],
        ),
        success=lambda identifier: (
            f"Added {identifier.kind.name} {identifier.value} to {specimen.accession}."
        ),
    )


@staff_role_required(*MANAGE)
@ACTION_METHODS
def identifier_end(request, pk):
    identifier = get_object_or_404(
        SpecimenIdentifier.objects.select_related("kind", "recorded_by"), pk=pk
    )
    specimen = _specimen(identifier.specimen_id)
    return _action(
        request,
        specimen,
        ReasonForm,
        title="End identifier",
        submit="End identifier",
        blocked="This identifier was already ended." if identifier.ended_id else "",
        occupancy=False,
        notes=(
            "The identifier stays in the record's history but is no longer found by the top "
            "bar or the Specimens search. Its value can then be given to another specimen.",
        ),
        facts=(
            ("Kind", f"{identifier.kind.name} {identifier.kind.code}"),
            ("Identifier", identifier.value),
            ("Added", f"{_when(identifier.recorded_at)} by {_who(identifier.recorded_by)}"),
        ),
        run=lambda d: services.end_identifier(
            actor=request.user,
            identifier_id=identifier.pk,
            expected_revision=d["expected_revision"],
            reason=d["reason"],
        ),
        success=f"Ended {identifier.kind.name} {identifier.value} on {specimen.accession}.",
    )


@staff_role_required(*OPERATE)
@ACTION_METHODS
def thaw_record(request, pk):
    specimen = _specimen(pk)
    return _action(
        request,
        specimen,
        TimedReasonForm,
        title="Record observed thaw",
        submit="Record observed thaw",
        blocked=_away(specimen),
        occupancy=False,
        notes=(
            "Record only a thaw episode that was observed and not already recorded at a "
            "check-in. Leaving storage is not a thaw.",
        ),
        run=lambda d: services.record_thaw(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            occurred_at=d["occurred_at"],
            reason=d["reason"],
        ),
        success=f"Recorded an observed thaw of {specimen.accession}.",
    )


def _root(event):
    while event.corrects_id:
        event = event.corrects
    return event


@staff_role_required(*MANAGE)
@ACTION_METHODS
def thaw_correct(request, pk):
    event = get_object_or_404(ThawEvent.objects.select_related("actor"), pk=pk)
    specimen = _specimen(event.specimen_id)
    root = _root(event)
    baseline = root.kind == ThawEvent.Kind.BASELINE
    external = root.kind == ThawEvent.Kind.EXTERNAL
    current = event.count
    return _action(
        request,
        specimen,
        ThawCorrectForm,
        title="Correct thaw record",
        submit="Correct thaw record",
        blocked=ThawEvent.objects.filter(corrects=event).exists()
        and "This record was already corrected. Correct the latest version.",
        occupancy=False,
        form_kwargs={"baseline": baseline, "current": current, "external": external},
        facts=(
            ("Record", root.get_kind_display()),
            ("Count", "Unknown" if current is None else str(current)),
            ("Recorded", f"{_when(event.occurred_at)} by {_who(event.actor)}"),
            ("Reason", event.reason),
        ),
        notes=("The correction is added to the history; the earlier record stays.",),
        run=lambda d: services.correct_thaw(
            actor=request.user,
            event_id=event.pk,
            expected_revision=d["expected_revision"],
            count=d["count"],
            reason=d["reason"],
        ),
        success=f"Corrected a thaw record of {specimen.accession}.",
    )


@staff_role_required(*MANAGE)
@ACTION_METHODS
def custody_correct(request, pk):
    event = get_object_or_404(
        CustodyEvent.objects.select_related("from_custodian", "to_custodian", "move_event"),
        pk=pk,
    )
    specimen = _specimen(event.specimen_id)
    root_kind = _root(event).kind
    location = ""
    if event.move_event_id:
        move = event.move_event
        location = move.to_path.get("display") or move.from_path.get("display") or ""
    form_holder = {}

    def run(data):
        values = form_holder["form"].changes()
        if not values:
            raise ValidationError("Nothing to correct: the values are unchanged.")
        return services.correct_custody(
            actor=request.user,
            event_id=event.pk,
            expected_revision=data["expected_revision"],
            values=values,
            reason=data["reason"],
        )

    class BoundCustodyForm(CustodyCorrectForm):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, event=event, root_kind=root_kind, **kwargs)
            form_holder["form"] = self

    return _action(
        request,
        specimen,
        BoundCustodyForm,
        title="Correct custody event",
        submit="Correct custody event",
        blocked=CustodyEvent.objects.filter(corrects=event).exists()
        and "This event was already corrected. Correct the latest version.",
        occupancy=False,
        facts=(
            ("Event", event.get_kind_display()),
            ("Occurred", format_recorded_time(event.occurred_at, timezone.get_default_timezone())),
            *((("Location", location),) if location else ()),
        ),
        notes=(
            "Only the destination and the people can be corrected. Times, kinds and locations "
            "cannot: a wrong movement is corrected with Relocate specimen.",
            *_custody_limits(root_kind),
        ),
        run=run,
        success=f"Corrected a custody event of {specimen.accession}.",
    )


def _custody_limits(kind):
    if kind == CustodyEvent.Kind.DISPATCH:
        return (
            "A dispatch has no staff recipient: the material left the repository. Correct who "
            "handed it over or where it was sent.",
        )
    if kind == CustodyEvent.Kind.RETURN:
        return (
            "A return comes from outside the repository, so it has no staff member handing it "
            "over. Correct who received it or where it came back from.",
        )
    return ()


@staff_role_required(*MANAGE)
@ACTION_METHODS
def correct(request, pk):
    specimen = _specimen(pk)
    form_holder = {}

    class BoundCorrectForm(CorrectForm):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            form_holder["form"] = self

    def run(data):
        names = form_holder["form"].changes()
        if not names and not data["field_values"]:
            raise ValidationError("Nothing to correct: the values are unchanged.")
        values = services.CorrectionValues(
            field_values=data["field_values"],
            fields=frozenset(names),
            detail_revisions=_detail_revisions(data),
            **{
                (f"{n}_id" if n in services.CATALOGUES else n): (
                    getattr(data[n], "pk", None) if n in services.CATALOGUES else data[n]
                )
                for n in names
            },
        )
        return services.correct_specimen(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=data["expected_revision"],
            values=values,
            reason=data["reason"],
        )

    notes = ["Only the fields you change are corrected. The earlier values stay in the history."]
    if specimen.is_disposed:
        notes.insert(
            0,
            f"Specimen {specimen.accession} was disposed, so its record is not changed: "
            "the correction is kept as an annotation in its history.",
        )
    return _action(
        request,
        specimen,
        BoundCorrectForm,
        title="Correct specimen",
        submit="Correct specimen",
        occupancy=False,
        notes=notes,
        run=run,
        success=(
            f"Annotated {specimen.accession}."
            if specimen.is_disposed
            else f"Corrected {specimen.accession}."
        ),
    )


# --- disposal -------------------------------------------------------------------------------


def _open_request(specimen, occupancy):
    for item in DisposalRequest.objects.filter(specimen=specimen).select_related(
        "decision", "execution"
    ):
        if services.request_state(item, specimen, occupancy) in ("pending", "approved"):
            return item
    return None


@staff_role_required(*OPERATE)
@ACTION_METHODS
def disposal_request(request, pk):
    specimen = _specimen(pk)
    occupancy = _occupancy(specimen)
    blocked = _first(
        _away(specimen),
        _disposal_hold(specimen),
        _open_request(specimen, occupancy) is not None
        and "This specimen already has an open disposal request. Decide or cancel it first.",
    )
    return _action(
        request,
        specimen,
        DisposalRequestForm,
        title="Request disposal",
        submit="Request disposal",
        blocked=blocked,
        occupancy=False,
        notes=(
            "Another person with disposal approval must approve the request before the "
            "disposal can be recorded.",
        ),
        run=lambda d: services.request_disposal(
            actor=request.user,
            specimen_id=specimen.pk,
            expected_revision=d["expected_revision"],
            method=d["method"],
            destination=d["destination"],
            category_id=d["category"][0],
            category_revision=d["category"][1],
            reason=d["reason"],
        ),
        success=f"Requested disposal of {specimen.accession}.",
    )


def _disposal(pk):
    return get_object_or_404(
        DisposalRequest.objects.select_related(
            "requested_by", "decision__actor", "execution", "specimen"
        ),
        pk=pk,
    )


def _disposal_crumbs(item, title):
    return [
        ("Disposal requests", url("specimens:disposal-list")),
        (f"Disposal request for {item.specimen.accession}", _disposal_url(item)),
        (title, None),
    ]


def _disposal_url(item):
    return url("specimens:disposal-detail", args=[item.pk])


def _request_facts(item):
    facts = [
        ("Method", item.method),
        ("Destination", item.destination),
        ("Requested", f"{_when(item.recorded_at)} by {_who(item.requested_by)}"),
        ("Reason category", item.category_label or "None"),
        ("Reason", item.reason),
    ]
    decision = getattr(item, "decision", None)
    if decision is not None:
        facts.append(
            (
                decision.get_decision_display(),
                f"{_when(decision.recorded_at)} by {_who(decision.actor)}",
            )
        )
    return facts


REQUESTER_SENTENCE = "You requested this. Another person with disposal approval must approve it."
STATE_REASONS = {
    "approved": "This request was already approved. Record the disposal instead.",
    "stale": "The specimen changed after this request was made, so the request is out of "
    "date. Ask for a new disposal request.",
    "rejected": "This request was already rejected.",
    "cancelled": "This request was already cancelled.",
    "executed": "This disposal was already recorded.",
}


@staff_role_required(*OPERATE)
@ACTION_METHODS
def disposal_decide(request, pk):
    item = _disposal(pk)
    specimen = _specimen(item.specimen_id)
    occupancy = _occupancy(specimen)
    user = request.user
    is_requester = item.requested_by_id == user.pk
    approver = can_approve_disposal(user)
    options = []
    if approver and not is_requester:
        options += ["approve", "reject"]
    if is_requester or has_role(user, *MANAGE):
        options.append("cancel")
    fixed = request.GET.get("decision") or request.POST.get("decision")
    fixed = fixed if fixed in DECISION_LABELS else None
    if fixed in ("approve", "reject") and not approver and not is_requester:
        return _forbidden()
    if fixed == "cancel" and "cancel" not in options:
        return _forbidden()
    if not options and not is_requester:
        return _forbidden()
    state = services.request_state(item, specimen, occupancy)
    decided = getattr(item, "decision", None) is not None
    # Approval needs the material here and no disposal or all-use hold; reject/cancel stay open.
    no_approval = _first(_away(specimen), _disposal_hold(specimen))
    if no_approval and fixed is None and "approve" in options and len(options) > 1:
        options.remove("approve")
    if fixed in ("approve", "reject") and is_requester:
        blocked = REQUESTER_SENTENCE
    elif decided:
        blocked = STATE_REASONS["approved" if state == "stale" else state]
    elif state == "stale" and fixed == "approve":
        blocked = STATE_REASONS[
            "stale"
        ]  # an out-of-date request can still be rejected or cancelled
    elif fixed == "approve" and no_approval:
        blocked = no_approval
    else:
        blocked = ""
    title = DECISION_LABELS[fixed] if fixed else "Decide disposal request"
    submit = title if fixed else "Record decision"
    return _action(
        request,
        specimen,
        DecideForm,
        title=title,
        submit=submit,
        blocked=blocked,
        occupancy=False,
        destructive=fixed in ("reject", "cancel"),
        form_kwargs={"options": options or [fixed], "fixed": fixed},
        back_url=_disposal_url(item),
        crumbs=_disposal_crumbs(item, title),
        done_url=_disposal_url(item),
        facts=_request_facts(item),
        run=lambda d: services.decide_disposal(
            actor=user,
            request_id=item.pk,
            expected_revision=d["expected_revision"],
            decision=d["decision"],
            reason=d["reason"],
        ),
        success=lambda row: f"{row.get_decision_display()} the disposal of {specimen.accession}.",
    )


def _forbidden():
    raise PermissionDenied("Your role does not permit this decision.")


@staff_role_required(*OPERATE)
@ACTION_METHODS
def disposal_execute(request, pk):
    item = _disposal(pk)
    specimen = _specimen(item.specimen_id)
    occupancy = _occupancy(specimen)
    state = services.request_state(item, specimen, occupancy)
    blocked = ""
    if state != "approved":
        blocked = {
            "pending": "This request is still awaiting approval by another person with "
            "disposal approval.",
        }.get(state) or STATE_REASONS.get(state, "")
        if state == "stale" and getattr(item, "decision", None) is not None:
            blocked = (
                "The specimen changed after the approval, so the approval is out of date. "
                "Ask for a new disposal request."
            )
    else:
        blocked = _first(_away(specimen), _disposal_hold(specimen))
    title = "Record disposal"
    return _action(
        request,
        specimen,
        TimedReasonForm,
        title=title,
        submit=title,
        blocked=blocked,
        back_url=_disposal_url(item),
        crumbs=_disposal_crumbs(item, title),
        done_url=_disposal_url(item),
        facts=_request_facts(item),
        notes=(
            "Recording the disposal frees the position, debits the remaining amount and keeps "
            "the full history. The approved method and destination cannot be changed here.",
        ),
        run=lambda d: services.execute_disposal(
            actor=request.user,
            request_id=item.pk,
            occurred_at=d["occurred_at"],
            reason=d["reason"],
            **_revisions(d),
        ),
        success=f"Recorded disposal of {specimen.accession}.",
    )


# --- derivation entry grid ------------------------------------------------------------------

PRESET_ROWS = 2


def _row_initial(specimen):
    return {
        "specimen_type": str(specimen.specimen_type_id),
        "container_type": str(specimen.container_type_id),
        "unit": str(specimen.unit_id),
    }


def _posted_rows(data, prefix="children"):
    try:
        total = int(data.get(f"{prefix}-TOTAL_FORMS", 0))
    except ValueError:
        total = 0
    total = max(0, min(total, services.MAX_CHILDREN))
    return [
        {name: data.get(f"{prefix}-{i}-{name}", "") for name in CHILD_FIELDS} for i in range(total)
    ]


def _apply_derive_errors(form, formset, exc):
    """children-<i> errors go under row i; an occupied position goes on that row's position."""
    if not hasattr(exc, "error_dict"):
        apply_errors(form, exc)
        return
    rest = {}
    for name, errors in exc.error_dict.items():
        index = name.removeprefix("children-")
        if name.startswith("children-") and index.isdigit() and int(index) < len(formset.forms):
            for error in errors:
                formset.forms[int(index)].add_error(None, error)
        elif name == "position_id":
            for error in errors:
                row = _row_for_position(formset, " ".join(error.messages))
                if row is not None:
                    row.add_error("position_label", error)
                else:
                    form.add_error(None, error)
        else:
            rest[name] = errors
    if rest:
        apply_errors(form, ValidationError(rest))


def _row_for_position(formset, message):
    for row in formset.forms:
        position = row.cleaned_data.get("position") if hasattr(row, "cleaned_data") else None
        if position is not None and f"{position.box.code} {position.label}" in message:
            return row
    return None


@staff_role_required(*OPERATE)
@ACTION_METHODS
def derive(request, pk):
    specimen = _specimen(pk)
    occupancy = _occupancy(specimen)
    title = "Make aliquots or derivatives"
    blocked = refusal(services.require_split_parent, specimen, occupancy)
    choices = box_choices()
    catalogues = {
        "specimen_type": catalogue(SpecimenType),
        "container_type": catalogue(SpecimenContainerType),
        "unit": catalogue(QuantityUnit),
        "identifier_kinds": {
            f"{kind.pk}:{kind.revision}": kind for kind in catalogue(IdentifierKind)
        },
    }
    row_kwargs = {"actor": request.user, "choices": choices, "catalogues": catalogues}
    post = request.POST if request.method == "POST" else None
    adding = post is not None and "add_row" in post
    removing = post.get("remove_row") if post is not None else None
    if post is not None and (adding or removing is not None) and DeriveForm.compatible(post):
        # Add or remove a row without JavaScript: re-render the grid, call nothing.
        rows = _posted_rows(post)
        if adding and len(rows) < services.MAX_CHILDREN:
            rows.append(_row_initial(specimen))
        if removing is not None and removing.isdigit() and len(rows) > 1:
            index = int(removing)
            if index < len(rows):
                rows.pop(index)
        top = {k: v for k, v in post.items() if not k.startswith("children-")}
        top.pop("csrfmiddlewaretoken", None)
        form = DeriveForm(actor=request.user, specimen=specimen, occupancy=occupancy, initial=top)
        formset = ChildFormSet(prefix="children", initial=rows, form_kwargs=row_kwargs)
        post = None
    else:
        form = DeriveForm(post, actor=request.user, specimen=specimen, occupancy=occupancy)
        formset = ChildFormSet(
            post,
            prefix="children",
            initial=None if post is not None else [_row_initial(specimen)] * PRESET_ROWS,
            form_kwargs=row_kwargs,
        )
    if blocked:
        form.disable()
        for row in formset.forms:
            for field in row.fields.values():
                field.disabled = True
    elif post is not None and form.is_valid() & formset.is_valid():
        data = form.cleaned_data
        children = tuple(
            services.ChildSpec(
                specimen_type_id=row["specimen_type"].pk,
                container_type_id=row["container_type"].pk,
                quantity=row["quantity"],
                supplied_text=row["quantity"],
                unit_id=row["unit"].pk,
                position_id=row["position"].pk if row.get("position") else None,
                identifier=row.get("identifier"),
            )
            for row in formset.cleaned_data
        )
        try:
            created = services.derive_specimens(
                actor=request.user,
                parent_id=specimen.pk,
                kind=data["kind"],
                consumed=data["consumed"],
                children=children,
                procedure=data["procedure"],
                processing_method_id=getattr(data["processing_method"], "pk", None),
                processing_method_revision=getattr(data["processing_method"], "revision", None),
                occurred_at=data["occurred_at"],
                reason=data["reason"],
                **_revisions(data),
            )
        except ValidationError as exc:
            _apply_derive_errors(form, formset, exc)
        else:
            made = ", ".join(child.accession for child in created)
            messages.success(request, f"Made {made} from {specimen.accession}.")
            return redirect(_detail(specimen))
    return _page(
        request,
        form,
        title=title,
        submit="Record split",
        back_url=_detail(specimen),
        crumbs=_crumbs(specimen, title),
        specimen=specimen,
        occupancy=occupancy,
        blocked=blocked,
        template=DERIVE_TEMPLATE,
        extra={
            "formset": formset,
            "suggestions": suggestion_text(request.user),
            "max_rows": services.MAX_CHILDREN,
            "aliquot": Derivation.Kind.ALIQUOT,
        },
    )


# --- several specimens into one box: store, check in, relocate (8.1) -------------------------

STORE_TITLE = "Store specimens in a box"
CHECKIN_TITLE = "Check in specimens to a box"
RELOCATE_TITLE = "Relocate specimens to a box"
INTO_BOX_TEMPLATE = "specimens/actions/into_box.html"
UNSTORED_QUERY = "?status=available&placed=no&checked_out=no"  # the dashboard's queue


@dataclass(frozen=True)
class IntoBox:
    """What differs between the three batches into one box; the flow (`_into_box`) is shared."""

    title: str
    submit: str
    form: type
    formset: type
    refusal: object  # (specimen, occupancy) -> why the single action refuses it now, or ""
    verb: str  # "store", "check in", "relocate"
    done: str  # past tense for "Nothing was …"
    note: str  # under the title: what one save records
    back_query: str  # the register filter to return to from a register selection
    run: object  # (request, box, rows, cleaned) -> the saved specimens; rows are dicts
    success: object  # (count, box, cleaned) -> the success message
    sources: bool = False  # Store also opens from a committed import or a split
    show_location: bool = False  # Relocate shows where each specimen is now


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def _batch_source(request, kind):
    """(ids, source, back URL, note) for the selection the form was opened with.

    From a committed import (`?import=<id>`, Store only): its specimens waiting to be stored
    (available, no position, not checked out), in commit order; from a split (`?parent=<id>`,
    Store only): the parent's aliquots and derivatives waiting to be stored; otherwise the `id`
    values ticked on the Specimens register. The import and split selections are capped at
    MAX_BATCH; the register sends at most one page.
    """
    data = request.POST if request.method == "POST" else request.GET
    register = (data.getlist("id"), "", url("specimens:specimen-list") + kind.back_query, "")
    if not kind.sources:
        return register
    source = (data.get("source") or "").strip()
    source_kind, _, value = source.partition(":")
    if request.method == "GET":
        if "import" in data:
            source_kind, value = "import", data.get("import")
        elif "parent" in data:
            source_kind, value = "parent", data.get("parent")
    pk = _uuid(value)
    # Waiting to be stored, as the dashboard queue counts them: available, no position, in hand.
    unplaced = Specimen.objects.filter(
        occupancy__position__isnull=True,
        status=Specimen.Status.AVAILABLE,
        open_checkout__isnull=True,
    )
    if source_kind == "import" and pk:
        commit = get_object_or_404(ImportCommit, batch_id=pk)
        back = url("specimens:import-detail", args=[pk])
        waiting = set(
            map(str, unplaced.filter(pk__in=commit.specimen_ids).values_list("pk", flat=True))
        )
        ids = [i for i in commit.specimen_ids if i in waiting]
    elif source_kind == "parent" and pk:
        parent = get_object_or_404(Specimen, pk=pk)
        back = _detail(parent)
        children = unplaced.filter(parent=parent).order_by("accession")
        ids = [str(i) for i in children.values_list("pk", flat=True)]
    else:
        return register
    source = f"{source_kind}:{pk}"
    if request.method == "POST":
        return data.getlist("id"), source, back, ""
    note = ""
    if len(ids) > services.MAX_BATCH:
        note = (
            f"The first {services.MAX_BATCH} of {len(ids)} specimens without a position are "
            "selected. Store the rest after saving this batch."
        )
        ids = ids[: services.MAX_BATCH]
    return ids, source, back, note


def _batch_specimens(ids):
    """The selected specimens in selection order (repeats once), and whether an id was unknown."""
    keys = list(dict.fromkeys(_uuid(value) for value in ids))
    if None in keys:
        return [], True
    found = Specimen.objects.select_related(
        "specimen_type", "unit", "occupancy__position", "open_checkout"
    ).in_bulk(keys)
    return [found[k] for k in keys if k in found], len(found) != len(keys)


SPLIT_TITLE = "Split specimens"
SPLIT_SELECTION = "specimens.split.selection"
SPLIT_REVIEW = "specimens.split.review"
SPLIT_RECIPE_FIELDS = (
    "kind",
    "count",
    "container_type",
    "quantity",
    "procedure",
    "specimen_type",
    "unit",
    "consumed",
    "processing_method",
    "box",
)


def _split_selection(request):
    if request.method == "POST":
        token = request.POST.get("selection", "")
        try:
            revisions = signing.loads(token, salt=SPLIT_SELECTION)
        except signing.BadSignature:
            return [], {}, "", "Open the split again from the Specimens register."
        specimens, unknown = _batch_specimens(revisions)
    else:
        ids = request.GET.getlist("id")
        if not 1 <= len(ids) <= services.MAX_SPLIT_PARENTS:
            return [], {}, "", f"Select from 1 to {services.MAX_SPLIT_PARENTS} specimens."
        specimens, unknown = _batch_specimens(ids)
        revisions = {
            str(parent.pk): [
                parent.revision,
                parent.occupancy.revision,
                not refusal(services.require_split_parent, parent, parent.occupancy),
            ]
            for parent in specimens
        }
        token = signing.dumps(revisions, salt=SPLIT_SELECTION, compress=True)
    if unknown:
        return [], {}, "", "The selection includes an unknown specimen. Select the rows again."
    blocked = (
        "" if any(row[2] for row in revisions.values()) else "No selected specimen can be split."
    )
    return specimens, revisions, token, blocked


def _split_recipe(data):
    return services.SplitRecipe(
        kind=data["kind"],
        count=data["count"],
        container_type_id=data["container_type"].pk,
        quantity=data["quantity"],
        procedure=data["procedure"],
        consumed=data["consumed"],
        unit_id=getattr(data["unit"], "pk", None),
        specimen_type_id=getattr(data["specimen_type"], "pk", None),
        processing_method_id=getattr(data["processing_method"], "pk", None),
        processing_method_revision=getattr(data["processing_method"], "revision", None),
    )


def _split_review(form, parents, count, actor):
    box = form.cleaned_data["box"]
    if not box:
        return None, None
    try:
        proposal = fill_proposal(actor=actor, box_id=box.pk, limit=len(parents) * count)
    except Box.DoesNotExist:
        form.add_error("box", "Choose an active box.")
        return None, None
    labels = [p.label for p in proposal.positions]
    rows = [
        {"position_label": labels[index] if index < len(labels) else ""}
        for index in range(len(parents) * count)
    ]
    return SplitPositionFormSet(prefix="positions", initial=rows), proposal


def _split_positions(form, formset, box, total):
    if not box:
        return [None] * total
    if len(formset.forms) != total or formset.initial_form_count() != total:
        form.add_error(None, "The position rows changed. Review splits again.")
        return None
    if not formset.is_valid():
        return None
    found = {p.label.upper(): p.pk for p in Position.objects.filter(box=box)}
    positions, seen = [], set()
    for row in formset.forms:
        label = row.cleaned_data["position_label"]
        position = found.get(label.upper())
        if label and position is None:
            row.add_error("position_label", f"{box.code} has no position {label}.")
        elif position in seen:
            row.add_error("position_label", "Choose a different position for this child.")
        elif position:
            seen.add(position)
        positions.append(position)
    return positions if formset.is_valid() else None


@staff_role_required(*OPERATE)
@ACTION_METHODS
def split_specimens(request):
    specimens, revisions, token, blocked = _split_selection(request)
    eligible = [
        (str(parent.pk), parent.accession) for parent in specimens if revisions[str(parent.pk)][2]
    ]
    post = request.POST.copy() if request.method == "POST" else None
    form = SplitBatchForm(
        post,
        actor=request.user,
        parent_choices=eligible,
        initial={"selection": token, "parents": [pk for pk, _ in eligible]},
    )
    chosen = form["parents"].value() or []
    entries = {
        str(parent.pk): {
            "parent": parent,
            "selected": str(parent.pk) in chosen,
            "disabled": not revisions[str(parent.pk)][2],
            "refusal": refusal(services.require_split_parent, parent, parent.occupancy)
            or (
                "" if revisions[str(parent.pk)][2] else "Reopen the split to include this specimen."
            ),
        }
        for parent in specimens
    }
    planned, formset, proposal, reviewed, total = [], None, None, False, 0
    if blocked:
        form.disable()
    elif post is not None:
        # The recipe and ordered parent selection identify the position rows being edited.
        parents = [key for key in revisions if key in chosen]
        current = [token, parents, [post.get(name, "") for name in SPLIT_RECIPE_FIELDS]]
        try:
            reviewed = signing.loads(post.get("review", ""), salt=SPLIT_REVIEW) == current
        except signing.BadSignature:
            pass
        if reviewed:
            total = len(parents) * form.fields["count"].to_python(post["count"])
            if post.get("box"):
                formset = SplitPositionFormSet(post, prefix="positions")
        if form.is_valid():
            data = form.cleaned_data
            recipe = _split_recipe(data)
            total = len(parents) * recipe.count
            for key in parents:
                entry = entries[key]
                try:
                    _, entry["debit"] = services.split_recipe_amounts(
                        entry["parent"],
                        kind=recipe.kind,
                        count=recipe.count,
                        quantity=recipe.quantity,
                        consumed=recipe.consumed,
                        unit=data["unit"],
                    )
                except ValidationError as exc:
                    entry["refusal"] = " ".join(exc.messages)
                if entry["refusal"]:
                    form.add_error(None, f"{entry['parent'].accession}: {entry['refusal']}")
            if not form.errors:
                if not post.get("review") or "preview" in post:
                    formset, proposal = _split_review(form, parents, recipe.count, request.user)
                    reviewed = not form.errors
                    post["review"] = (
                        signing.dumps(current, salt=SPLIT_REVIEW, compress=True) if reviewed else ""
                    )
                elif not reviewed:
                    form.add_error(None, "The recipe or selection changed. Review splits again.")
                    post["review"] = ""
                else:
                    positions = _split_positions(form, formset, data["box"], total)
                    if positions is not None:
                        rows = [
                            services.SplitParent(
                                key,
                                *revisions[key][:2],
                                tuple(positions[index * recipe.count : (index + 1) * recipe.count]),
                            )
                            for index, key in enumerate(parents)
                        ]
                        try:
                            children = services.split_specimens(
                                actor=request.user,
                                parents=rows,
                                recipe=recipe,
                                box_id=getattr(data["box"], "pk", None),
                                occurred_at=data["occurred_at"],
                                reason=data["reason"],
                            )
                        except ValidationError as exc:
                            apply_errors(form, exc)
                        else:
                            messages.success(
                                request, f"Made {len(children)} specimens from {len(rows)} parents."
                            )
                            return redirect(
                                url(
                                    "specimens:label-preview",
                                    query=[("id", c.pk) for c in children],
                                )
                            )
        if formset is not None and total:
            child_names = [
                (entries[key]["parent"], number)
                for key in parents
                for number in range(1, total // len(parents) + 1)
            ]
            planned = list(zip(child_names, formset.forms, strict=False))
    back = url("specimens:specimen-list") + UNSTORED_QUERY
    return _page(
        request,
        form,
        title=SPLIT_TITLE,
        submit="Record splits" if reviewed else "Review splits",
        back_url=back,
        crumbs=[("Specimens", url("specimens:specimen-list")), (SPLIT_TITLE, None)],
        blocked=blocked,
        template="specimens/actions/split_batch.html",
        extra={
            "entries": entries.values(),
            "formset": formset,
            "planned": planned,
            "proposal": proposal,
            "reviewed": reviewed,
            "total": total,
        },
    )


def _row_values(specimen, formset):
    """A row as the form opens: the revisions seen now, no position, no thaw answer yet."""
    values = {
        "specimen": str(specimen.pk),
        "expected_revision": specimen.revision,
        "expected_occupancy_revision": specimen.occupancy.revision,
    }
    return {name: values.get(name, "") for name in formset.form.base_fields}


def _posted_batch_rows(data, formset, prefix="rows"):
    try:
        total = int(data.get(f"{prefix}-TOTAL_FORMS", 0))
    except ValueError:
        total = 0
    names = list(formset.form.base_fields)
    return [
        {name: data.get(f"{prefix}-{i}-{name}", "") for name in names}
        for i in range(max(0, min(total, services.MAX_BATCH)))
    ]


def _propose(form, rows, actor):
    """Fill the rows' positions from the chosen box's free positions in its fill order."""
    box_id = form.cleaned_data.get("box") if hasattr(form, "cleaned_data") else None
    if not box_id:
        return None
    try:
        proposal = fill_proposal(
            actor=actor,
            box_id=box_id,
            start_label=form.cleaned_data.get("start", ""),
            limit=services.MAX_BATCH,
        )
    except Box.DoesNotExist:
        form.add_error("box", "Choose an active box.")
        return None
    except ValidationError as exc:
        apply_errors(form, exc)
        return None
    labels = [p.label for p in proposal.positions]
    for row, label in zip(rows, labels + [""] * len(rows), strict=False):
        row["position_label"] = label
    return proposal


def _answer_all(form, rows):
    """Give every row the form's "Same answer for all" thaw answer; False when none chosen."""
    answer = form.cleaned_data.get("thaw_all") if hasattr(form, "cleaned_data") else ""
    if not answer:
        form.add_error("thaw_all", "Choose the answer to give every specimen.")
        return False
    for row in rows:
        row["thaw_observed"] = answer
    return True


def _shortfall(form, rows, actor):
    """After a refused save: the chosen box's fill proposal when fewer positions fit than rows."""
    box_id = getattr(form, "cleaned_data", {}).get("box")
    if not box_id:
        return None
    try:
        proposal = fill_proposal(
            actor=actor, box_id=box_id, start_label=form.cleaned_data.get("start", ""), limit=1
        )
    except Box.DoesNotExist, ValidationError:
        return None
    return proposal if proposal.free < rows else None


def _apply_store_errors(form, formset, exc, rows_by_specimen):
    """Specimen-keyed service errors go on that row (its position, or the row); the rest on top."""
    if not hasattr(exc, "error_dict"):
        apply_errors(form, exc)
        return []
    named, rest = [], {}
    for key, errors in exc.error_dict.items():
        specimen_id, _, part = key.partition(":")
        row = rows_by_specimen.get(specimen_id)
        if row is None:
            rest[key] = errors
            continue
        named.append(specimen_id)
        for error in errors:
            row.add_error("position_label" if part == "position" else None, error)
    if rest:
        apply_errors(form, ValidationError(rest))
    return named


def _locations(actor, specimens):
    paths = locations(actor=actor, occupancy_ids=[s.occupancy_id for s in specimens])
    return {str(s.pk): paths.get(s.occupancy_id) for s in specimens}


def _into_box(request, kind):
    """Several specimens into one box, in the box's fill order (Store, Check in, Relocate).

    GET opens the form for a selection. POST with `propose` fills each row's position with the
    box's free, unblocked positions in fill order (from the optional start) and records nothing;
    POST with `answer_all` (Check in) gives every row the "Same answer for all" thaw answer and
    records nothing; POST without either saves every row in one transaction through the kind's
    service, which refuses the whole batch when one row fails its single action's checks.
    """
    ids, source, back, source_note = _batch_source(request, kind)
    specimens, unknown = _batch_specimens(ids)
    post = request.POST if request.method == "POST" else None
    proposing = post is not None and "propose" in post
    answering = post is not None and "answer_all" in post
    data = None
    if post is not None:
        data = post.copy()
        data.setlist("id", [str(s.pk) for s in specimens])
        data["source"] = source
    form = kind.form(
        data,
        actor=request.user,
        initial={"id": [str(s.pk) for s in specimens], "source": source},
    )
    refusals = {str(s.pk): kind.refusal(s, s.occupancy) for s in specimens}
    blocked = _first(
        unknown and "A selected specimen does not exist. Select the specimens again.",
        not specimens and f"Select the specimens to {kind.verb} on the Specimens register first.",
        len(specimens) > services.MAX_BATCH
        and f"{kind.verb.capitalize()} at most {services.MAX_BATCH} specimens at a time; "
        f"{len(specimens)} were selected.",
        specimens
        and not any(not reason for reason in refusals.values())
        and f"None of the selected specimens can be {kind.done}. Each row says why.",
    )
    proposal = None
    empty = kind.formset(prefix="rows", initial=[])
    if blocked:
        form.disable()
        formset = empty
        if post is not None:
            form.is_valid()
    elif post is None:
        eligible = [s for s in specimens if not refusals[str(s.pk)]]
        formset = kind.formset(prefix="rows", initial=[_row_values(s, empty) for s in eligible])
    elif proposing or answering:
        # Propose or answer without saving: check only the fields used, keep the rest as entered.
        rows = _posted_batch_rows(post, empty)
        form.is_valid()
        used = ("box", "start") if proposing else ("thaw_all",)
        for name in list(form.errors):
            if name not in used:
                del form.errors[name]
        if answering:
            _answer_all(form, rows)
        else:
            proposal = _propose(form, rows, request.user)
        if proposal is not None:
            data["proposed_box"] = str(proposal.box.pk)
            form = kind.form(data, actor=request.user)
            form.is_valid()
            for name in list(form.errors):
                del form.errors[name]
        formset = kind.formset(prefix="rows", initial=rows)
    else:
        posted = _posted_batch_rows(post, empty)
        selected = {str(s.pk) for s in specimens}
        outside = {
            index
            for index, values in enumerate(posted)
            # A blank or unparsable value counts as outside too, so the refusal is always shown.
            if (key := _uuid(values["specimen"])) is None or str(key) not in selected
        }
        if outside:
            # The grid shows only the selection, so a row from elsewhere could never show its
            # error: refuse the save and show the selected rows as entered.
            form.is_valid()
            form.add_error(
                None,
                f"Nothing was {kind.done}. A row is not one of the selected specimens. Select "
                "the specimens again.",
            )
            formset = kind.formset(
                prefix="rows",
                initial=[values for index, values in enumerate(posted) if index not in outside],
            )
        else:
            formset = kind.formset(post, prefix="rows")
            rows_valid = formset.is_valid()
            if form.is_valid() & rows_valid:
                saved = _save_into_box(request, kind, form, formset, specimens)
                if saved is not None:
                    box = form.cleaned_data["box_object"]
                    messages.success(request, kind.success(len(saved), box, form.cleaned_data))
                    return redirect(back)
            proposal = _shortfall(form, len(formset.forms), request.user)
    over = len(specimens) > services.MAX_BATCH
    entries = [] if over else _batch_entries(specimens, refusals, formset)
    if kind.show_location and entries:
        paths = _locations(request.user, specimens)
        for entry in entries:
            entry["path"] = paths.get(str(entry["specimen"].pk))
    notes = [
        note
        for note in (
            source_note,
            "Positions are proposed in the box's fill order and nothing is reserved until you "
            f"save. Each position is checked again when you save; the batch is {kind.done} "
            "whole or not at all.",
        )
        if note
    ]
    return _page(
        request,
        form,
        title=kind.title,
        submit=kind.submit,
        back_url=back,
        crumbs=[("Specimens", url("specimens:specimen-list")), (kind.title, None)],
        blocked=blocked,
        notes=notes,
        template=INTO_BOX_TEMPLATE,
        extra={
            "formset": formset,
            "entries": entries,
            "proposal": proposal,
            "selected": len(specimens),
            "storable": len(formset.forms),
            "max_batch": services.MAX_BATCH,
            "kind": kind,
            "answering": "thaw_observed" in empty.form.base_fields,
        },
    )


def _stopped_by(form, kind, accessions):
    names = ", ".join(sorted(accessions))
    form.add_error(None, f"Nothing was {kind.done}. These specimens stopped it: {names}.")


def _save_into_box(request, kind, form, formset, specimens):
    """Resolve each row's position in the chosen box and save the batch; None on errors.

    Every row is checked before anything stops the save, so one refusal lists every row to fix
    together with a box changed since Propose positions.
    """
    data = form.cleaned_data
    box = Box.objects.filter(pk=_uuid(data["box"])).first()
    if box is None:
        form.add_error("box", "Choose an existing box.")
        return None
    data["box_object"] = box
    labels = {position.label.upper(): position for position in Position.objects.filter(box=box)}
    accessions = {str(specimen.pk): specimen.accession for specimen in specimens}
    rows, rows_by_specimen, refused = [], {}, []
    for row in formset.forms:
        values = row.cleaned_data
        key = str(values["specimen"])
        label = (values.get("position_label") or "").strip()
        position = labels.get(label.upper())
        if not label:
            row.add_error(
                "position_label",
                "Give a position. Select Propose positions to fill the free ones in order.",
            )
        elif position is None:
            row.add_error("position_label", f"{box.code} has no position {label}.")
        if "thaw_observed" in row.fields and not values.get("thaw_observed"):
            row.add_error("thaw_observed", "Say whether a thaw was observed: yes, no or not known.")
        if row.errors:
            refused.append(accessions.get(key, key))
        rows_by_specimen[key] = row
        rows.append({**values, "position_id": position.pk if position else None})
    box_changed = data.get("proposed_box") and data["proposed_box"] != str(box.pk)
    if box_changed:
        # The first save after a box change stops once so that labels proposed for the other
        # box are not saved by mistake. The form re-renders without the proposal's box, so
        # saving again saves the positions as they now stand.
        proposed = Box.objects.filter(pk=_uuid(data["proposed_box"])).first()
        form.data["proposed_box"] = ""
        form.add_error(
            "box",
            f"The positions were proposed for {proposed.code if proposed else 'another box'}, "
            f"not {box.code}. Select Propose positions again, or check each position for "
            f"{box.code} and save again.",
        )
    if refused:
        _stopped_by(form, kind, refused)
    if refused or box_changed:
        return None
    try:
        return kind.run(request, box, rows, data)
    except ValidationError as exc:
        named = _apply_store_errors(form, formset, exc, rows_by_specimen)
        if named:
            _stopped_by(form, kind, {accessions.get(pk, pk) for pk in named})
        return None


def _batch_entries(specimens, refusals, formset):
    """One table row per selected specimen, in selection order, with its form row if eligible."""
    rows = {}
    for row in formset.forms:
        value = row["specimen"].value()
        rows[str(value)] = row
    entries = []
    for specimen in specimens:
        key = str(specimen.pk)
        entries.append(
            {"specimen": specimen, "row": rows.pop(key, None), "refusal": refusals.get(key, "")}
        )
    return entries


def _plural(count):
    return f"{count} specimen{'s' if count != 1 else ''}"


def _store_rows(rows):
    return [
        services.StoreRow(
            specimen_id=row["specimen"],
            expected_revision=row["expected_revision"],
            expected_occupancy_revision=row["expected_occupancy_revision"],
            position_id=row["position_id"],
        )
        for row in rows
    ]


def checkin_refusal(specimen, occupancy):
    """Why Record check-in refuses this specimen now, or ""; check_in repeats it under lock."""
    return _first(
        _away(specimen),
        not specimen.open_checkout_id
        and "This specimen is not checked out, so there is nothing to check in.",
    )


def relocation_refusal(specimen, occupancy):
    """Why Relocate specimen refuses this specimen now, or ""; the service repeats it."""
    return _first(
        _away(specimen),
        not occupancy.position_id
        and "This specimen is not in a storage position, so it cannot be relocated.",
    )


STORE = IntoBox(
    title=STORE_TITLE,
    submit="Store specimens",
    form=StoreForm,
    formset=StoreRowFormSet,
    refusal=placement_refusal,
    verb="store",
    done="stored",
    note="One placement is recorded for each specimen, with the same time, person and reason.",
    back_query=UNSTORED_QUERY,
    sources=True,
    run=lambda request, box, rows, data: services.store_specimens(
        actor=request.user,
        box_id=box.pk,
        rows=_store_rows(rows),
        occurred_at=data["occurred_at"],
        reason=data["reason"],
    ),
    success=lambda count, box, data: f"Stored {_plural(count)} in {box.code}.",
)

CHECK_IN = IntoBox(
    title=CHECKIN_TITLE,
    submit="Record check-in",
    form=CheckInSpecimensForm,
    formset=CheckInRowFormSet,
    refusal=checkin_refusal,
    verb="check in",
    done="checked in",
    note="One check-in is recorded for each specimen, with its own thaw answer and the same "
    "time, person, custodian and reason.",
    back_query="?checked_out=yes",
    run=lambda request, box, rows, data: services.check_in_specimens(
        actor=request.user,
        box_id=box.pk,
        rows=[
            services.CheckInRow(
                specimen_id=row["specimen"],
                expected_revision=row["expected_revision"],
                expected_occupancy_revision=row["expected_occupancy_revision"],
                position_id=row["position_id"],
                thaw_observed=THAW_VALUES[row["thaw_observed"]],
            )
            for row in rows
        ],
        recipient_id=data["recipient"].pk,
        occurred_at=data["occurred_at"],
        reason=data["reason"],
    ),
    success=lambda count, box, data: f"Recorded check-in of {_plural(count)} to {box.code}.",
)

RELOCATE = IntoBox(
    title=RELOCATE_TITLE,
    submit="Relocate specimens",
    form=RelocateSpecimensForm,
    formset=StoreRowFormSet,
    refusal=relocation_refusal,
    verb="relocate",
    done="relocated",
    note="One relocation is recorded for each specimen, with the same time, person and reason.",
    back_query="?placed=yes",
    show_location=True,
    run=lambda request, box, rows, data: services.relocate_specimens(
        actor=request.user,
        box_id=box.pk,
        rows=_store_rows(rows),
        occurred_at=data["occurred_at"],
        reason=data["reason"],
    ),
    success=lambda count, box, data: f"Relocated {_plural(count)} to {box.code}.",
)


@staff_role_required(*OPERATE)
@ACTION_METHODS
def store(request):
    """Store several specimens without a position in one box, in the box's fill order."""
    return _into_box(request, STORE)


@staff_role_required(*OPERATE)
@ACTION_METHODS
def check_in_specimens(request):
    """Check in several checked-out specimens to one box, each with its own thaw answer."""
    return _into_box(request, CHECK_IN)


@staff_role_required(*OPERATE)
@ACTION_METHODS
def relocate_specimens(request):
    """Relocate several stored specimens into one box, for example to consolidate boxes."""
    return _into_box(request, RELOCATE)


# --- check out several specimens after a pull -----------------------------------------------

CHECKOUT_TITLE = "Record check-out"
CHECKOUT_TEMPLATE = "specimens/actions/check_out_specimens.html"


def _checkout_row_values(specimen):
    """A row as the form opens: revisions seen now, not yet confirmed as taken."""
    return {
        "specimen": str(specimen.pk),
        "expected_revision": specimen.revision,
        "expected_occupancy_revision": specimen.occupancy.revision,
        "confirmed": False,
    }


def _posted_checkout_rows(data, prefix="rows"):
    try:
        total = int(data.get(f"{prefix}-TOTAL_FORMS", 0))
    except ValueError:
        total = 0
    rows = []
    for i in range(max(0, min(total, services.MAX_BATCH))):
        values = {
            name: data.get(f"{prefix}-{i}-{name}", "")
            for name in ("specimen", "expected_revision", "expected_occupancy_revision")
        }
        values["confirmed"] = data.get(f"{prefix}-{i}-confirmed", "") in ("on", "true", "1")
        rows.append(values)
    return rows


def _apply_checkout_errors(form, formset, exc, accessions):
    """Specimen-keyed service errors go on that row; the summary on top names the specimens.

    "Not confirmed" goes on the row's Taken box and gets its own sentence, so staff can tell the
    specimens to look for from those the single check-out refused.
    """
    if not hasattr(exc, "error_dict"):
        apply_errors(form, exc)
        return
    rows = {str(row["specimen"].value()): row for row in formset.forms}
    missing, stopped, rest = [], [], {}
    for key, errors in exc.error_dict.items():
        row = rows.get(key)
        if row is None:
            rest[key] = errors
            continue
        for error in errors:
            if error.code == "not_confirmed":
                row.add_error("confirmed", error)
                missing.append(accessions.get(key, key))
            else:
                row.add_error(None, error)
                stopped.append(accessions.get(key, key))
    if rest:
        apply_errors(form, ValidationError(rest))
    if missing:
        names = ", ".join(sorted(set(missing)))
        form.add_error(
            None,
            f"Nothing was checked out. Not confirmed as taken: {names}. Find "
            f"{'it' if len(set(missing)) == 1 else 'them'}, or select Remove unconfirmed "
            "specimens and record the check-out for the others.",
        )
    if stopped:
        names = ", ".join(sorted(set(stopped)))
        form.add_error(None, f"Nothing was checked out. These specimens stopped it: {names}.")


@staff_role_required(*OPERATE)
@ACTION_METHODS
def check_out_specimens(request):
    """Record one check-out for the specimens of a pull list that staff confirm they took.

    GET opens the form for the `id` selection (from the Pull list page), rows in walking order.
    POST with `leave_out` takes the rows not ticked as taken out of this check-out (they stay in the
    selection as `left_out`, shown as left out) and records nothing; POST without it checks out
    every row in one transaction through services.check_out_specimens, which refuses the whole
    batch when a row is not confirmed or fails a single check-out's checks.
    """
    post = request.POST if request.method == "POST" else None
    ids = (post or request.GET).getlist("id")
    leaving_out = post is not None and "leave_out" in post
    posted = _posted_checkout_rows(post) if post is not None else []
    blocked, rows = "", ()
    try:
        rows = pull_list.pull_rows(actor=request.user, specimen_ids=ids)
    except ValidationError as exc:
        blocked = " ".join(exc.messages)
    selection = [str(row.specimen.pk) for row in rows] if not blocked else []
    back = (
        url("specimens:pull-list", query=[("id", pk) for pk in selection])
        if selection
        else url("specimens:specimen-list")
    )
    eligible = [row for row in rows if not row.refusal]
    if not blocked and not eligible:
        blocked = "None of the selected specimens can be checked out. Each row says why."
    left_out = {
        str(key)
        for value in (post.getlist("left_out") if post is not None else [])
        if (key := _uuid(value)) is not None
    }
    nothing_ticked = False
    if leaving_out:
        unticked = {
            str(key)
            for row in posted
            if not row["confirmed"] and (key := _uuid(row["specimen"])) is not None
        }
        if len(unticked) < len(posted):
            left_out |= unticked
        else:
            nothing_ticked = True
    left_out &= set(selection)
    data = None
    if post is not None:
        data = post.copy()
        data.setlist("id", selection)
        data.setlist("left_out", sorted(left_out))
    form = CheckOutSpecimensForm(data, actor=request.user, initial={"id": selection})
    if blocked:
        form.disable()
        formset = CheckOutRowFormSet(prefix="rows", initial=[])
        if post is not None:
            form.is_valid()
    elif post is None:
        formset = CheckOutRowFormSet(
            prefix="rows", initial=[_checkout_row_values(row.specimen) for row in eligible]
        )
    elif leaving_out:
        form.is_valid()
        for name in list(form.errors):
            del form.errors[name]
        if nothing_ticked:
            form.add_error(
                None,
                "No specimen is ticked as taken, so none would be left. Tick each specimen you "
                "took, then remove the others.",
            )
        formset = CheckOutRowFormSet(
            prefix="rows",
            initial=[
                row
                for row in posted
                if str(_uuid(row["specimen"])) in set(selection)
                and str(_uuid(row["specimen"])) not in left_out
            ],
        )
    else:
        # A selected specimen that became ineligible after the form opened is still sent to the
        # service, which refuses the batch and names it.
        selected = set(selection)
        outside = [
            index
            for index, values in enumerate(posted)
            if (key := _uuid(values["specimen"])) is None or str(key) not in selected
        ]
        # Every specimen that can be checked out and was not left out must be posted, so "a row
        # not ticked stops the save" never depends on the browser sending that row.
        posted_ids = {str(_uuid(values["specimen"])) for values in posted}
        missing = [
            row.specimen.accession
            for row in eligible
            if str(row.specimen.pk) not in left_out | posted_ids
        ]
        if outside:
            # The grid shows only the selection's eligible rows, so a row from elsewhere could
            # never show its error: refuse the save and show the selected rows as entered.
            form.is_valid()
            form.add_error(
                None,
                "Nothing was checked out. A row is not one of the selected specimens. Open the "
                "pull list and select Record check-out again.",
            )
            formset = CheckOutRowFormSet(
                prefix="rows",
                initial=[values for index, values in enumerate(posted) if index not in outside],
            )
        elif missing:
            form.is_valid()
            form.add_error(
                None,
                f"Nothing was checked out. Not in this check-out: {', '.join(missing)}. Open "
                "the pull list and select Record check-out again to include "
                f"{'it' if len(missing) == 1 else 'them'}.",
            )
            formset = CheckOutRowFormSet(prefix="rows", initial=posted)
        else:
            formset = CheckOutRowFormSet(post, prefix="rows")
            rows_valid = formset.is_valid()
            if form.is_valid() & rows_valid:
                cleaned = form.cleaned_data
                accessions = {str(row.specimen.pk): row.specimen.accession for row in rows}
                try:
                    taken = services.check_out_specimens(
                        actor=request.user,
                        rows=[
                            services.CheckOutRow(
                                specimen_id=row.cleaned_data["specimen"],
                                expected_revision=row.cleaned_data["expected_revision"],
                                expected_occupancy_revision=row.cleaned_data[
                                    "expected_occupancy_revision"
                                ],
                                confirmed=row.cleaned_data["confirmed"],
                            )
                            for row in formset.forms
                        ],
                        recipient_id=cleaned["recipient"].pk,
                        destination=cleaned["destination"],
                        occurred_at=cleaned["occurred_at"],
                        reason=cleaned["reason"],
                    )
                except ValidationError as exc:
                    _apply_checkout_errors(form, formset, exc, accessions)
                else:
                    count = len(taken)
                    messages.success(
                        request,
                        f"Recorded check-out of {count} specimen{'s' if count != 1 else ''} to "
                        f"{_who(cleaned['recipient'])}.",
                    )
                    return redirect(back)
    form_rows = {str(row["specimen"].value()): row for row in formset.forms}
    entries = [
        {
            "specimen": row.specimen,
            "path": row.path,
            "refusal": row.refusal,
            "row": form_rows.get(str(row.specimen.pk)),
            "left_out": str(row.specimen.pk) in left_out,
        }
        for row in rows
    ]
    return _page(
        request,
        form,
        title=CHECKOUT_TITLE,
        submit=CHECKOUT_TITLE,
        back_url=back,
        crumbs=[
            ("Specimens", url("specimens:specimen-list")),
            *([("Pull list", back)] if selection else []),
            (CHECKOUT_TITLE, None),
        ],
        blocked=blocked,
        notes=(
            "Tick each specimen you physically took. A specimen not ticked stops the check-out "
            "and nothing is saved: find it, or remove it and record the check-out for the others.",
        ),
        template=CHECKOUT_TEMPLATE,
        extra={
            "formset": formset,
            "entries": entries,
            "selected": len(rows),
            "eligible": len(formset.forms),
            "max_batch": services.MAX_BATCH,
        },
    )
