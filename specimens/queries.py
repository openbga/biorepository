"""Specimen reads: lists, lookup, history, thaw count and time out of storage.

Reads take no gate. Every function checks the reader's role first. Filters and sorts are fixed
allow-lists; an unknown key is an error, never silently ignored.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Prefetch, Q, Subquery, prefetch_related_objects
from django.db.models.functions import JSONObject
from django.utils import timezone as tz

from accounts.roles import require_role
from core import lookups
from core.register_dates import on_local_dates
from core.timezones import format_recorded_time
from storage import queries as storage_queries
from storage.models import CODE_PATTERN, Box, LayoutNode, StorageUnit

from .models import (
    ACCESSION_PATTERN,
    Additive,
    Collection,
    CollectionMethod,
    Correction,
    CustodyEvent,
    Derivation,
    DisposalCategory,
    DisposalRequest,
    Hold,
    IdentifierKind,
    Participant,
    ProcessingMethod,
    QuantityEntry,
    QuantityUnit,
    RetentionReview,
    Specimen,
    SpecimenContainerType,
    SpecimenField,
    SpecimenFieldValue,
    SpecimenIdentifier,
    SpecimenType,
    ThawEvent,
)
from .services import CATALOGUES, READ_ROLES, request_state

SPECIMEN_FILTERS = {
    "q",
    "accession",
    "type",
    "container",
    "status",
    "participant",
    "participant_link",
    "collection",
    "collection_method",
    "additive",
    "processing_method",
    "visit_label",
    "visit_study",
    "visit",
    "visit_link",
    "unit",
    "storage_unit",
    "node",
    "box",
    "held",
    "checked_out",
    "placed",
    "lineage",
    "event",
    "event_from",
    "event_to",
    "event_until",
    "identifier",
}
# The custody events the register's event filter offers: every kind a specimen's History lists as
# an event of its own. A custody correction is not one: it amends the event it corrects, which
# keeps its kind and occurrence time.
EVENT_KINDS = tuple(
    (kind, label)
    for kind, label in CustodyEvent.Kind.choices
    if kind != CustodyEvent.Kind.CORRECTION
)
# Lineage filter values: primaries, or aliquots and derivatives together or apart.
LINEAGES = {
    "primary": (Specimen.Kind.PRIMARY,),
    "derived": (Specimen.Kind.ALIQUOT, Specimen.Kind.DERIVATIVE),
    "aliquot": (Specimen.Kind.ALIQUOT,),
    "derivative": (Specimen.Kind.DERIVATIVE,),
}
SPECIMEN_SORTS = {
    "accession": ("accession",),
    "registered_at": ("registered_at",),
    "quantity": ("quantity_on_hand",),
    "status": ("status",),
    "type": ("specimen_type__code",),
    "collected_at": ("collected_at",),
}


def normalize_accession(value):
    """Scanner input: outer whitespace trimmed, upper-cased; inner text is never guessed."""
    return value.strip().upper() if isinstance(value, str) else ""


def current_identifiers():
    """Identifiers not ended: the ones the lookup, search, list column and export use."""
    return SpecimenIdentifier.objects.filter(ended__isnull=True)


def scan_specimen_matches(*, actor, codes):
    """Match specimen IDs first, then exact current identifiers of unique kinds.

    A code can belong to multiple specimens across kinds. Return all such candidates
    so a caller can treat it as ambiguous.
    """
    require_role(actor, *READ_ROLES)
    accessions = {
        specimen.accession: specimen
        for specimen in Specimen.objects.filter(
            accession__in={normalize_accession(code) for code in codes}
        ).select_related("occupancy")
    }
    alternatives = defaultdict(dict)
    unresolved = {code for code in codes if normalize_accession(code) not in accessions}
    for identifier in (
        current_identifiers()
        .filter(value__in=unresolved, unique_values=True)
        .select_related("specimen__occupancy")
    ):
        alternatives[identifier.value][identifier.specimen_id] = identifier.specimen
    return {
        code: [accessions[normalize_accession(code)]]
        if normalize_accession(code) in accessions
        else list(alternatives[code].values())
        for code in codes
    }


def with_identifiers(specimens):
    """Attach `current_identifiers` (kind code order) to each specimen: one query."""
    prefetch_related_objects(
        list(specimens),
        Prefetch(
            "identifiers",
            queryset=current_identifiers().select_related("kind").order_by("kind__code", "pk"),
            to_attr="current_identifiers",
        ),
    )
    return specimens


def recorded_visits(specimens):
    """Include retired visits and those from a collection's former study."""
    if "study-visits" not in lookups.LOOKUPS:
        return {}
    visit_ids = {s.visit_id for s in specimens if s.visit_id}
    return lookups.study_visits().only("code", "study__code").in_bulk(visit_ids)


