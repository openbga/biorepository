"""Other identifiers on a specimen (product.md 9.1, part 1): identifier kinds, adding and ending
identifiers, database uniqueness, the top-bar lookup and the Specimens register. Synthetic data.
"""

import csv
import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from specimens import exports, queries, services
from specimens.models import (
    IdentifierEnd,
    IdentifierKind,
    OutputRecord,
    Specimen,
    SpecimenIdentifier,
)

from .conftest import ask_disposal, catalogue, codes, decide, execute, fresh, register, stored

pytestmark = pytest.mark.django_db


@pytest.fixture
def kinds(people):
    m = people["manager"]
    return {
        "barcode": catalogue(m, "identifier_kind", code="BARCODE", name="Container barcode"),
        "sender": catalogue(
            m, "identifier_kind", code="SENDER", name="Sender's identifier", unique_values=False
        ),
    }


def add(actor, specimen, kind, value):
    return services.add_identifier(
        actor=actor,
        specimen_id=specimen.pk,
        expected_revision=fresh(specimen).revision,
        kind_id=kind.pk,
        value=value,
    )


def end(actor, identifier, reason="Material moved to a new tube"):
    return services.end_identifier(
        actor=actor,
        identifier_id=identifier.pk,
        expected_revision=Specimen.objects.get(pk=identifier.specimen_id).revision,
        reason=reason,
    )


def login(client, user):
    client.force_login(user)
    return client


def main(response):
    page = response.content.decode()
    start = page.find("<main")
    return page[start : page.index("</main>", start)] if start >= 0 else page


# --- identifier kinds ------------------------------------------------------------------------


def test_only_admin_and_manager_define_identifier_kinds(people, client):
    for who in ("technician", "viewer", "nobody"):
        with pytest.raises(PermissionDenied):
            catalogue(people[who], "identifier_kind", code="BARCODE", name="Barcode")
        login(client, people[who])
        response = client.post(
            reverse("specimens:identifier-kind-create"),
            {"code": "BARCODE", "name": "Barcode", "unique_values": "on"},
        )
        assert response.status_code in (302, 403)
        assert not response.status_code == 302 or "login" in response.url
    assert not IdentifierKind.objects.exists()
    login(client, people["admin"])
    response = client.post(
        reverse("specimens:identifier-kind-create"),
        {"code": "barcode", "name": "Container barcode", "unique_values": "on"},
    )
    assert response.status_code == 302
    kind = IdentifierKind.objects.get()
    assert (kind.code, kind.unique_values) == ("BARCODE", True)
    event = AuditEvent.objects.get(action="specimens.identifier_kind_created")
    assert event.after["unique_values"] is True


def test_a_kind_in_use_keeps_its_code_and_unique_setting(people, world, kinds):
    m = people["manager"]
    specimen = register(people["technician"], world)
    barcode = kinds["barcode"]

    def change(**values):
        current = IdentifierKind.objects.get(pk=barcode.pk)
        return services.save_specimen_catalogue(
            actor=m,
            kind="identifier_kind",
            object_id=barcode.pk,
            expected_revision=current.revision,
            values=values,
            reason="Wording",
        )

    change(unique_values=False)  # unused: may change
    change(unique_values=True)
    add(people["technician"], specimen, barcode, "BC-0001")
    for values in ({"code": "TUBE-BARCODE"}, {"unique_values": False}):
        with pytest.raises(ValidationError) as caught:
            change(**values)
        assert codes(caught.value) == {"invalid_transition"}
    assert change(name="Tube barcode").name == "Tube barcode"  # the name may change


def test_identifier_kinds_list_and_export(client, people, kinds):
    login(client, people["viewer"])
    response = client.get(reverse("specimens:identifier-kind-list"))
    assert response.status_code == 200
    page = main(response)
    assert "Unique to one specimen" in page and "May repeat" in page
    assert reverse("specimens:identifier-kind-create") not in page  # viewers cannot add
    response = client.get(reverse("specimens:catalogue-export", args=["identifier_kind"]))
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    assert rows == [
        ["code", "name", "unique_values", "is_active"],
        ["BARCODE", "Container barcode", "yes", "yes"],
        ["SENDER", "Sender's identifier", "no", "yes"],
    ]
    assert OutputRecord.objects.get().details["catalogue"] == "identifier_kind"


