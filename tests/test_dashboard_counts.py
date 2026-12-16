"""Counts open their rows: every dashboard queue's number equals the rows its link shows.

Runs on the full synthetic demo, for every role and for named people who hold the disposal
approval and request decision permissions, so each queue is shown to someone.
"""

import os
import subprocess
import sys
from textwrap import dedent

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.db import connection, reset_queries
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from distribution.models import SpecimenRequest
from quality.models import Deviation
from specimens.models import Participant

pytestmark = pytest.mark.django_db

ROLES = ("admin", "manager", "technician", "viewer")


@pytest.fixture
def demo(monkeypatch, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", full=True, verbosity=0)


def decider(role):
    """A synthetic person in `role` who holds both explicit approval permissions."""
    user = User.objects.create_user(
        f"counts-{role}", f"counts-{role}@example.invalid", "test-password-729!"
    )
    user.groups.add(Group.objects.get(name=role))
    user.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="accounts",
            codename__in=("approve_disposal", "approve_distribution"),
        )
    )
    return user


def test_every_dashboard_count_equals_the_rows_its_link_shows(client, demo, staff):
    people = [User.objects.get(username=f"demo_{role}") for role in ROLES]
    manager, technician, viewer = (decider(role) for role in ("manager", "technician", "viewer"))
    manager_without_grants = staff("counts-manager-no-grants", "manager")
    people += [manager, technician, viewer, manager_without_grants]
    # A submitted request the manager created stays in the repository queue, outside their
    # personal decisions. The linked register must make the same distinction.
    submitted = SpecimenRequest.objects.filter(status=SpecimenRequest.Status.SUBMITTED)
    assert submitted.exists(), "the demo needs submitted requests for this check"
    submitted.filter(pk=submitted.first().pk).update(created_by=manager)
    checked, labels, mismatches = 0, set(), []
    for person in people:
        client.force_login(person)
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200, person.username
        dashboard = response.context
        queues = dashboard["queues"]
        if person == technician:
            decisions = next(s["rows"] for s in dashboard["sections"] if s["key"] == "decisions")
            assert {q["key"] for q in decisions} == {"disposal_awaiting", "request_decide"}
        if dashboard["page_title"] == "Repository status":
            check_status(client, response, disposal_grant=person == viewer)
        else:
            check_journey(client, dashboard, granted_technician=person == technician)
        if dashboard["page_title"] == "Manager dashboard":
            decisions = next(s["rows"] for s in dashboard["sections"] if s["key"] == "decisions")
            expected = {"excursion_review", "deviation_review"}
            if person.username == "demo_manager" or person == manager:
                expected.update({"request_decide", "disposal_awaiting"})
            assert {q["key"] for q in decisions} == expected
        for queue in queues:
            if not queue.get("url"):
                continue
            response = client.get(queue["url"])
            assert response.status_code == 200, (person.username, queue["label"], queue["url"])
            rows = response.context["page_obj"].paginator.count
            checked += 1
            labels.add(queue["label"])
            if rows != queue["count"]:
                mismatches.append(
                    f"{person.username}: {queue['label']} shows {queue['count']}, "
                    f"its list {queue['url']} has {rows} rows"
                )
    assert not mismatches, "\n".join(mismatches)
    # Every queue was shown to somebody, so none escaped the comparison.
    assert {
        "Requests awaiting my decision",
        "Disposal requests awaiting my approval",
        "Excursions awaiting my review",
        "Approved requests with allocations to pick",
        "My training due",
        "Returns awaiting review",
        "Withdrawals needing follow-up",
        "Collection reviews due within 60 days",
    } <= labels, sorted(labels)
    assert checked > 40

    # The dashboard's path bar census is the storage overview's: same units, same numbers.
    client.force_login(User.objects.get(username="demo_manager"))
    dashboard = client.get("/")
    overview = client.get("/storage/")
    assert dashboard.context["storage_census"], "the demo has active storage units"
    assert list(dashboard.context["storage_census"]) == list(overview.context["storage_census"])
    assert b"vr-census" in dashboard.content