def with_flags(queryset):
    """Annotate `held` (any active hold), `use_held` (a use or all-use hold: no check-out,
    splitting, use or hand-over) and `disposal_held` (a disposal or all-use hold: no disposal)."""
    active = Hold.objects.filter(specimen=OuterRef("pk"), release__isnull=True)
    return queryset.annotate(
        held=Exists(active),
        use_held=Exists(active.filter(scope__in=[Hold.Scope.USE, Hold.Scope.ALL_USE])),
        disposal_held=Exists(active.filter(scope__in=[Hold.Scope.DISPOSAL, Hold.Scope.ALL_USE])),
    )


def _flag(value, name):
    if value in (True, "true", "yes", "1"):
        return True
    if value in (False, "false", "no", "0"):
        return False
    raise ValidationError(f"{name} must be yes or no.", code="invalid")


def flow_events(kind=None, start=None, end=None, until=None):
    """Custody events as the specimens' History presents them: no correction records, so an
    event counts once, by its own kind and occurrence time, however often it was corrected. With
    `kind`, only that kind; with `start` and `end`, occurred on those local dates (TIME_ZONE,
    both inclusive); with `until`, recorded at or before that instant (and so occurred by then).
    The Specimens register's event filter and the specimen flow indicator
    (specimens.indicators) both select events with this."""
    events = CustodyEvent.objects.exclude(kind=CustodyEvent.Kind.CORRECTION)
    if kind:
        if kind not in dict(EVENT_KINDS):
            raise ValidationError("Unknown custody event.", code="invalid")
        events = events.filter(kind=kind)
    if until is not None:
        events = events.filter(recorded_at__lte=until)
    return on_local_dates(events, "occurred_at", start, end)


def current_field_values():
    """Only the last version, including for retired fields and options."""
    return SpecimenFieldValue.objects.filter(specimen=OuterRef("pk"), replacement__isnull=True)


def with_field_values(queryset):
    """Read the values in the same statement that tests the filters."""
    entries = current_field_values().values(
        item=JSONObject(code="definition__code", value="value", display="display")
    )
    return queryset.annotate(current_fields=ArraySubquery(entries))


# Catalogue codes are uppercase, so none can collide with a range or text prefix.
FIELD_FILTER = re.compile(r"field_(?:(min|max|text)_)?([A-Z0-9][A-Z0-9._-]{0,39})")
FIELD_LOOKUPS = {
    None: "value",
    "text": "value__icontains",
    "min": "number__gte",
    "max": "number__lte",
}


