import csv
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections
from django.urls import reverse

from core.models import AuditEvent
from specimens import rack_scan, services
from specimens.models import CustodyEvent, Hold
from storage import services as storage

from .conftest import ago, catalogue, check_out, fresh, place, register
from .test_store import block, position_of

pytestmark = pytest.mark.django_db

FILENAME = "synthetic-scan.csv"
SCAN_EVENT = "specimens.rack_scan_applied"


def upload(box, codes):
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(["box", "position", "state", "accession"])
    for label in box.positions.values_list("label", flat=True):
        code = codes.get(label, "")
        writer.writerow([box.code, label, "accession" if code else "empty", code])
    return SimpleUploadedFile(FILENAME, text.getvalue().encode())


def identifier(actor, specimen, kind, value):
    services.add_identifier(
        actor=actor,
        specimen_id=specimen.pk,
        expected_revision=fresh(specimen).revision,
        kind_id=kind.pk,
        value=value,
    )


def confirm(actor, box, review, **kwargs):
    return rack_scan.save(
        actor=actor,
        box_id=box.pk,
        review=review,
        recipient_id=kwargs.get("recipient_id", actor.pk),
        thaw_answers=kwargs.get("thaw_answers", {}),
    )


def test_upload_review_and_atomic_save(client, people, world):
    tech = people["technician"]
    other = people["technician2"]
    kind = catalogue(people["manager"], "identifier_kind", code="TUBE", name="Tube barcode")
    new = register(tech, world)
    away = register(tech, world, position=world.position("C3", world.box2))
    out = register(tech, world, position=world.position("C1"))
    recorded = register(tech, world, position=world.position("B1"))
    register(tech, world, position=world.position("B2"))
    blocked = register(tech, world)
    block(people["manager"], world.position("B3"))
    check_out(tech, out, other)
    identifier(tech, new, kind, "SYNTHETIC-TUBE-01")
    scan = upload(
        world.box,
        {
            "A1": "SYNTHETIC-TUBE-01",
            "A2": out.accession,
            "A3": away.accession,
            "B1": recorded.accession,
            "B3": blocked.accession,
            "C3": "SYNTHETIC-UNKNOWN",
        },
    )
    digest = hashlib.sha256(scan.read()).hexdigest()
    scan.seek(0)
    client.force_login(tech)
    url = reverse("specimens:rack-scan", args=[world.box.pk])
    box_url = reverse("storage:box-detail", args=[world.box.pk])
    assert url in client.get(box_url).text
    response = client.post(url, {"scanner_file": scan})
    assert response.status_code == 200
    assert [row.outcome for row, _ in response.context["rows"]] == [
        "Store",
        "Check in",
        "Recorded elsewhere",
        "Already recorded here",
        "Recorded specimen missing",
        "Position blocked",
        "Empty",
        "Empty",
        "Unknown code",
    ]
    assert world.box2.code in response.text
    assert "Start a box audit" in response.text
    token = response.context["form"]["review"].value()
    assert position_of(new) is None
    assert not AuditEvent.objects.filter(action=SCAN_EVENT).exists()

    response = client.post(url, {"review": token, "recipient": other.pk})
    assert response.status_code == 422
    assert "thaw_3" in response.context["form"].errors
    assert position_of(new) is None
    shared = {
        "review": token,
        "recipient": other.pk,
        "thaw_all": "yes",
        "action": "apply_thaw",
    }
    response = client.post(url, shared)
    assert response.context["form"]["thaw_3"].value() == "yes"
    assert position_of(out) is None

    response = client.post(url, {"review": token, "recipient": other.pk, "thaw_3": "yes"})
    assert response.status_code == 302
    assert response.url == box_url
    assert position_of(new).label == "A1"
    assert position_of(out).label == "A2"
    assert position_of(away).box_id == world.box2.pk
    assert position_of(blocked) is None
    stored = new.custody.get(kind=CustodyEvent.Kind.PLACE)
    checked = out.custody.get(kind=CustodyEvent.Kind.CHECK_IN)
    assert stored.reason == f"Scanner CSV {FILENAME}, row 2."
    assert checked.reason == f"Scanner CSV {FILENAME}, row 3."
    assert checked.to_custodian == other
    assert checked.thaw_observed is True
    event = AuditEvent.objects.get(action=SCAN_EVENT)
    assert event.actor == tech
    assert event.object_id == str(world.box.pk)
    assert event.after == {
        "file_name": FILENAME,
        "sha256": digest,
        "row_count": 9,
        "stored": 1,
        "checked_in": 1,
    }
    assert client.post(url, {"review": token}).status_code == 409
    assert AuditEvent.objects.filter(action=SCAN_EVENT).count() == 1


