"""Pull list: the specimens selected for retrieval in walking order, and its PDF.

A pull list is a printout before specimens are taken from storage, not a record: it changes no
specimen, position or custody. Each row says whether Record check-out would refuse the specimen
now and why (services.checkout_refusal); the check-out repeats every check under lock. Rows are in
the request pick list's walking order (storage.queries.walking_order), specimens not in storage
last. Only identifiers, type, amount, location and the refusal reason are printed (no
participant column).

The PDF is rendered with WeasyPrint from the application's template and stylesheet with escaped
data; external and file fetches are refused. Each successful render is recorded (OutputRecord
with the accessions and count, never the bytes) and audited in a short transaction of its own.
"""

import uuid
from dataclasses import dataclass
from pathlib import Path

from django.core.exceptions import ValidationError
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event
from core.models import Repository
from storage import queries as storage_queries

from .models import OutputRecord, Specimen
from .services import MAX_BATCH, OPERATE_ROLES, checkout_refusal

STYLESHEET = Path(__file__).resolve().parent / "pull_list.css"
TEMPLATE_VERSION = 1


@dataclass(frozen=True)
class PullRow:
    specimen: Specimen
    path: dict | None  # recorded path (storage.queries.locations), None when not in storage
    refusal: str  # why Record check-out refuses it now, or ""

    @property
    def checkout(self):
        """The open check-out when the specimen is out on an ordinary check-out, else None."""
        event = self.specimen.open_checkout
        return event if event is not None and event.kind == "check_out" else None


def pull_ids(values):
    """Validated specimen ids from repeated `id` parameters, in order, each once."""
    ids = []
    for value in values:
        try:
            ids.append(uuid.UUID(str(value)))
        except ValueError:
            raise ValidationError("A selected specimen does not exist.", code="invalid") from None
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ValidationError(
            "Select the specimens to pull on the Specimens register first.", code="required"
        )
    if len(ids) > MAX_BATCH:
        raise ValidationError(
            f"Select at most {MAX_BATCH} specimens for a pull list; {len(ids)} were selected.",
            code="invalid",
        )
    return ids


def pull_rows(*, actor, specimen_ids):
    """The selected specimens in walking order, each with its location and check-out refusal."""
    require_role(actor, *OPERATE_ROLES)
    ids = pull_ids(specimen_ids)
    specimens = list(
        Specimen.objects.filter(pk__in=ids).select_related(
            "specimen_type", "unit", "occupancy", "open_checkout__to_custodian"
        )
    )
    if len(specimens) != len(ids):
        raise ValidationError("A selected specimen does not exist.", code="invalid")
    paths = storage_queries.locations(
        actor=actor, occupancy_ids=[s.occupancy_id for s in specimens]
    )
    rows = [
        PullRow(
            specimen=s,
            path=paths.get(s.occupancy_id),
            refusal=checkout_refusal(s, s.occupancy),
        )
        for s in specimens
    ]
    rows.sort(key=lambda r: (storage_queries.walking_order(r.path), r.specimen.accession))
    return tuple(rows)


def _repository_name():
    repository = Repository.objects.filter(pk=1).only("name").first()
    return repository.name if repository else ""


def pull_list_context(*, actor, specimen_ids):
    rows = pull_rows(actor=actor, specimen_ids=specimen_ids)
    return {
        "rows": rows,
        "blocked_count": sum(1 for row in rows if row.refusal and not row.checkout),
        "out_count": sum(1 for row in rows if row.checkout),
        "repository_name": _repository_name(),
        "generated_at": timezone.localtime(),
    }


def _pdf(html):
    from weasyprint import CSS, HTML
    from weasyprint.urls import URLFetcher

    class DenyFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            raise ValueError("Pull lists cannot load external resources.")

    fetcher = DenyFetcher()
    stylesheet = CSS(string=STYLESHEET.read_text(), url_fetcher=fetcher)
    return HTML(string=html, url_fetcher=fetcher).write_pdf(stylesheets=[stylesheet])


def render_pull_list(*, actor, specimen_ids):
    """PDF bytes of the pull list. Audited; records no specimen movement or custody."""
    context = pull_list_context(actor=actor, specimen_ids=specimen_ids)
    pdf = _pdf(render_to_string("specimens/pdf/pull_list.html", context))
    accessions = [row.specimen.accession for row in context["rows"]]  # in printed order
    with transaction.atomic():
        record = OutputRecord.objects.create(
            kind=OutputRecord.Kind.PULL_LIST,
            actor=actor,
            count=len(accessions),
            details={
                "accessions": accessions,
                "not_available": context["blocked_count"],
                "checked_out": context["out_count"],
                "template_version": TEMPLATE_VERSION,
            },
        )
        record_event(
            actor=actor,
            action="specimens.pull_list_printed",
            obj=record,
            after={"count": len(accessions), "accessions": accessions},
            reason="Pull list generated (printing and retrieval are not recorded)",
        )
    return pdf