def check_status(client, response, *, disposal_grant):
    page = response.context
    sections = {section["key"]: section for section in page["sections"]}
    assert set(sections) == {"waiting", "risks"}
    waiting = {row["key"]: row for row in sections["waiting"]["rows"]}
    expected = {
        "disposal_pending",
        "requests_submitted",
        "excursion_awaiting_review",
        "deviation_awaiting_review",
        "returns_review",
        "checked_out",
        "held",
    }
    if disposal_grant:
        expected.add("disposal_awaiting")
    assert set(waiting) == expected
    assert all(bool(row["oldest_at"]) == bool(row["count"]) for row in waiting.values())
    assert (
        waiting["requests_submitted"]["count"]
        == SpecimenRequest.objects.filter(status=SpecimenRequest.Status.SUBMITTED).count()
    )
    risks = {row["key"] for row in sections["risks"]["rows"]}
    assert risks == {
        "agreement_horizon",
        "consent_expiring",
        "training_assignment_overdue",
        "training_renewal_overdue",
        "maintenance_overdue",
        "open_excursions",
        "low_ln2",
    }
    assert page["capacity"]
    for unit in page["capacity"]:
        register = client.get(unit["url"])
        assert register.status_code == 200
        assert register.context["page_obj"].paginator.count == unit["free"]

    main = response.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]
    assert "<form" not in main and "<button" not in main
    assert "Specimen journey" not in main
    assert not any(code in main for code in Participant.objects.values_list("code", flat=True))
    assert not any(note in main for note in Deviation.objects.values_list("description", flat=True))


def check_journey(client, dashboard, *, granted_technician):
    """Single-list counts open that register. Separate queues never claim a combined count."""
    journey, queues = dashboard["journey"], dashboard["queues"]
    assert [stage["key"] for stage in journey] == [
        "receive",
        "store",
        "out",
        "distribute",
        "dispose",
    ]
    for stage in journey:
        assert all(any(q is queue for queue in queues) for q in stage["queues"]), stage["key"]
        if stage["key"] == "distribute" and dashboard["page_title"] == "Bench dashboard":
            keys = ["request_pick", "shipment_packed", "shipment_dispatched"]
            if granted_technician:
                keys.insert(0, "request_decide")
            assert [q["key"] for q in stage["queues"]] == keys
        if stage["key"] in ("distribute", "dispose") and len(stage["queues"]) != 1:
            assert stage["count"] is None and stage["url"] is None
        elif stage["url"]:
            register = client.get(stage["url"])
            assert register.status_code == 200
            assert register.context["page_obj"].paginator.count == stage["count"], stage["key"]


@pytest.mark.parametrize(
    ("roles", "home", "also_allowed"),
    [
        (("technician",), "bench-dashboard", ()),
        (("technician", "viewer"), "bench-dashboard", ("repository-status",)),
        (("manager", "technician"), "manager-dashboard", ("bench-dashboard",)),
        (("manager",), "manager-dashboard", ("bench-dashboard",)),
        (("viewer",), "repository-status", ()),
        (("admin",), "manager-dashboard", ("bench-dashboard", "repository-status")),
    ],
)
def test_dashboard_access_matches_navigation(client, staff, roles, home, also_allowed):
    person = staff("synthetic-operator", roles[0])
    for role in roles[1:]:
        person.groups.add(Group.objects.get_or_create(name=role)[0])
    client.force_login(person)
    landing = client.get("/")
    assert landing.status_code == 200
    assert all(section["empty"] for section in landing.context["sections"])
    assert b"Nothing waiting" in landing.content
    assert landing.context["page_documentation"]["id"] == f"core-{home}"
    obsolete = client.get(reverse("dashboard-overview"))
    assert obsolete.status_code == 302 and obsolete.url == reverse("dashboard")

    allowed = {home, *also_allowed}
    for route in ("bench-dashboard", "manager-dashboard", "repository-status"):
        direct = client.get(reverse(route))
        if route not in allowed:
            assert direct.status_code == 403
            continue
        assert direct.status_code == 200
        assert direct.context["page_documentation"]["id"] == f"core-{route}"
        assert {link["url"] for link in direct.context["dashboard_links"]} == {
            reverse(other) for other in allowed if other != route
        }
        if route == home:
            assert direct.context["page_title"] == landing.context["page_title"]
            assert direct.context["dashboard_links"] == landing.context["dashboard_links"]


