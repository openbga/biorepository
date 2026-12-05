"""Correcting a recorded movement is for repository managers only.

A technician may relocate a stored specimen, but marking an earlier movement as corrected is a
correction of history and needs the admin or manager role, at the service and in the form.
"""

from datetime import datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from specimens import services
from specimens.models import CustodyEvent
from storage.models import MoveEvent, MoveMember

from .conftest import ago, occ_rev, place, register

pytestmark = pytest.mark.django_db

CORRECTS_LABEL = "This corrects a wrong movement"


def main(response):
    """The page body only: the page-help panel describes the control for every reader."""
    page = response.content.decode()
    start = page.index("<main")
    return page[start : page.index("</main>", start)]


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def stored(people, world):
    specimen = register(people["technician"], world)
    place(people["technician"], specimen, world.position("A1"))
    specimen.refresh_from_db()
    return specimen, MoveMember.objects.get(occupancy_id=specimen.occupancy_id).event


def relocate(actor, specimen, position, corrects=None, *, occurred_at=None):
    specimen.refresh_from_db()
    return services.relocate_specimen(
        actor=actor,
        specimen_id=specimen.pk,
        expected_revision=specimen.revision,
        expected_occupancy_revision=occ_rev(specimen),
        position_id=position.pk if position else None,
        occurred_at=occurred_at or ago(250),
        reason="Correct mistaken placement",
        corrects_id=corrects.pk if corrects else None,
    )


def test_technician_cannot_correct_a_movement_but_may_relocate(people, world):
    specimen, original = stored(people, world)
    before = (MoveEvent.objects.count(), CustodyEvent.objects.count(), occ_rev(specimen))
    for role in ("technician", "viewer"):
        with pytest.raises(PermissionDenied):
            relocate(people[role], specimen, world.position("A2"), corrects=original)
    assert (MoveEvent.objects.count(), CustodyEvent.objects.count(), occ_rev(specimen)) == before
    assert not MoveEvent.objects.filter(corrects=original).exists()
    relocate(people["technician"], specimen, world.position("A2"))  # an ordinary move is fine
    assert MoveEvent.objects.filter(kind="relocate").count() == 1


@pytest.mark.parametrize("role", ["manager", "admin"])
def test_manager_or_admin_records_the_correction(people, world, role):
    specimen, original = stored(people, world)
    relocate(people[role], specimen, world.position("A2"), corrects=original)
    correction = MoveEvent.objects.get(corrects=original)
    assert correction.kind == "correction" and correction.actor == people[role]


def test_a_relocation_always_ends_in_a_position(people, world):
    specimen, original = stored(people, world)
    with pytest.raises(ValidationError) as excinfo:
        relocate(people["manager"], specimen, None, corrects=original)
    assert "position_id" in excinfo.value.error_dict
    specimen.refresh_from_db()
    assert specimen.occupancy.position == world.position("A1")


def test_the_form_offers_the_correction_only_to_managers(client, people, world):
    specimen, original = stored(people, world)
    url = reverse("specimens:relocate", args=[specimen.pk])
    client.force_login(people["technician"])
    page = client.get(url)
    assert page.status_code == 200 and CORRECTS_LABEL not in main(page)
    # A crafted post naming the earlier movement records a plain relocation, never a correction.
    initial = page.context["form"].initial
    response = client.post(
        url,
        {
            "box": str(world.box.pk),
            "position_label": "A2",
            "corrects": str(original.pk),
            "occurred_at": timezone.localtime(ago(250)).strftime("%Y-%m-%dT%H:%M:%S"),
            "reason": "Moved to make room",
            "expected_revision": initial["expected_revision"],
            "expected_occupancy_revision": initial["expected_occupancy_revision"],
        },
    )
    assert response.status_code == 302
    assert not MoveEvent.objects.filter(corrects=original).exists()
    assert MoveEvent.objects.filter(kind="relocate").count() == 1

    client.force_login(people["manager"])
    assert CORRECTS_LABEL in main(client.get(url))


@pytest.mark.parametrize("same_instant", [False, True], ids=["repeated-hour", "identical-time"])
def test_same_route_moves_can_be_identified_before_and_after_correction(
    client, people, world, settings, same_instant
):
    settings.TIME_ZONE = "America/New_York"
    first = datetime.fromisoformat("2020-11-01T01:30:42.123456-04:00")
    second = first if same_instant else datetime.fromisoformat("2020-11-01T01:30:42.123456-05:00")
    manager = people["manager"]
    start = first - timedelta(minutes=5)
    specimen = register(
        manager,
        world,
        occurred_at=start,
        collected_at=start,
        processing_started_at=None,
        processing_completed_at=None,
        position=world.position("A1"),
    )
    relocate(manager, specimen, world.position("A2"), occurred_at=first)
    relocate(manager, specimen, world.position("A1"), occurred_at=first)
    relocate(manager, specimen, world.position("A2"), occurred_at=second)
    earlier, later = MoveEvent.objects.filter(
        kind="relocate", members__to_position=world.position("A2")
    ).order_by("recorded_at", "pk")
    url = reverse("specimens:relocate", args=[specimen.pk])
    client.force_login(manager)
    # Both trips have the same wall time, kind and route.
    with timezone.override("UTC"):
        page = client.get(url)
    form = page.context["form"]
    choices = dict(form.fields["corrects"].choices)
    for move, instant in [(earlier, first), (later, second)]:
        label = choices[str(move.pk)]
        assert instant.isoformat(sep=" ") in label
        assert move.get_kind_display() in label
        if same_instant:
            assert str(move.pk) in label
            assert (
                timezone.localtime(move.recorded_at, timezone.get_default_timezone()).isoformat(
                    sep=" "
                )
                in label
            )
        else:
            assert str(move.pk) not in label
        assert move.from_path["display"] in label and move.to_path["display"] in label

    response = client.post(
        url,
        {
            "box": world.box.pk,
            "position_label": "A3",
            "corrects": earlier.pk,
            "occurred_at": (second + timedelta(minutes=1)).isoformat(),
            "reason": "Corrected the first trip",
            "expected_revision": form.initial["expected_revision"],
            "expected_occupancy_revision": form.initial["expected_occupancy_revision"],
        },
    )
    assert response.status_code == 302
    assert MoveEvent.objects.get(kind="correction").corrects_id == earlier.pk
    remaining = dict(client.get(url).context["form"].fields["corrects"].choices)
    assert str(earlier.pk) not in remaining and str(later.pk) in remaining

    client.force_login(people["viewer"])
    with timezone.override("UTC"):
        detail = client.get(reverse("specimens:specimen-detail", args=[specimen.pk]))
    correction = next(
        item
        for item in detail.context["history"]
        if item.reason == "Corrected the first trip" and item.kind == "custody_relocate"
    )
    assert str(earlier.pk) in correction.detail
    assert choices[str(earlier.pk)] in correction.detail
    assert choices[str(later.pk)] not in correction.detail
    assert choices[str(earlier.pk)] in main(detail)
