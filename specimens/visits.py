"""Study visits offered by distribution, keyed by the current collection link."""

from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError


@dataclass(frozen=True)
class Visit:
    id: UUID
    revision: int
    code: str
    name: str
    study: str

    @property
    def token(self):
        return f"{self.id}:{self.revision}"


# As with incoming shipments, distribution registers the reader in AppConfig.ready.
READERS = []


def choices(actor, collection_ids=None):
    if not READERS:
        return {}
    return READERS[0](actor, collection_ids)


def resolve(options, visit_id, revision, label):
    """Validate a new selection, never infer a visit from an existing free-text label."""
    if visit_id is not None:
        for visit in options:
            if visit.id == visit_id and visit.revision == revision:
                if label:
                    raise ValidationError(
                        {"visit_label": "Leave blank when choosing a study visit."}
                    )
                return visit.name
        raise ValidationError(
            {"visit_id": "Choose a current visit for this collection. Check the study."}
        )
    if label and options:
        raise ValidationError(
            {"visit_label": "Choose a study visit for this collection or leave both fields blank."}
        )
    return label