@pytest.mark.parametrize("route", ["bench-dashboard", "manager-dashboard", "repository-status"])
def test_dashboard_refuses_accounts_without_an_active_repository_role(client, route):
    url = reverse(route)
    assert client.get(url).status_code == 302
    user = User.objects.create_superuser(
        "synthetic-root", "synthetic-root@example.invalid", "synthetic-test-password"
    )
    client.force_login(user)
    assert client.get("/").status_code == client.get(url).status_code == 403
    user.groups.add(Group.objects.get_or_create(name="technician")[0])
    user.is_active = False
    user.save()
    assert client.get(url).status_code == 302


def test_unavailable_bench_section_does_not_change_other_queues(client, staff, monkeypatch):
    from equipment import dashboard as equipment_dashboard

    def unavailable(user):
        # A genuine failed read must leave later reads usable even in an outer transaction.
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr(equipment_dashboard, "bench_work", unavailable)
    client.force_login(staff("bench-unavailable", "technician"))
    page = client.get("/")
    assert page.status_code == 200
    states = {s["key"]: s for s in page.context["sections"]}
    assert states["readings"]["error"] and not states["readings"]["rows"]
    assert states["training"]["rows"][0]["key"] == "my_training"
    assert states["risks"]["rows"]
    assert b"These queues could not be calculated" in page.content


@pytest.mark.parametrize(
    ("role", "module", "loader"),
    [
        ("manager", "quality.dashboard", "manager_decisions"),
        ("technician", "distribution.dashboard", "bench_decisions"),
    ],
)
def test_failed_decisions_leave_journey_unavailable(
    client, staff, monkeypatch, role, module, loader
):
    def unavailable(user):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr(f"{module}.{loader}", unavailable)
    client.force_login(staff("decisions-unavailable", role))
    page = client.get("/")
    assert page.status_code == 200
    sections = {s["key"]: s for s in page.context["sections"]}
    assert sections["decisions"]["error"] and not sections["decisions"]["rows"]
    assert sections["risks"]["rows"]
    if role == "manager":
        assert sections["followups"]["rows"] and not page.context["capacity_error"]
    assert page.context["journey_error"]
    assert b"The specimen journey could not be calculated" in page.content


def test_status_shows_failed_waiting_section_alongside_available_risks(client, staff, monkeypatch):
    def unavailable(user):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr("distribution.dashboard.status_waiting", unavailable)
    client.force_login(staff("status-unavailable", "viewer"))
    response = client.get("/")
    assert response.status_code == 200
    sections = {s["key"]: s for s in response.context["sections"]}
    assert sections["waiting"]["error"] and not sections["waiting"]["rows"]
    assert sections["risks"]["rows"] and not response.context["capacity_error"]
    assert b"These queues could not be calculated" in response.content


