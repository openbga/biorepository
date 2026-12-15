"""Validate participant and consent files, then commit under the single-entry lock."""

import csv
import hashlib
import io
from datetime import timedelta
from pathlib import PurePath

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.roles import require_role
from core.audit import record_event
from specimens import services as specimen_services
from specimens.models import Participant
from storage import services as storage

from . import consent_imports, services
from .models import ImportedConsent, ImportedParticipant, ParticipantImport, ParticipantImportCommit
from .services import MANAGE_ROLES

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1000
EXPIRY = timedelta(hours=24)
PARTICIPANT_CODE = "participant_code"


def _file_error(message):
    return ValidationError({"file": ValidationError(message, code="invalid_import")})


def _read(content, kind):
    if not isinstance(content, bytes) or len(content) > MAX_BYTES:
        raise _file_error("Upload a CSV file up to 2 MiB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _file_error("Save the file as UTF-8 CSV and upload it again.") from None
    if "\x00" in text:
        raise _file_error("Remove null characters and upload the file again.")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
        if kind == ParticipantImport.Kind.CONSENT:
            consent_imports.check_header(header or [])
        elif header != [PARTICIPANT_CODE]:
            raise _file_error("Use just one column with the heading participant_code.")
        records = []
        while True:
            line = reader.line_num + 1
            fields = next(reader, None)
            if fields is None:
                break
            if not fields:
                continue
            if len(records) >= MAX_ROWS:
                raise _file_error("Split the file into files of at most 1,000 rows.")
            records.append((line, fields))
    except csv.Error:
        raise _file_error(f"Check the CSV format near row {reader.line_num}.") from None
    if not records:
        raise _file_error("Include at least one data row after the header.")
    return header, records


def _participants(records):
    rows, errors, seen = [], [], {}
    for line, fields in records:
        row = {"line": line}
        rows.append(row)
        if len(fields) != 1:
            message = "Use one column only."
        else:
            try:
                code = specimen_services.normalize_code(fields[0])
            except ValidationError as exc:
                message = exc.messages[0]
            else:
                row["code"] = code
                if code not in seen:
                    seen[code] = line
                    continue
                message = f"Repeated code. First seen on row {seen[code]}."
        errors.append({"line": line, "column": PARTICIPANT_CODE, "message": message})
    present = Participant.objects.in_bulk(seen, field_name="code")
    for row in rows:
        if participant := present.get(row.get("code")):
            row["present_id"] = str(participant.pk)
    return rows, errors


def validate_file(*, actor, content, filename, kind=ParticipantImport.Kind.PARTICIPANTS):
    require_role(actor, *MANAGE_ROLES)
    if kind not in ParticipantImport.Kind.values:
        raise _file_error("Choose Participants or Consent records.")
    name = PurePath(str(filename).replace("\\", "/")).name
    if not name.lower().endswith(".csv") or not name.isprintable() or len(name) > 255:
        raise _file_error("Choose a .csv file with a printable name of up to 255 characters.")
    header, records = _read(content, kind)
    if kind == ParticipantImport.Kind.CONSENT:
        rows, errors = consent_imports.validate_rows(actor, header, records)
    else:
        rows, errors = _participants(records)
    now = timezone.now()
    digest = hashlib.sha256(content).hexdigest()
    with transaction.atomic():
        batch = ParticipantImport.objects.create(
            kind=kind,
            filename=name,
            sha256=digest,
            actor=actor,
            recorded_at=now,
            expires_at=now + EXPIRY,
            row_count=len(rows),
            rows=rows,
            errors=errors,
        )
        record_event(
            actor=actor,
            action="distribution.participant_import_validated",
            obj=batch,
            after={"kind": batch.kind, "rows": len(rows), "errors": len(errors), "sha256": digest},
            reason="File validated",
        )
    return batch


def _commit_participants(actor, batch, commit):
    present = Participant.objects.in_bulk([row["code"] for row in batch.rows], field_name="code")
    links = []
    for row in batch.rows:
        participant = present.get(row["code"])
        already_exists = participant is not None
        if row.get("present_id") and str(getattr(participant, "pk", "")) != row["present_id"]:
            raise ValidationError(
                f"Row {row['line']} · participant_code changed. Validate the file again.",
                code="stale_revision",
            )
        if not participant:
            try:
                participant = specimen_services.save_specimen_catalogue(
                    actor=actor,
                    kind="participant",
                    object_id=None,
                    expected_revision=None,
                    values={"code": row["code"]},
                    reason=commit.reason,
                )
            except ValidationError as exc:
                raise ValidationError(
                    f"Row {row['line']} · participant_code · {exc.messages[0]}",
                    code="invalid_import",
                ) from exc
        links.append(
            ImportedParticipant(
                commit=commit,
                row=row["line"],
                participant=participant,
                present=already_exists,
            )
        )
    ImportedParticipant.objects.bulk_create(links)
    return sum(not link.present for link in links)


def _commit_consents(actor, batch, commit):
    links = []
    for line, values in consent_imports.records_to_create(actor, batch.rows):
        try:
            record = services.record_consent(
                actor=actor, expected_revision=None, reason=commit.reason, **values
            )
        except ValidationError as exc:
            field = next(iter(getattr(exc, "error_dict", {})), "participant_code")
            raise ValidationError(
                f"Row {line} · {field} · {exc.messages[0]}", code="invalid_import"
            ) from exc
        links.append(ImportedConsent(commit=commit, row=line, record=record))
    ImportedConsent.objects.bulk_create(links)
    return len(links)


@storage.operation()
def commit_file(*, actor, batch_id, expected_sha256, reason):
    require_role(actor, *MANAGE_ROLES)
    reason = storage.need_reason(reason)
    storage.lock_gate()
    batch = ParticipantImport.objects.select_for_update().get(pk=batch_id)
    if batch.kind not in ParticipantImport.Kind.values:
        raise ValidationError("This file kind is not supported.", code="invalid_import")
    if expected_sha256 != batch.sha256:
        raise ValidationError("Check which file you validated.", code="invalid_import")
    now = timezone.now()
    state = batch.state_at(now)
    if state != "Ready":
        messages = {
            "Committed": "This file was already committed.",
            "Expired": "Validation expired after 24 hours. Upload the file again.",
            "Errors": "Correct the errors and validate the file again.",
        }
        raise ValidationError(messages[state], code="invalid_import")
    commit = ParticipantImportCommit.objects.create(
        batch=batch,
        actor=actor,
        reason=reason,
        recorded_at=now,
    )
    if batch.kind == ParticipantImport.Kind.CONSENT:
        created = _commit_consents(actor, batch, commit)
    else:
        created = _commit_participants(actor, batch, commit)
    record_event(
        actor=actor,
        action="distribution.participant_import_committed",
        obj=batch,
        after={
            "kind": batch.kind,
            "rows": batch.row_count,
            "created": created,
            "present": batch.row_count - created,
            "sha256": batch.sha256,
        },
        reason=reason,
    )
    return commit