def specimen_queryset(filters, sort="accession"):
    """The authorized-list queryset for the allow-listed filters and sort (no pagination)."""
    if not isinstance(filters, dict):
        raise ValidationError("Unknown filter.", code="invalid")
    descending = isinstance(sort, str) and sort.startswith("-")
    key = sort.removeprefix("-") if isinstance(sort, str) else None
    if key not in SPECIMEN_SORTS:
        raise ValidationError("Unknown sort.", code="invalid")
    queryset = with_flags(
        Specimen.objects.select_related(
            "specimen_type",
            "container_type",
            "unit",
            "participant",
            "collection",
            "collection_method",
            "additive",
            "processing_method",
            "custodian",
            "occupancy__position__box__node__unit",
        )
    )
    values = {k: v for k, v in filters.items() if v not in (None, "", [], ())}
    for name in filters.keys() - SPECIMEN_FILTERS:
        match = FIELD_FILTER.fullmatch(name) if isinstance(name, str) else None
        if not match:
            raise ValidationError("Unknown filter.", code="invalid")
        if name in values:
            operation, code = match.groups()
            entries = current_field_values().filter(
                definition__code=code, **{FIELD_LOOKUPS[operation]: values[name]}
            )
            queryset = queryset.filter(Exists(entries))
    if text := values.get("q"):
        text = str(text).strip()
        queryset = queryset.filter(
            Q(accession__icontains=text)
            | Q(participant__code__icontains=text)
            | Q(collection__code__icontains=text)
            | Exists(current_identifiers().filter(specimen=OuterRef("pk"), value__icontains=text))
        )
    if "participant_link" in values:
        link = values["participant_link"]
        if link not in ("linked", "none") or (link == "none" and "participant" in values):
            raise ValidationError("Invalid participant filters.", code="invalid")
        queryset = queryset.filter(participant_id__isnull=link == "none")
    study = values.get("visit_study")
    if "visit_link" in values:
        link = values["visit_link"]
        if (
            link not in ("linked", "none", "label_only", "blank")
            or (link != "linked" and ("visit" in values or study))
            or (link == "blank" and "visit_label" in values)
        ):
            raise ValidationError("Invalid study visit filters.", code="invalid")
        queryset = queryset.filter(visit_id__isnull=link != "linked")
        if link == "label_only":
            queryset = queryset.exclude(visit_label="")
        elif link == "blank":
            queryset = queryset.filter(visit_label="")
    if visit := values.get("visit"):
        visit_id = getattr(visit, "pk", visit)
        if study and not lookups.study_visits().filter(pk=visit_id, study=study).exists():
            raise ValidationError("Invalid study visit filters.", code="invalid")
        queryset = queryset.filter(visit_id=visit_id)
    elif study:
        # The collection may now belong to another study. Keep retired visits in scope.
        visits = lookups.study_visits().filter(study=study)
        queryset = queryset.filter(visit_id__in=visits.values("pk"))
    if accession := values.get("accession"):
        queryset = queryset.filter(accession=normalize_accession(accession))
    if identifier := values.get("identifier"):
        # Exact, as the top-bar lookup compares: trimmed, case kept, current only.
        queryset = queryset.filter(
            Exists(
                current_identifiers().filter(specimen=OuterRef("pk"), value=str(identifier).strip())
            )
        )
    for name, lookup in (
        ("type", "specimen_type"),
        ("container", "container_type"),
        ("participant", "participant"),
        ("collection", "collection"),
        ("collection_method", "collection_method"),
        ("additive", "additive"),
        ("processing_method", "processing_method"),
        ("visit_label", "visit_label__iexact"),
        ("unit", "unit"),
        ("storage_unit", "occupancy__position__box__node__unit"),
    ):
        if name in values:
            queryset = queryset.filter(**{lookup: values[name]})
    if "status" in values:
        if values["status"] not in Specimen.Status.values:
            raise ValidationError("Unknown status.", code="invalid")
        queryset = queryset.filter(status=values["status"])
    if "box" in values:
        queryset = queryset.filter(occupancy__position__box=values["box"])
    if "node" in values:
        node = values["node"]
        node = node if isinstance(node, LayoutNode) else LayoutNode.objects.get(pk=node)
        queryset = queryset.filter(
            storage_queries.within_node("occupancy__position__box__node", node)
        )
    if "held" in values:
        queryset = queryset.filter(held=_flag(values["held"], "On hold"))
    if "checked_out" in values:
        queryset = queryset.filter(
            open_checkout__isnull=not _flag(values["checked_out"], "Checked out")
        )
    if "placed" in values:
        queryset = queryset.filter(
            occupancy__position__isnull=not _flag(values["placed"], "In storage")
        )
    if "lineage" in values:
        if values["lineage"] not in LINEAGES:
            raise ValidationError("Unknown lineage.", code="invalid")
        queryset = queryset.filter(derivation_kind__in=LINEAGES[values["lineage"]])
    event = [values.get(name) for name in ("event", "event_from", "event_to", "event_until")]
    if any(event):
        # Specimens with at least one such event: each specimen is one row however many it has.
        queryset = queryset.filter(pk__in=flow_events(*event).values("specimen_id"))
    order = [("-" if descending else "") + f for f in SPECIMEN_SORTS[key]]
    return queryset.order_by(*order, "pk")


def lookup_specimens(*, actor, text):
    """The top bar's lookup. The specimen whose ID this is (trimmed, any capitals), else the
    specimens carrying it as a current identifier of any kind (trimmed, compared exactly).
    At most two, by specimen ID: one opens its record, two mean several matched."""
    require_role(actor, *READ_ROLES)
    code = normalize_accession(text)
    if re.match(ACCESSION_PATTERN, code):
        found = list(Specimen.objects.filter(accession=code))
        if found:
            return found
    value = text.strip() if isinstance(text, str) else ""
    if not value or not value.isprintable():
        return []
    carriers = current_identifiers().filter(value=value).values("specimen_id")
    return list(Specimen.objects.filter(pk__in=carriers).order_by("accession")[:2])


LOCATION_MODELS = {"unit": StorageUnit, "node": LayoutNode, "box": Box}


def lookup_locations(*, actor, text):
    """Each kind has its own unique codes. Include retired records, just as on their labels."""
    require_role(actor, *READ_ROLES)
    code = normalize_accession(text)
    if len(code) > 40 or not re.fullmatch(CODE_PATTERN, code):
        return []
    return [
        (kind, item)
        for kind, model in LOCATION_MODELS.items()
        if (item := model.objects.filter(code=code).first()) is not None
    ]


# --- clocks and counts ---------------------------------------------------------------------


@dataclass(frozen=True)
class ThawSummary:
    baseline: int | None  # effective count before registration; None = unknown
    inherited: int  # observed thaws recorded on ancestors while the baseline was unknown
    observed: int  # effective observed thaws on this specimen
    external: int = 0  # thaws reported by recipients for times away (effective counts)
    unknown_away: tuple = ()  # (dispatched_at or None, returned_at) for each unreported time away

    @property
    def recorded(self):
        return self.inherited + self.observed + self.external

    @property
    def known(self):
        return self.baseline is not None and not self.unknown_away

    @property
    def total(self):
        return self.baseline + self.recorded if self.known else None

    def away_text(self):
        def day(value):
            return tz.localtime(value).strftime("%Y-%m-%d") if value else "?"

        periods = ", ".join(f"{day(start)} to {day(end)}" for start, end in self.unknown_away)
        return f"unknown while away ({periods})"

    def __str__(self):
        if self.baseline is None:
            text = f"Unknown before registration; {self.recorded} recorded"
        elif self.unknown_away:
            text = f"At least {self.baseline + self.recorded}"
        else:
            return str(self.total)
        return f"{text}; {self.away_text()}" if self.unknown_away else text