def test_identifier_priority_repeated_kinds_ambiguity_and_duplicate_tube(people, world):
    tech, manager = people["technician"], people["manager"]
    first, second = (register(tech, world) for _ in range(2))
    tubes = catalogue(manager, "identifier_kind", code="TUBE", name="Tube barcode")
    senders = catalogue(manager, "identifier_kind", code="SENDER", name="Sender tube code")
    repeats = catalogue(
        manager, "identifier_kind", code="LOT", name="Lot label", unique_values=False
    )
    identifier(tech, second, tubes, first.accession.lower())
    identifier(tech, first, repeats, "SYNTHETIC-LOT")
    identifier(tech, first, tubes, "SYNTHETIC-CONFLICT")
    identifier(tech, second, senders, "SYNTHETIC-CONFLICT")

    codes = {"A1": first.accession.lower(), "A2": "SYNTHETIC-LOT", "A3": "SYNTHETIC-CONFLICT"}
    rows, _ = rack_scan.preview(actor=tech, box_id=world.box.pk, upload=upload(world.box, codes))
    assert [(row.outcome, row.specimen) for row in rows[:3]] == [
        ("Store", first),
        ("Unknown code", None),
        ("Ambiguous code", None),
    ]
    case_a, case_b = (register(tech, world) for _ in range(2))
    identifier(tech, case_a, tubes, "SYNTHETIC-CASE")
    identifier(tech, case_b, tubes, "synthetic-case")
    rows, _ = rack_scan.preview(
        actor=tech,
        box_id=world.box.pk,
        upload=upload(world.box, {"A1": "SYNTHETIC-CASE", "A2": "synthetic-case"}),
    )
    assert [row.specimen for row in rows[:2]] == [case_a, case_b]

    codes["A3"] = second.accession
    codes["B1"] = first.accession.lower().replace("-", "", 1)
    identifier(tech, first, senders, codes["B1"])
    with pytest.raises(ValidationError, match=r"Row 5: .* also matches row 2"):
        rack_scan.preview(actor=tech, box_id=world.box.pk, upload=upload(world.box, codes))


def test_malformed_and_tampered_preview_leave_inventory_unchanged(client, people, world):
    tech = people["technician"]
    url = reverse("specimens:rack-scan", args=[world.box.pk])
    client.force_login(tech)
    invalid = SimpleUploadedFile(
        FILENAME, b'box,position,state,accession\r\nBOX-001,A1,accession,broken"quote'
    )
    response = client.post(url, {"scanner_file": invalid})
    assert response.status_code == 422
    assert "Row 2" in response.text
    response = client.post(url, {"review": "invalid"})
    assert response.status_code == 422
    assert "This preview is invalid" in response.text
    assert not AuditEvent.objects.filter(action=SCAN_EVENT).exists()


@pytest.mark.parametrize("role", ["viewer", "nobody"])
def test_scan_rejects_nonoperators(client, people, role, world):
    client.force_login(people[role])
    url = reverse("specimens:rack-scan", args=[world.box.pk])
    assert client.get(url).status_code == 403
    assert client.post(url, {"scanner_file": upload(world.box, {})}).status_code == 403
    if role == "viewer":
        assert url not in client.get(reverse("storage:box-detail", args=[world.box.pk])).text


