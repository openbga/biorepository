"""Adapt the project scanner CSV to the audit's frozen grid."""

from storage.scanner_csv import MAX_UPLOAD_BYTES as MAX_UPLOAD_BYTES
from storage.scanner_csv import parse_scan


def parse_observations(upload, *, audit):
    """Return a complete position-id mapping without retaining or changing records."""
    labels = {position["label"]: position["id"] for position in audit.positions}
    observed = parse_scan(
        upload.read(MAX_UPLOAD_BYTES + 1), box_code=audit.box_code, labels=labels, audit=True
    )
    return {labels[label]: code for label, code in observed.items()}