def _effective(events):
    """Map each root event to the last version of its correction chain."""
    by_target = {e.corrects_id: e for e in events if e.corrects_id}
    roots = [e for e in events if not e.corrects_id]
    result = []
    for root in roots:
        latest = root
        while latest.pk in by_target:
            latest = by_target[latest.pk]
        result.append((root, latest))
    return result


def _dispatched_before(specimen, moment):
    return (
        CustodyEvent.objects.filter(
            specimen=specimen, kind=CustodyEvent.Kind.DISPATCH, occurred_at__lte=moment
        )
        .order_by("-occurred_at", "-recorded_at")
        .values_list("occurred_at", flat=True)
        .first()
    )


def thaw_summary(specimen):
    events = list(
        ThawEvent.objects.filter(specimen=specimen)
        .select_related("custody_event")
        .order_by("recorded_at", "id")
    )
    baseline, inherited, observed, external, unknown = None, 0, 0, 0, []
    for root, latest in _effective(events):
        if root.kind == ThawEvent.Kind.BASELINE:
            baseline, inherited = latest.count, latest.inherited_recorded_count
        elif root.kind == ThawEvent.Kind.THAW:
            observed += latest.count or 0
        elif root.kind == ThawEvent.Kind.EXTERNAL:
            if latest.count is None:
                returned = root.custody_event.occurred_at
                unknown.append((_dispatched_before(specimen, returned), returned))
            else:
                external += latest.count
    return ThawSummary(
        baseline=baseline,
        inherited=inherited,
        observed=observed,
        external=external,
        unknown_away=tuple(sorted(unknown, key=lambda p: p[1])),
    )


@dataclass(frozen=True)
class OutInterval:
    checkout: CustodyEvent  # the check-out, or the return that brought it back in hand
    started: datetime
    ended: datetime | None  # None while still out
    closed_by: str  # "check_in", "dispose", "dispatch" or "" (open)

    @property
    def duration(self):
        return (self.ended or tz.now()) - self.started


@dataclass(frozen=True)
class AwayInterval:
    dispatch: CustodyEvent
    started: datetime
    ended: datetime | None  # the return; None while still away
    destination: str

    @property
    def duration(self):
        return (self.ended or tz.now()) - self.started


@dataclass(frozen=True)
class TimeOut:
    intervals: tuple
    total: timedelta
    open: bool
    unplaced_since_registration: timedelta | None  # registration until first placement
    away: tuple = ()  # AwayInterval: dispatched until returned, not counted in `total`


OPENS = (CustodyEvent.Kind.CHECK_OUT, CustodyEvent.Kind.RETURN)
CLOSES = (CustodyEvent.Kind.CHECK_IN, CustodyEvent.Kind.DISPOSE, CustodyEvent.Kind.DISPATCH)


def time_out_of_storage(specimen, now=None):
    """Sum of the periods in hand outside storage: computed from events, never typed.

    A check-out or a return opens a period; a check-in, a dispatch or the disposal ends it.
    Time away (dispatch until return) is listed separately and not counted: the material was
    outside the repository's custody.
    """
    now = now or tz.now()
    events = list(
        CustodyEvent.objects.filter(specimen=specimen)
        .exclude(kind=CustodyEvent.Kind.CORRECTION)
        .order_by("occurred_at", "recorded_at", "id")
    )
    intervals, away = [], []
    opened = None
    dispatched = None
    for event in events:
        if event.kind in OPENS:
            if event.kind == CustodyEvent.Kind.RETURN and dispatched is not None:
                away.append(
                    AwayInterval(
                        dispatched,
                        dispatched.occurred_at,
                        event.occurred_at,
                        dispatched.destination,
                    )
                )
                dispatched = None
            opened = event
        elif event.kind in CLOSES and opened is not None:
            intervals.append(OutInterval(opened, opened.occurred_at, event.occurred_at, event.kind))
            opened = None
        if event.kind == CustodyEvent.Kind.DISPATCH:
            dispatched = event
    if opened is not None:
        intervals.append(OutInterval(opened, opened.occurred_at, None, ""))
    if dispatched is not None:
        away.append(AwayInterval(dispatched, dispatched.occurred_at, None, dispatched.destination))
    total = sum(((i.ended or now) - i.started for i in intervals), timedelta())
    register = next((e for e in events if e.kind == CustodyEvent.Kind.REGISTER), None)
    disposal = next((e for e in events if e.kind == CustodyEvent.Kind.DISPOSE), None)
    first_place = next(
        (e for e in events if e.kind in (CustodyEvent.Kind.PLACE, CustodyEvent.Kind.CHECK_IN)),
        None,
    )
    unplaced = None
    if register is not None:
        end = (
            first_place.occurred_at if first_place else (disposal.occurred_at if disposal else now)
        )
        unplaced = end - register.occurred_at
    return TimeOut(
        intervals=tuple(intervals),
        total=total,
        open=any(i.ended is None for i in intervals),
        unplaced_since_registration=unplaced,
        away=tuple(away),
    )


