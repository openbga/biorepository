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
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from distribution.models import SpecimenRequest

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


def test_every_dashboard_count_equals_the_rows_its_link_shows(client, demo):
    people = [User.objects.get(username=f"demo_{role}") for role in ROLES]
    deciders = [decider(role) for role in ("manager", "technician")]
    people += deciders
    # A submitted request the manager created: their decision queue must leave it out, and so
    # must the list the queue links to.
    submitted = SpecimenRequest.objects.filter(status=SpecimenRequest.Status.SUBMITTED)
    assert submitted.exists(), "the demo needs submitted requests for this check"
    submitted.filter(pk=submitted.first().pk).update(created_by=deciders[0])
    checked, labels, mismatches, journey_checks = 0, set(), [], 0
    for person in people:
        client.force_login(person)
        # A technician with explicit decision permissions reaches those queues on the overview.
        route = "dashboard-overview" if person == deciders[1] else "dashboard"
        dashboard = client.get(reverse(route)).context
        queues = dashboard["queues"]
        if person == deciders[1]:
            assert {"disposal_awaiting", "request_decide"} <= {q.get("key") for q in queues}
        journey_checks += check_journey(client, person, dashboard, mismatches)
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
    } <= labels, sorted(labels)
    assert checked > 40

    # The dashboard's path bar census is the storage overview's: same units, same numbers.
    client.force_login(User.objects.get(username="demo_manager"))
    dashboard = client.get("/")
    overview = client.get("/storage/")
    assert dashboard.context["storage_census"], "the demo has active storage units"
    assert list(dashboard.context["storage_census"]) == list(overview.context["storage_census"])
    assert b"vr-census" in dashboard.content
    assert journey_checks >= len(people) * 3


def check_journey(client, person, dashboard, mismatches):
    """Each journey stage that links opens as many rows as it counts (Receive, Store, Check out);
    Distribute and Dispose count the sum of their queues, which are the dashboard's own."""
    journey, queues = dashboard["journey"], dashboard["queues"]
    assert [stage["key"] for stage in journey] == [
        "receive",
        "store",
        "out",
        "distribute",
        "dispose",
    ]
    checks = 0
    for stage in journey:
        assert all(any(q is queue for queue in queues) for q in stage["queues"]), stage["key"]
        if stage["key"] == "distribute" and dashboard["page_title"] == "Bench dashboard":
            assert stage["count"] is None and stage["url"] is None
            assert [q["key"] for q in stage["queues"]] == [
                "request_pick",
                "shipment_packed",
                "shipment_dispatched",
            ]
        elif stage["key"] in ("distribute", "dispose"):
            total = sum(q["count"] for q in stage["queues"])
            if stage["count"] != total:
                mismatches.append(
                    f"{person.username}: journey {stage['key']} {stage['count']} "
                    f"is not the sum of its queues ({total})"
                )
        elif stage["url"]:
            rows = client.get(stage["url"]).context["page_obj"].paginator.count
            if rows != stage["count"]:
                mismatches.append(
                    f"{person.username}: journey {stage['key']} shows "
                    f"{stage['count']}, its list {stage['url']} has {rows} rows"
                )
        checks += 1
    return checks


@pytest.mark.parametrize(
    ("roles", "home", "opens_bench"),
    [
        (("technician",), "Bench dashboard", True),
        (("technician", "viewer"), "Bench dashboard", True),
        (("manager", "technician"), "Dashboard", True),
        (("manager",), "Dashboard", True),
        (("viewer",), "Dashboard", False),
        (("admin",), "Dashboard", True),
    ],
)
def test_dashboard_access_matches_navigation(client, staff, roles, home, opens_bench):
    person = staff("synthetic-operator", roles[0])
    for role in roles[1:]:
        person.groups.add(Group.objects.get_or_create(name=role)[0])
    client.force_login(person)
    landing = client.get("/")
    assert landing.context["page_title"] == home
    bench_url = reverse("bench-dashboard")
    overview_url = reverse("dashboard-overview")
    if home == "Bench dashboard":
        assert landing.context["page_documentation"]["id"] == "core-bench-dashboard"
        assert landing.context["dashboard_links"] == [{"title": "Dashboard", "url": overview_url}]
        assert all(section["empty"] for section in landing.context["sections"])
        assert b"Nothing waiting" in landing.content
    else:
        assert landing.context["page_documentation"]["id"] == "core-dashboard"
    overview = client.get(overview_url)
    assert overview.status_code == 200
    assert (
        bench_url in [link["url"] for link in overview.context["dashboard_links"]]
    ) == opens_bench
    direct = client.get(bench_url)
    assert direct.status_code == (200 if opens_bench else 403)
    if opens_bench:
        assert direct.context["page_documentation"]["id"] == "core-bench-dashboard"


def test_dashboard_refuses_accounts_without_an_active_repository_role(client):
    url = reverse("bench-dashboard")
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


@pytest.mark.django_db(transaction=True)
def test_bench_query_count_stays_flat_from_minimal_to_full_demo(client, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)
    client.force_login(User.objects.get(username="demo_technician"))
    # Warm process-wide route, content-type and template caches before measuring both pages.
    assert client.get("/").status_code == 200

    def measure():
        reset_queries()
        with CaptureQueriesContext(connection) as captured:
            response = client.get("/")
        assert response.status_code == 200 and response.context["page_title"] == "Bench dashboard"
        return response.context, len(captured)

    minimal, before = measure()
    call_command("seed_demo", full=True, verbosity=0)
    full, after = measure()
    assert before == after == 38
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
            for route in ("dashboard", "bench-dashboard", "dashboard-overview"):
                response = client.get(reverse(route))
                assert response.status_code == 200, route
                if route != "dashboard-overview":
                    assert b'id="specimens"' in response.content
                    assert b'id="training"' not in response.content
                    assert b'id="distribution"' not in response.content
    """)
    subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        env={
            **os.environ,
            "BENCH_TEST_DATABASE": connection.settings_dict["NAME"],
            "BENCH_TEST_USER_PK": str(user.pk),
        },
    )