@pytest.mark.parametrize("change", ["hold", "claim", "claim_then_release"])
def test_changed_specimen_or_position_refuses_entire_scan(people, world, change):
    tech = people["technician"]
    first, second = (register(tech, world) for _ in range(2))
    scan = upload(world.box, {"A1": first.accession, "A2": second.accession})
    _, review = rack_scan.preview(actor=tech, box_id=world.box.pk, upload=scan)
    if change == "hold":
        services.place_hold(
            actor=tech,
            specimen_id=second.pk,
            expected_revision=second.revision,
            scope=Hold.Scope.USE,
            occurred_at=ago(30),
            reason="Synthetic processing hold",
        )
    else:
        occupant = place(tech, register(tech, world), world.position("A2"))
        if change == "claim_then_release":
            check_out(tech, occupant, tech)
    with pytest.raises(ValidationError, match="Row 3, position A2"):
        confirm(tech, world.box, review)
    assert position_of(first) is None
    assert position_of(second) is None
    assert not AuditEvent.objects.filter(action=SCAN_EVENT).exists()


def test_checkin_failure_rolls_back_prior_store(people, world):
    tech = people["technician"]
    new = register(tech, world)
    out = register(tech, world, position=world.position("C1"))
    check_out(tech, out, tech)
    scan = upload(world.box, {"A1": new.accession, "A2": out.accession})
    _, review = rack_scan.preview(actor=tech, box_id=world.box.pk, upload=scan)
    with pytest.raises(ValidationError, match="Choose a staff member"):
        confirm(tech, world.box, review, recipient_id=None, thaw_answers={3: True})
    assert position_of(new) is None
    assert not new.custody.filter(kind=CustodyEvent.Kind.PLACE).exists()
    assert fresh(out).open_checkout_id
    assert not AuditEvent.objects.filter(action=SCAN_EVENT).exists()


def test_preview_rejects_more_than_200_changes(people, world):
    tech, manager = people["technician"], people["manager"]
    grid = storage.save_storage_catalogue(
        actor=manager,
        kind="container_type",
        object_id=None,
        expected_revision=None,
        values={
            "code": "GRID-15X15",
            "name": "15 × 15",
            "rows": 15,
            "columns": 15,
            "label_scheme": "alpha_numeric",
            "fill_order": "row_major",
        },
        reason="",
    )
    box = storage.create_box(
        actor=manager,
        node_id=world.shelf2.pk,
        code="SYNTHETIC-LARGE",
        name="Large box",
        slot=1,
        container_type_id=grid.pk,
    )
    codes = {
        label: register(tech, world).accession
        for label in box.positions.values_list("label", flat=True)[:201]
    }
    with pytest.raises(ValidationError, match="would change 201 specimens"):
        rack_scan.preview(actor=tech, box_id=box.pk, upload=upload(box, codes))


@pytest.mark.django_db(transaction=True)
def test_two_scans_competing_for_a_position_have_one_winner(people, world):
    tech = people["technician"]
    specimens = [register(tech, world) for _ in range(2)]
    reviews = [
        rack_scan.preview(
            actor=tech, box_id=world.box.pk, upload=upload(world.box, {"A1": s.accession})
        )[1]
        for s in specimens
    ]
    start = Barrier(2)

    def apply(review):
        close_old_connections()
        try:
            start.wait(timeout=10)
            return confirm(tech, world.box, review)
        except ValidationError as exc:
            assert "Row 2, position A1" in str(exc)
            return None
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(apply, reviews))
    assert outcomes.count((1, 0)) == 1
    assert sum(position_of(s) is not None for s in specimens) == 1
    assert AuditEvent.objects.filter(action=SCAN_EVENT).count() == 1