def format_duration(delta):
    if delta is None:
        return ""
    minutes = int(delta.total_seconds() // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = []
    if days:
        parts.append(f"{days} d")
    if hours or days:
        parts.append(f"{hours} h")
    parts.append(f"{minutes} min")
    return " ".join(parts)


# --- history -------------------------------------------------------------------------------


@dataclass
class HistoryItem:
    at: datetime  # when it happened (or was recorded, for records without an occurrence)
    recorded_at: datetime
    kind: str
    title: str
    actor: object = None
    reason: str = ""
    detail: str = ""
    changes: list = field(default_factory=list)
    link: str = ""  # record id this item can act on (custody/thaw/ledger correction)
    sort_id: str = ""

    @property
    def display_time(self):
        return format_recorded_time(self.at, tz.get_default_timezone())


def _q(value, unit):
    return f"{format(value.normalize(), 'f')} {unit.code}"


def _name(user):
    if user is None:
        return "blank"
    return user.get_full_name() or user.get_username()


def movement_label(move):
    """Identify a specimen movement using the paths saved when it happened."""
    when = format_recorded_time(move.occurred_at, tz.get_default_timezone())
    source = move.from_path.get("display") or "not stored"
    target = move.to_path.get("display") or "not stored"
    return f"{when} · {move.get_kind_display()}: {source} → {target}"


def movement_reference(move):
    recorded = format_recorded_time(move.recorded_at, tz.get_default_timezone())
    return f"Recorded {recorded} · Reference {move.pk}"


def specimen_fields(*, actor, specimen=None):
    """Applicable definitions plus values retained after retirement or a type change."""
    require_role(actor, *READ_ROLES)
    current = {}
    definitions = SpecimenField.objects.filter(is_active=True)
    if specimen:
        current = {
            v.definition_id: v for v in specimen.field_values.filter(replacement__isnull=True)
        }
        definitions = SpecimenField.objects.filter(Q(is_active=True) | Q(pk__in=current))
    rows = []
    for definition in definitions.prefetch_related("specimen_types"):
        entry = current.get(definition.pk)
        active = definition.is_active and (
            not specimen or definition.applies_to(specimen.specimen_type_id)
        )
        if active or entry:
            rows.append((definition, entry, active))
    return rows


def specimen_history(*, actor, specimen_id):
    """Every event of one specimen, oldest first, with storage moves merged in once."""
    require_role(actor, *READ_ROLES)
    specimen = Specimen.objects.select_related("unit").get(pk=specimen_id)
    items = []
    custody = list(
        CustodyEvent.objects.filter(specimen=specimen).select_related(
            "actor", "from_custodian", "to_custodian", "move_event__corrects", "corrects"
        )
    )
    linked_moves = {e.move_event_id for e in custody if e.move_event_id}
    for event in custody:
        if event.kind == CustodyEvent.Kind.CORRECTION:
            target = event.corrects
            changes = []
            for label, old, new in (
                ("Destination", target.destination, event.destination),
                ("From", _name(target.from_custodian), _name(event.from_custodian)),
                ("To", _name(target.to_custodian), _name(event.to_custodian)),
            ):
                if old != new:
                    changes.append((label, old, new))
            items.append(
                HistoryItem(
                    event.occurred_at,
                    event.recorded_at,
                    "custody_correction",
                    f"Custody correction of “{target.get_kind_display()}” "
                    f"({format_recorded_time(target.occurred_at, tz.get_default_timezone())})",
                    event.actor,
                    event.reason,
                    changes=changes,
                    link=str(event.pk),
                    sort_id=str(event.pk),
                )
            )
            continue
        detail = []
        if event.kind == CustodyEvent.Kind.DISPATCH:
            detail.append(f"From {_name(event.from_custodian)} to outside the repository")
        elif event.kind == CustodyEvent.Kind.RETURN:
            detail.append(f"Received by {_name(event.to_custodian)}")
        elif event.from_custodian_id and event.from_custodian_id != event.to_custodian_id:
            detail.append(f"From {_name(event.from_custodian)} to {_name(event.to_custodian)}")
        elif event.kind == CustodyEvent.Kind.REGISTER:
            detail.append(f"Custodian {_name(event.to_custodian)}")
        if event.destination:
            label = "Returned from" if event.kind == CustodyEvent.Kind.RETURN else "Destination"
            detail.append(f"{label}: {event.destination}")
        if event.move_event_id:
            move = event.move_event
            if move.from_path.get("display"):
                detail.append(f"From {move.from_path['display']}")
            if move.to_path.get("display"):
                detail.append(f"To {move.to_path['display']}")
            if move.corrects_id:
                original = move.corrects
                detail.append(
                    f"Corrects {movement_label(original)} · {movement_reference(original)}"
                )
        if event.kind == CustodyEvent.Kind.CHECK_IN:
            detail.append(
                {True: "Thaw observed", False: "No thaw observed", None: "Thaw not known"}[
                    event.thaw_observed
                ]
            )
        items.append(
            HistoryItem(
                event.occurred_at,
                event.recorded_at,
                f"custody_{event.kind}",
                event.get_kind_display(),
                event.actor,
                event.reason,
                " · ".join(detail),
                link=str(event.pk),
                sort_id=str(event.pk),
            )
        )
    for member in storage_queries.movement_history(actor=actor, occupancy_id=specimen.occupancy_id):
        move = member.event
        if move.pk in linked_moves:
            continue
        title = "Container moved" if move.is_container_move else move.get_kind_display()
        items.append(
            HistoryItem(
                move.occurred_at,
                move.recorded_at,
                "storage_move",
                title,
                move.actor,
                move.reason,
                f"From {member.from_path.get('display') or 'not in storage'} to "
                f"{member.to_path.get('display') or 'not in storage'}",
                sort_id=str(move.pk),
            )
        )
    for entry in QuantityEntry.objects.filter(specimen=specimen).select_related("actor", "unit"):
        title = entry.get_kind_display()
        sign = "+" if entry.delta > 0 else "−"
        items.append(
            HistoryItem(
                entry.occurred_at,
                entry.recorded_at,
                f"quantity_{entry.kind}",
                f"Amount: {title}",
                entry.actor,
                entry.reason,
                f"{sign}{_q(abs(entry.delta), entry.unit)}, balance {
                    _q(entry.balance_after, entry.unit)
                }"
                + (f" (entered as “{entry.supplied_text}”)" if entry.supplied_text else ""),
                link=str(entry.pk),
                sort_id=str(entry.pk),
            )
        )
    for derivation in (
        Derivation.objects.filter(parent=specimen)
        .prefetch_related("children__child")
        .select_related("actor", "unit", "imported_from")
    ):
        names = ", ".join(c.child.accession for c in derivation.children.all())
        items.append(
            HistoryItem(
                derivation.occurred_at,
                derivation.recorded_at,
                "derivation",
                f"{derivation.get_kind_display()} imported"
                if derivation.imported_from_id
                else f"{derivation.get_kind_display()} made",
                derivation.actor,
                derivation.reason,
                (
                    f"{names} · Import {derivation.imported_from.name} · No amount taken"
                    if derivation.imported_from_id
                    else f"Used {_q(derivation.consumed, derivation.unit)} for {names}"
                )
                + (f" · Procedure: {derivation.procedure}" if derivation.procedure else ""),
                sort_id=str(derivation.pk),
            )
        )
    for event in ThawEvent.objects.filter(specimen=specimen).select_related("actor", "corrects"):
        if event.kind == ThawEvent.Kind.BASELINE:
            detail = "Unknown" if event.count is None else f"{event.count} prior thaw(s)"
            if event.inherited_recorded_count:
                detail += f"; {event.inherited_recorded_count} recorded on the parent"
        elif event.kind == ThawEvent.Kind.CORRECTION:
            old = "unknown" if event.corrects.count is None else str(event.corrects.count)
            new = "unknown" if event.count is None else str(event.count)
            detail = f"Count {old} → {new}"
        elif event.kind == ThawEvent.Kind.EXTERNAL:
            detail = (
                "Not reported: unknown while away"
                if event.count is None
                else f"{event.count} thaw(s) reported by the recipient"
            )
        else:
            detail = "One observed thaw"
        items.append(
            HistoryItem(
                event.occurred_at,
                event.recorded_at,
                f"thaw_{event.kind}",
                event.get_kind_display(),
                event.actor,
                event.reason,
                detail,
                link=str(event.pk),
                sort_id=str(event.pk),
            )
        )
    for hold in Hold.objects.filter(specimen=specimen).select_related("actor", "release__actor"):
        items.append(
            HistoryItem(
                hold.occurred_at,
                hold.recorded_at,
                "hold",
                f"{hold.get_scope_display()} placed",
                hold.actor,
                hold.reason,
                f"For: {hold.reference}" if hold.reference else "",
                link=str(hold.pk),
                sort_id=str(hold.pk),
            )
        )
        if hasattr(hold, "release"):
            release = hold.release
            items.append(
                HistoryItem(
                    release.occurred_at,
                    release.recorded_at,
                    "hold_release",
                    f"{hold.get_scope_display()} released",
                    release.actor,
                    release.reason,
                    f"For: {hold.reference}" if hold.reference else "",
                    sort_id=str(release.pk),
                )
            )
    for request in DisposalRequest.objects.filter(specimen=specimen).select_related(
        "requested_by", "decision__actor", "execution"
    ):
        items.append(
            HistoryItem(
                request.recorded_at,
                request.recorded_at,
                "disposal_request",
                "Disposal requested",
                request.requested_by,
                request.reason,
                f"Method: {request.method} · Destination: {request.destination}",
                link=str(request.pk),
                sort_id=str(request.pk),
            )
        )
        if hasattr(request, "decision"):
            decision = request.decision
            items.append(
                HistoryItem(
                    decision.recorded_at,
                    decision.recorded_at,
                    f"disposal_{decision.decision}",
                    f"Disposal {decision.get_decision_display().lower()}",
                    decision.actor,
                    decision.reason,
                    link=str(request.pk),
                    sort_id=str(decision.pk),
                )
            )
    for entry in specimen.field_values.filter(previous=None).select_related("actor", "definition"):
        items.append(
            HistoryItem(
                entry.recorded_at,
                entry.recorded_at,
                "field_recorded",
                "Specimen field recorded",
                entry.actor,
                entry.reason,
                changes=[(entry.definition.code, None, entry.display)],
                sort_id=str(entry.pk),
            )
        )
    for correction in Correction.objects.filter(specimen=specimen).select_related("actor"):
        changes = [
            (
                name if name.startswith("Field ") else name.replace("_", " ").capitalize(),
                correction.before.get(name),
                value["display"] if isinstance(value, dict) else value,
            )
            for name, value in correction.after.items()
        ]
        items.append(
            HistoryItem(
                correction.recorded_at,
                correction.recorded_at,
                "correction",
                "Annotation after disposal (record not changed)"
                if correction.annotation
                else "Specimen details corrected",
                correction.actor,
                correction.reason,
                changes=changes,
                sort_id=str(correction.pk),
            )
        )
    for identifier in SpecimenIdentifier.objects.filter(specimen=specimen).select_related(
        "kind", "recorded_by", "ended__actor"
    ):
        detail = f"{identifier.kind.name} {identifier.kind.code}: {identifier.value}"
        items.append(
            HistoryItem(
                identifier.recorded_at,
                identifier.recorded_at,
                "identifier_added",
                "Identifier added",
                identifier.recorded_by,
                "",
                detail,
                sort_id=str(identifier.pk),
            )
        )
        if identifier.ended_id:
            end = identifier.ended
            items.append(
                HistoryItem(
                    end.recorded_at,
                    end.recorded_at,
                    "identifier_ended",
                    "Identifier ended",
                    end.actor,
                    end.reason,
                    detail,
                    sort_id=str(end.pk),
                )
            )
    items.sort(key=lambda item: (item.at, item.recorded_at, item.sort_id))
    return tuple(items)