# --- adding and ending -------------------------------------------------------------------------


def test_an_operating_role_adds_an_identifier_as_printed(people, world, kinds):
    specimen = register(people["technician"], world)
    revision = fresh(specimen).revision
    identifier = add(people["technician"], specimen, kinds["barcode"], "  Ab-0001 x  ")
    assert identifier.value == "Ab-0001 x"  # outer whitespace trimmed, case and inner text kept
    assert identifier.unique_values is True
    assert fresh(specimen).revision == revision + 1
    event = AuditEvent.objects.get(action="specimens.identifier_added")
    assert event.after["value"] == "Ab-0001 x" and event.object_id == str(specimen.pk)
    for who in ("viewer", "nobody"):
        with pytest.raises(PermissionDenied):
            add(people[who], specimen, kinds["sender"], "S-1")


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("   ", "required"),
        ("x" * 81, "invalid"),
        ("BC\t1", "invalid"),
        ("BC\n1", "invalid"),
        ("\u200b", "invalid"),
        ("BC\ufeff1", "invalid"),
        ("BC\u20601", "invalid"),
        ("BC\u20281", "invalid"),
        ("BC\u20291", "invalid"),
    ],
)
def test_identifier_values_are_checked(people, world, kinds, value, code):
    specimen = register(people["technician"], world)
    with pytest.raises(ValidationError) as caught:
        add(people["technician"], specimen, kinds["barcode"], value)
    assert codes(caught.value) == {code}
    assert add(people["technician"], specimen, kinds["barcode"], "x" * 80).value == "x" * 80


def test_an_inactive_kind_and_a_disposed_specimen_take_no_new_identifier(people, world, kinds):
    m, t = people["manager"], people["technician"]
    retired = catalogue(m, "identifier_kind", code="OLD", name="Old barcode")
    services.save_specimen_catalogue(
        actor=m,
        kind="identifier_kind",
        object_id=retired.pk,
        expected_revision=1,
        values={"is_active": False},
        reason="Retired",
    )
    specimen = stored(t, world)
    with pytest.raises(ValidationError) as caught:
        add(t, specimen, retired, "OLD-1")
    assert codes(caught.value) == {"invalid"}
    request = ask_disposal(t, specimen)
    decide(people["approver"], request)
    execute(t, request)
    with pytest.raises(ValidationError) as caught:
        add(t, specimen, kinds["barcode"], "BC-1")
    assert codes(caught.value) == {"invalid_transition"}


def test_a_unique_value_belongs_to_one_specimen_and_shared_kinds_may_repeat(people, world, kinds):
    t = people["technician"]
    one, two = register(t, world), register(t, world)
    add(t, one, kinds["barcode"], "BC-0001")
    with pytest.raises(ValidationError) as caught:
        add(t, two, kinds["barcode"], "BC-0001")
    assert codes(caught.value) == {"unique"}
    assert one.accession in caught.value.message_dict["value"][0]
    with pytest.raises(ValidationError, match="This specimen already"):
        add(t, one, kinds["barcode"], "BC-0001")
    add(t, two, kinds["barcode"], "bc-0001")  # compared exactly: another value
    add(t, one, kinds["sender"], "SITE-7")
    add(t, two, kinds["sender"], "SITE-7")  # values of this kind may repeat
    with pytest.raises(ValidationError) as caught:  # one current identifier per kind
        add(t, one, kinds["sender"], "SITE-8")
    assert codes(caught.value) == {"unique"}
    assert SpecimenIdentifier.objects.count() == 4