@pytest.mark.django_db(transaction=True)
def test_role_dashboard_query_counts_stay_flat_from_minimal_to_full_demo(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)

    def signed_in(role):
        client = Client()
        client.force_login(User.objects.get(username=f"demo_{role}"))
        assert client.get("/").status_code == 200  # warm the session and process-wide caches
        return client

    def measure(client, title):
        reset_queries()
        with CaptureQueriesContext(connection) as captured:
            response = client.get("/")
        assert response.status_code == 200 and response.context["page_title"] == title
        return response.context, len(captured)

    technician = signed_in("technician")
    supervisor = signed_in("manager")
    observer = signed_in("viewer")
    minimal, bench_before = measure(technician, "Bench dashboard")
    _, manager_before = measure(supervisor, "Manager dashboard")
    _, status_before = measure(observer, "Repository status")
    call_command("seed_demo", full=True, verbosity=0)
    full, bench_after = measure(technician, "Bench dashboard")
    manager, manager_after = measure(supervisor, "Manager dashboard")
    status, status_after = measure(observer, "Repository status")
    assert bench_before == bench_after == 44
    # Collection follow-ups check the manager role once and count the filtered register once.
    # All ended agreements share one grouped end-of-use query.
    assert manager_before == manager_after == 54
    assert status_before == status_after == 38
    assert all(not section.get("error") and not section["empty"] for section in status["sections"])
    assert status["capacity"] == manager["capacity"] and status["storage_census"]
    assert manager["capacity"] and manager["journey"] and not manager["journey_error"]
    assert all(not section.get("error") and not section["empty"] for section in manager["sections"])
    queues = {row["key"]: row for section in manager["sections"] for row in section["rows"]}
    assert any(k.startswith("shipment_end_use_") and q["count"] for k, q in queues.items())
    for key in (
        "request_unallocated",
        "deviation_review",
        "consent_expiring",
        "collection_reviews",
    ):
        assert queues[key]["count"] > 0
    assert all(not section.get("error") and not section["empty"] for section in full["sections"])
    assert len(full["recently_stored"]) == 5
    by_section = {s["key"]: s for s in full["sections"]}
    assert len(by_section["specimens"]["longest_checkouts"]) == 5
    minimal_specimens = next(s for s in minimal["sections"] if s["key"] == "specimens")
    assert len(minimal_specimens["longest_checkouts"]) < len(
        by_section["specimens"]["longest_checkouts"]
    )


@pytest.mark.django_db(transaction=True)
def test_optional_domains_can_be_absent_at_dashboard_startup(staff):
    user = staff("bench-partial-install", "technician")
    manager = staff("manager-partial-install", "manager")
    viewer = staff("viewer-partial-install", "viewer")
    # An already populated app registry retains imported model classes. Start Django fresh
    # against this test database to exercise URL loading as well as the rendered dashboard.
    probe = dedent("""
        import os
        import django
        from django.conf import settings
        settings.INSTALLED_APPS = [
            app for app in settings.INSTALLED_APPS if app not in {"quality", "distribution"}
        ]
        settings.DATABASES["default"]["NAME"] = os.environ["BENCH_TEST_DATABASE"]
        django.setup()
        from django.test import Client, override_settings
        from django.urls import get_resolver, reverse
        from accounts.models import User
        assert {"quality", "distribution"}.isdisjoint(get_resolver().namespace_dict)
        with override_settings(ALLOWED_HOSTS=["testserver"], SECURE_SSL_REDIRECT=False):
            client = Client()
            client.force_login(User.objects.get(pk=os.environ["BENCH_TEST_USER_PK"]))
            for route in ("dashboard", "bench-dashboard"):
                response = client.get(reverse(route))
                assert response.status_code == 200, route
                assert b'id="specimens"' in response.content
                assert b'id="training"' not in response.content
                assert b'id="distribution"' not in response.content
            client.force_login(User.objects.get(pk=os.environ["VIEWER_TEST_USER_PK"]))
            response = client.get(reverse("repository-status"))
            assert response.status_code == 200
            assert b'id="waiting"' in response.content and b'id="risks"' in response.content
            assert b'Excursions awaiting review' in response.content
            assert b'Deviations awaiting review' not in response.content.split(b'</main>', 1)[0]
            assert b'could not be calculated' not in response.content.split(b'</main>', 1)[0]
            client.force_login(User.objects.get(pk=os.environ["MANAGER_TEST_USER_PK"]))
            response = client.get(reverse("manager-dashboard"))
            assert response.status_code == 200
            assert b'id="decisions"' in response.content and b'id="capacity"' in response.content
            assert b'id="followups"' in response.content
            assert b'Collection reviews due' in response.content
            main = response.content.split(b'</main>', 1)[0]
            assert b'Approved requests with nothing allocated' not in main
            assert b"could not be calculated" not in response.content
    """)
    subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        env={
            **os.environ,
            "BENCH_TEST_DATABASE": connection.settings_dict["NAME"],
            "BENCH_TEST_USER_PK": str(user.pk),
            "MANAGER_TEST_USER_PK": str(manager.pk),
            "VIEWER_TEST_USER_PK": str(viewer.pk),
        },
    )