# --- related records -----------------------------------------------------------------------


def disposal_requests(specimen):
    occupancy = specimen.occupancy
    rows = list(
        DisposalRequest.objects.filter(specimen=specimen)
        .select_related("requested_by", "decision__actor", "execution__actor")
        .order_by("-recorded_at")
    )
    for row in rows:
        row.state = request_state(row, specimen, occupancy)
    return rows


DISPOSAL_FILTERS = {"q", "state", "category", "mine", "actor", "awaiting_me"}
DISPOSAL_STATES = ("pending", "approved", "stale", "rejected", "cancelled", "executed")
_CURRENT_REQUEST = Q(
    specimen_revision=F("specimen__revision"),
    occupancy_revision=F("specimen__occupancy__revision"),
)
_CURRENT_APPROVAL = Q(
    decision__approved_revision=F("specimen__revision"),
    decision__approved_occupancy_revision=F("specimen__occupancy__revision"),
)
DISPOSAL_STATE_FILTERS = {
    # Same meaning as services.request_state, expressed in SQL for lists and queues.
    "pending": Q(decision__isnull=True, execution__isnull=True) & _CURRENT_REQUEST,
    "approved": Q(decision__decision="approve", execution__isnull=True) & _CURRENT_APPROVAL,
    "stale": (Q(decision__isnull=True, execution__isnull=True) & ~_CURRENT_REQUEST)
    | (Q(decision__decision="approve", execution__isnull=True) & ~_CURRENT_APPROVAL),
    "rejected": Q(decision__decision="reject"),
    "cancelled": Q(decision__decision="cancel"),
    "executed": Q(execution__isnull=False),
}