def test_the_database_refuses_a_second_current_value_of_a_unique_kind(people, world, kinds):
    """Not only the service: the partial unique index itself."""
    t = people["technician"]
    one, two = register(t, world), register(t, world)
    barcode = kinds["barcode"]
    SpecimenIdentifier.objects.create(
        specimen=one, kind=barcode, value="BC-9", unique_values=True, recorded_by=t
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        SpecimenIdentifier.objects.create(
            specimen=two, kind=barcode, value="BC-9", unique_values=True, recorded_by=t
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        SpecimenIdentifier.objects.create(
            specimen=two, kind=barcode, value=" BC-9", unique_values=True, recorded_by=t
        )  # outer whitespace is refused by the value check
    with pytest.raises(IntegrityError), transaction.atomic():
        SpecimenIdentifier.objects.create(
            specimen=two, kind=barcode, value="BC-9", unique_values=False, recorded_by=t
        )  # an incorrect copy of the kind's setting cannot bypass the partial index
    with pytest.raises(IntegrityError), transaction.atomic():
        IdentifierKind.objects.filter(pk=barcode.pk).update(unique_values=False)


def test_a_manager_ends_an_identifier_with_a_reason_and_it_stays_in_history(
    client, people, world, kinds
):
    t, m = people["technician"], people["manager"]
    specimen, other = register(t, world), register(t, world)
    identifier = add(t, specimen, kinds["barcode"], "BC-0001")
    with pytest.raises(PermissionDenied):
        end(t, identifier)
    with pytest.raises(ValidationError) as caught:
        end(m, identifier, reason="  ")
    assert codes(caught.value) == {"required"}
    end(m, identifier)
    identifier.refresh_from_db()
    assert identifier.ended.reason == "Material moved to a new tube"
    assert identifier.value == "BC-0001"  # nothing overwritten
    with pytest.raises(ValidationError) as caught:
        end(m, identifier)
    assert codes(caught.value) == {"invalid_transition"}
    event = AuditEvent.objects.get(action="specimens.identifier_ended")
    assert (event.before["value"], event.reason) == ("BC-0001", "Material moved to a new tube")
    history = queries.specimen_history(actor=people["viewer"], specimen_id=specimen.pk)
    titles = [(item.title, item.detail) for item in history if "identifier" in item.kind]
    assert titles == [
        ("Identifier added", "Container barcode BARCODE: BC-0001"),
        ("Identifier ended", "Container barcode BARCODE: BC-0001"),
    ]
    add(t, other, kinds["barcode"], "BC-0001")  # an ended value may be given to another tube
    add(t, specimen, kinds["barcode"], "BC-0002")  # and the specimen may carry a new one
    login(client, people["viewer"])
    page = main(client.get(reverse("specimens:specimen-detail", args=[specimen.pk])))
    assert "Material moved to a new tube" in page and "BC-0002" in page
    assert reverse("specimens:identifier-end", args=[identifier.pk]) not in page


def test_identifier_rows_can_only_be_ended_once_and_never_deleted(people, world, kinds):
    t = people["technician"]
    identifier = add(t, register(t, world), kinds["barcode"], "BC-0001")

    def refused(sql, params=()):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    table = "specimens_specimenidentifier"
    refused(f"UPDATE {table} SET value = 'BC-0002'")
    refused(f"DELETE FROM {table}")
    refused("DELETE FROM specimens_identifierkind")
    other = IdentifierEnd.objects.create(actor=people["manager"], reason="Other reason")
    refused(f"UPDATE {table} SET ended_id = %s, value = 'X'", [other.pk])
    end(people["manager"], identifier)
    refused(f"UPDATE {table} SET ended_id = NULL")
    refused(f"UPDATE {table} SET ended_id = %s", [other.pk])
    refused(f"UPDATE {table} SET value = 'X'")
    refused("UPDATE specimens_identifierend SET reason = 'Rewritten'")
    refused("DELETE FROM specimens_identifierend")
    assert SpecimenIdentifier.objects.get().value == "BC-0001"
    assert SpecimenIdentifier.objects.get().ended.reason == "Material moved to a new tube"


def test_stale_add_and_end_change_nothing(people, world, kinds):
    t, m = people["technician"], people["manager"]
    specimen = register(t, world)
    revision = fresh(specimen).revision
    identifier = add(t, specimen, kinds["barcode"], "BC-0001")
    with pytest.raises(ValidationError) as caught:
        services.add_identifier(
            actor=t,
            specimen_id=specimen.pk,
            expected_revision=revision,
            kind_id=kinds["sender"].pk,
            value="SITE-1",
        )
    assert codes(caught.value) == {"stale_revision"}
    with pytest.raises(ValidationError) as caught:
        services.end_identifier(
            actor=m, identifier_id=identifier.pk, expected_revision=revision, reason="Relabelled"
        )
    assert codes(caught.value) == {"stale_revision"}
    assert SpecimenIdentifier.objects.get().ended_id is None
    assert not IdentifierEnd.objects.exists()
    end(m, identifier)
    assert fresh(specimen).revision == revision + 2


def test_an_audit_failure_leaves_no_identifier(people, world, kinds, monkeypatch):
    t = people["technician"]
    specimen = register(t, world)

    def broken(**kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(services, "record_event", broken)
    with pytest.raises(RuntimeError):
        add(t, specimen, kinds["barcode"], "BC-0001")
    assert not SpecimenIdentifier.objects.exists()


# --- pages and roles ---------------------------------------------------------------------------


def test_add_and_end_pages_are_authorized_on_the_server(client, people, world, kinds):
    t = people["technician"]
    specimen = register(t, world)
    add_url = reverse("specimens:identifier-add", args=[specimen.pk])
    data = {
        "kind": kinds["barcode"].pk,
        "value": "BC-0001",
        "expected_revision": fresh(specimen).revision,
    }
    login(client, people["viewer"])
    assert client.get(add_url).status_code == 403
    assert client.post(add_url, data).status_code == 403
    assert not SpecimenIdentifier.objects.exists()
    login(client, t)
    response = client.post(add_url, data)
    assert response.status_code == 302
    identifier = SpecimenIdentifier.objects.get()
    page = main(client.get(reverse("specimens:specimen-detail", args=[specimen.pk])))
    assert "BC-0001" in page and add_url in page
    end_url = reverse("specimens:identifier-end", args=[identifier.pk])
    assert end_url not in page  # a technician cannot end it
    reason = {"reason": "Relabelled", "expected_revision": fresh(specimen).revision}
    assert client.get(end_url).status_code == 403
    assert client.post(end_url, reason).status_code == 403
    login(client, people["manager"])
    assert end_url in main(client.get(reverse("specimens:specimen-detail", args=[specimen.pk])))
    assert client.post(end_url, reason).status_code == 302
    assert SpecimenIdentifier.objects.get().ended_id


def test_the_add_form_keeps_input_and_shows_the_holder_of_a_unique_value(
    client, people, world, kinds
):
    t = people["technician"]
    one, two = register(t, world), register(t, world)
    add(t, one, kinds["barcode"], "BC-0001")
    login(client, t)
    response = client.post(
        reverse("specimens:identifier-add", args=[two.pk]),
        {"kind": kinds["barcode"].pk, "value": "BC-0001", "expected_revision": fresh(two).revision},
    )
    assert response.status_code == 422
    page = main(response)
    assert f"already on specimen {one.accession}" in page
    assert 'value="BC-0001"' in page


# --- the top-bar lookup ------------------------------------------------------------------------


def test_lookup_finds_by_identifier_with_the_specimen_id_first(client, people, world, kinds):
    t = people["technician"]
    one, two, three = (register(t, world) for _ in range(3))
    add(t, one, kinds["barcode"], "BC-0001")
    add(t, two, kinds["sender"], "SITE-7")
    add(t, three, kinds["sender"], "SITE-7")
    add(t, two, kinds["barcode"], three.accession)  # a value that is another specimen's ID
    login(client, people["viewer"])
    lookup = reverse("specimens:lookup")
    assert client.get(lookup, {"q": "BC\x001"}, follow=True).status_code == 200

    response = client.get(lookup, {"q": " BC-0001 "})
    assert response.url == reverse("specimens:specimen-detail", args=[one.pk])
    response = client.get(lookup, {"q": three.accession})
    assert response.url == reverse("specimens:specimen-detail", args=[three.pk])
    response = client.get(lookup, {"q": "bc-0001"}, follow=True)  # compared exactly
    assert "No specimen has the ID or identifier bc-0001." in main(response)

    response = client.get(lookup, {"q": "SITE-7"})
    assert response.url == reverse("specimens:specimen-list", query={"identifier": "SITE-7"})
    page = main(client.get(response.url))
    assert one.accession not in page
    assert two.accession in page and three.accession in page


def test_an_ended_identifier_is_not_found_by_the_lookup(client, people, world, kinds):
    t = people["technician"]
    specimen = register(t, world)
    end(people["manager"], add(t, specimen, kinds["barcode"], "BC-0001"))
    assert queries.lookup_specimens(actor=people["viewer"], text="BC-0001") == []
    login(client, people["viewer"])
    response = client.get(reverse("specimens:lookup"), {"q": "BC-0001"})
    assert response.url == reverse("specimens:specimen-list", query={"q": "BC-0001"})
    with pytest.raises(PermissionDenied):
        queries.lookup_specimens(actor=people["nobody"], text="BC-0001")


# --- the Specimens register --------------------------------------------------------------------


def test_register_search_column_and_export_cover_current_identifiers(client, people, world, kinds):
    t = people["technician"]
    one, two, three = (register(t, world) for _ in range(3))
    add(t, one, kinds["barcode"], "BC-0001")
    add(t, one, kinds["sender"], "SITE-7")
    end(people["manager"], add(t, two, kinds["barcode"], "BC-0002"))

    def found(**filters):
        return set(queries.specimen_queryset(filters).values_list("pk", flat=True))

    assert found(q="bc-000") == {one.pk}  # search: part of a current value, any capitals
    assert found(identifier="SITE-7") == {one.pk}
    assert found(identifier="SITE") == set()
    assert found(identifier="BC-0002") == set()  # ended

    login(client, people["viewer"])
    page = main(client.get(reverse("specimens:specimen-list")))
    assert 'data-vr-col="identifiers"' in page and "BC-0001" in page
    assert "BC-0002" not in page

    content = exports.export_specimens(actor=people["viewer"], filters={}).decode()
    rows = {row["accession"]: row for row in csv.DictReader(io.StringIO(content))}
    header = next(csv.reader(io.StringIO(content)))
    assert header[-2:] == ["identifier_BARCODE", "identifier_SENDER"]
    assert (
        rows[one.accession]["identifier_BARCODE"],
        rows[one.accession]["identifier_SENDER"],
    ) == (
        "BC-0001",
        "SITE-7",
    )
    assert rows[two.accession]["identifier_BARCODE"] == ""  # ended
    assert rows[three.accession]["identifier_SENDER"] == ""


@pytest.mark.parametrize("text", ["True", "all", "SYN  1"])
def test_identifier_filter_preserves_literal_text(client, people, world, kinds, text):
    specimen = register(people["technician"], world)
    add(people["technician"], specimen, kinds["barcode"], text)
    login(client, people["viewer"])
    page = client.get(reverse("specimens:specimen-list"), {"identifier": text})
    assert page.context["active_filters"][0]["value"] == text
    assert specimen.accession in main(page)


def test_scans_are_never_truncated_before_validation():
    from specimens.forms import IdentifierForm
    from specimens.list_forms import SpecimenFilter

    value = "S" * 79 + "1"
    for field in (IdentifierForm.base_fields["value"], SpecimenFilter.base_fields["identifier"]):
        assert "maxlength" not in field.widget.attrs
        assert field.clean(" " + value) == value
        with pytest.raises(ValidationError):
            field.clean(value + "2")