def disposal_queryset(filters):
    """Disposal requests for the list and queues.

    filters: q (accession text), state (one of DISPOSAL_STATES), mine (requested by `actor`),
    awaiting_me (pending requests `actor` may approve: not requested by them), actor (a User,
    required by mine/awaiting_me). Each row gets `.state` from services.request_state when read
    through `with_states`.
    """
    if set(filters) - DISPOSAL_FILTERS:
        raise ValidationError("Unknown filter.", code="invalid")
    queryset = DisposalRequest.objects.select_related(
        "specimen__occupancy", "requested_by", "decision__actor", "execution"
    ).only(
        "recorded_at",
        "method",
        "destination",
        "category_code",
        "category_name",
        "specimen_revision",
        "occupancy_revision",
        "specimen__accession",
        "specimen__revision",
        "specimen__occupancy__revision",
        "requested_by__username",
        "requested_by__first_name",
        "requested_by__last_name",
        "decision__decision",
        "decision__approved_revision",
        "decision__approved_occupancy_revision",
        "decision__actor__username",
        "decision__actor__first_name",
        "decision__actor__last_name",
        "execution__id",
    )
    if filters.get("category"):
        queryset = queryset.filter(category_id=filters["category"])
    if text := (filters.get("q") or "").strip():
        queryset = queryset.filter(specimen__accession__icontains=text)
    if state := filters.get("state"):
        if state not in DISPOSAL_STATE_FILTERS:
            raise ValidationError("Unknown state.", code="invalid")
        queryset = queryset.filter(DISPOSAL_STATE_FILTERS[state])
    actor = filters.get("actor")
    if filters.get("mine"):
        queryset = queryset.filter(requested_by=actor)
    if filters.get("awaiting_me"):
        queryset = queryset.filter(DISPOSAL_STATE_FILTERS["pending"]).exclude(requested_by=actor)
    return queryset


def with_states(requests):
    """Attach `.state` to each DisposalRequest (an iterable already fetched)."""
    rows = list(requests)
    for row in rows:
        row.state = request_state(row, row.specimen, row.specimen.occupancy)
    return rows


# --- catalogues ----------------------------------------------------------------------------

CATALOGUE_FILTERS = {"active", "code", "name", "q"}
CATALOGUE_SORTS = {"code": ("code",), "name": ("name",)}
CATALOGUE_MODELS = {
    "participant": Participant,
    "collection": Collection,
    "disposal_category": DisposalCategory,
    "specimen_type": SpecimenType,
    "container_type": SpecimenContainerType,
    "unit": QuantityUnit,
    "specimen_field": SpecimenField,
    "identifier_kind": IdentifierKind,
    "collection_method": CollectionMethod,
    "additive": Additive,
    "processing_method": ProcessingMethod,
}
assert set(CATALOGUE_MODELS) == set(CATALOGUES)


REVIEW_HORIZON_DAYS = 60


def with_latest_review(collections):
    # A backdated review or a correction of an earlier one must not move a later deadline.
    latest = RetentionReview.objects.filter(
        collection=OuterRef("pk"), replacement__isnull=True
    ).order_by("-reviewed_on", "-sequence")
    return collections.annotate(
        last_reviewed_on=Subquery(latest.values("reviewed_on")[:1]),
        next_review_on=Subquery(latest.values("next_review_on")[:1]),
        review_outcome=Subquery(latest.values("outcome")[:1]),
    )


def catalogue_queryset(kind, filters, sort="code"):
    if kind not in CATALOGUE_MODELS:
        raise ValidationError("Unknown catalogue.", code="invalid")
    allowed = CATALOGUE_FILTERS | ({"review_due"} if kind == "collection" else set())
    if not isinstance(filters, dict) or set(filters) - allowed:
        raise ValidationError("Unknown filter.", code="invalid")
    descending = isinstance(sort, str) and sort.startswith("-")
    key = sort.removeprefix("-") if isinstance(sort, str) else None
    if key not in CATALOGUE_SORTS or (key == "name" and kind == "participant"):
        raise ValidationError("Unknown sort.", code="invalid")
    queryset = CATALOGUE_MODELS[kind].objects.all()
    if kind == "specimen_field":
        queryset = queryset.prefetch_related("specimen_types")
    if kind == "collection":
        queryset = with_latest_review(queryset)
        if filters.get("review_due"):
            queryset = queryset.filter(
                next_review_on__lte=tz.localdate() + timedelta(days=REVIEW_HORIZON_DAYS)
            )
    active = filters.get("active")
    if active not in (None, ""):
        if active not in (True, False, "true", "false"):
            raise ValidationError("Active must be true or false.", code="invalid")
        queryset = queryset.filter(is_active=active in (True, "true"))
    if text := str(filters.get("q") or "").strip():
        condition = Q(code__icontains=text)
        if kind != "participant":
            condition |= Q(name__icontains=text)
        queryset = queryset.filter(condition)
    if filters.get("code"):
        queryset = queryset.filter(code__icontains=str(filters["code"]).strip())
    if filters.get("name") and kind != "participant":
        queryset = queryset.filter(name__icontains=str(filters["name"]).strip())
    if kind == "container_type":
        queryset = queryset.select_related("capacity_unit")
    order = [("-" if descending else "") + f for f in CATALOGUE_SORTS[key]]
    return queryset.order_by(*order, "pk")


def locations_for(*, actor, specimens):
    """{specimen.pk: path dict or None} via storage's opaque keys."""
    keys = [s.occupancy_id for s in specimens]
    paths = storage_queries.locations(actor=actor, occupancy_ids=keys)
    return {s.pk: paths.get(s.occupancy_id) for s in specimens}
