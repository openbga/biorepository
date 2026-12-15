"""The Repository indicators page (core.indicators, core.views.repository_indicators): who may
open it, where it is linked, its period and its per-section states. The distribution figures are
tested in distribution/tests/test_indicators.py."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from core.dashboards import DASHBOARDS
from core.indicators import P90, P90_HEADING, elapsed, open_at_end, percentile, period, share_cell

pytestmark = pytest.mark.django_db

URL = "/dashboards/indicators/"


def test_route_name():
    assert reverse("repository-indicators") == URL


@pytest.mark.parametrize(
    ("role", "status"),
    [("admin", 200), ("manager", 200), ("technician", 403), ("viewer", 403)],
)
def test_managers_and_administrators_open_the_page(client, staff, role, status):
    person = staff(f"indicators-{role}", role)
    client.force_login(person)
    response = client.get(URL)
    assert response.status_code == status
    home = client.get("/").content.decode()
    linked = f'href="{URL}"' in home
    assert linked is (status == 200)
    if status == 200:
        assert response.context["page_title"] == "Repository indicators"
        assert response.context["page_documentation"]["id"] == "core-repository-indicators"
        assert [s["key"] for s in response.context["sections"]] == [
            "decision-time",
            "dispatch-time",
            "specimen-flow",
            "excursions",
            "deviations",
            "inventory-accuracy",
            "receipt-exceptions",
        ]
        # Seven sections, in the order of docs/product.md: the page lists them as links.
        assert 'href="#specimen-flow"' in response.content.decode()
        assert 'href="#receipt-exceptions"' in response.content.decode()
        html = response.content.decode()
        assert "Figures calculated" in html and 'aria-current="page"' in html
        # Only the manager dashboard links here; the bench dashboard does not.
        assert URL not in client.get(reverse("bench-dashboard")).content.decode()


@pytest.mark.parametrize("role", ["technician", "viewer"])
def test_roles_the_page_refuses_are_never_shown_a_link_to_it(client, staff, role):
    """Not in What's new (its changelog entry links here), the dashboards they can open or the
    navigation those pages render."""
    client.force_login(staff(f"indicators-nolink-{role}", role))
    assert client.get(URL).status_code == 403
    pages = [reverse("whats-new"), "/"]
    pages += [reverse(page.route) for page in DASHBOARDS if role in page.roles]
    for path in pages:
        response = client.get(path)
        assert response.status_code == 200, path
        assert f'href="{URL}"' not in response.content.decode(), path


@pytest.mark.parametrize("role", ["admin", "manager"])
def test_whats_new_links_managers_to_the_page_by_its_title(client, staff, role):
    client.force_login(staff(f"indicators-link-{role}", role))
    html = client.get(reverse("whats-new")).content.decode()
    assert f'href="{URL}">Go to Repository indicators' in html


def test_signed_out_role_less_and_inactive_accounts_are_refused(client, staff):
    assert client.get(URL).status_code == 302
    nobody = User.objects.create_user("indicators-nobody", "nobody@example.invalid", "x-729!")
    client.force_login(nobody)
    assert client.get(URL).status_code == 403
    root = User.objects.create_superuser("indicators-root", "root@example.invalid", "x-729!")
    client.force_login(root)
    assert client.get(URL).status_code == 403
    root.groups.add(Group.objects.get_or_create(name="manager")[0])
    root.is_active = False
    root.save()
    assert client.get(URL).status_code == 302


def test_a_failed_section_shows_its_error_and_the_rest_renders(client, staff, monkeypatch):
    def unavailable(period, user):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / 0")

    monkeypatch.setattr("distribution.indicators.request_decision_time", unavailable)
    client.force_login(staff("indicators-error", "manager"))
    response = client.get(URL)
    assert response.status_code == 200
    sections = {s["key"]: s for s in response.context["sections"]}
    assert sections["decision-time"]["error"]
    assert not sections["dispatch-time"]["error"] and sections["dispatch-time"]["empty"]
    html = response.content.decode()
    assert html.count("This indicator could not be calculated") == 1
    assert "No shipments were dispatched in these months." in html


def test_a_short_phone_heading_keeps_its_full_name_for_screen_readers():
    """A phone shows "90th pct.", but a screen reader reads "90th percentile" in every table: the
    short form is hidden from it and the full one is visually hidden, adding no width."""
    label, short = P90_HEADING
    html = render_to_string("core/_indicator_heading.html", {"label": label, "short": short})
    assert html.strip().endswith(
        f'<th scope="col" class="text-end"><span class="d-none d-sm-inline">{label}</span>'
        f'<span class="d-sm-none"><span aria-hidden="true">{short}</span>'
        f'<span class="visually-hidden">{label}</span></span></th>'
    )
    plain = render_to_string("core/_indicator_heading.html", {"label": "Opened"})
    assert plain.strip().endswith('<th scope="col" class="text-end">Opened</th>')


def test_period_is_twelve_complete_months_and_the_current_month(settings):
    settings.TIME_ZONE = "America/New_York"
    # 00:30 UTC on 2027-01-01 is still 2026-12-31 in New York.
    found = period(datetime(2027, 1, 1, 0, 30, tzinfo=ZoneInfo("UTC")))
    assert [m.key for m in found.months][:2] == ["2026-12", "2026-11"]
    assert len(found.months) == 13 and found.months[0].current
    assert found.months[-1].key == "2025-12"
    assert (found.recent.first_day.isoformat(), found.recent.last_day.isoformat()) == (
        "2025-12-01",
        "2026-11-30",
    )
    assert found.prior.end == found.recent.start
    assert found.start == found.prior.start and found.end == found.months[0].end


def test_percentile_interpolates_between_closest_ranks():
    hours = [timedelta(hours=h) for h in (1, 2, 3, 4, 10)]
    assert percentile(hours, P90) == timedelta(hours=7, minutes=36)
    assert percentile(hours[:1], P90) == timedelta(hours=1)
    assert percentile([], P90) is None
    nbsp = "\N{NO-BREAK SPACE}"
    assert elapsed(timedelta(seconds=20)) == f"under 1{nbsp}min"
    assert elapsed(timedelta(minutes=59, seconds=40)) == f"1{nbsp}h 0{nbsp}min"
    assert elapsed(timedelta(days=2, hours=3, minutes=40)) == f"2{nbsp}d 3{nbsp}h"


def test_open_at_end_follows_closes_and_reopenings(settings):
    """A record is open from its opening to a close and from each reopening to the next close.
    Its own close time is its latest close, also when no close entry was kept for it."""
    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo("America/New_York")
    found = period(datetime(2026, 12, 13, 12, tzinfo=zone))
    keys = [span.key for span in found.spans]

    def day(month, number, hour=9):
        return datetime(2026, month, number, hour, tzinfo=zone)

    records = [
        ("never-closed", day(8, 10), None),
        ("closed-once", day(8, 10), day(9, 20)),
        # Closed in September, reopened in October, closed again in November.
        ("closed-twice", day(8, 10), day(11, 5)),
        # Closed and reopened at the same instant: the reopening comes after the close.
        ("reopened-at-once", day(8, 10), None),
        # Its close has no entry among the changes: the record's own close time counts.
        ("close-without-entry", day(8, 10), day(9, 20)),
        ("opened-later", day(12, 14), None),  # after the figures were calculated
    ]
    changes = [
        ("closed-once", day(9, 20), True),
        ("closed-twice", day(9, 20), True),
        ("closed-twice", day(10, 10), False),
        ("closed-twice", day(11, 5), True),
        ("reopened-at-once", day(9, 20), False),
        ("reopened-at-once", day(9, 20), True),
        ("somebody-else", day(9, 1), True),  # not among the records: ignored
    ]
    counts = dict(zip(keys, open_at_end(found, records, changes), strict=True))
    assert counts["2026-07"] == 0
    assert counts["2026-08"] == 5
    assert counts["2026-09"] == 2  # never-closed and reopened-at-once
    assert counts["2026-10"] == 3  # and closed-twice, reopened on the 10th
    assert counts["2026-11"] == 2
    assert counts["2026-12"] == 2  # opened-later is after the calculation moment
    assert counts["recent"] == 2 and counts["prior"] == 0


def test_share_is_a_percentage_to_one_decimal_or_a_dash():
    assert share_cell(4, 36)["text"] == "11.1%"
    assert share_cell(1, 8)["text"] == "12.5%"
    assert share_cell(1, 16)["text"] == "6.2%"  # 6.25 exactly: ties go to the even digit
    assert share_cell(0, 20)["text"] == "0.0%"
    assert share_cell(0, 0)["text"] == ""  # nothing to take a share of: a dash


def test_demo_shows_every_indicator_with_the_same_query_count(client, monkeypatch, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)
    client.force_login(User.objects.get(username="demo_manager"))
    dashboard = client.get(reverse("manager-dashboard")).content.decode()
    assert f'<a href="{URL}">Repository indicators</a>' in dashboard

    def measure():
        with CaptureQueriesContext(connection) as captured:
            response = client.get(URL)
        assert response.status_code == 200
        return {s["key"]: s for s in response.context["sections"]}, len(captured)

    measure()  # warm the session
    _, minimal = measure()
    call_command("seed_demo", full=True, verbosity=0)
    sections, full = measure()
    assert full == minimal
    decisions, dispatches = sections["decision-time"], sections["dispatch-time"]
    assert not decisions["error"] and not dispatches["error"]
    # Decisions in several earlier months, and a dispatch timed from an approval days before.
    assert sum(1 for row in decisions["rows"] if row["cases"]) >= 5
    assert decisions["totals"][0]["cases"] >= 8
    current = dispatches["rows"][0]
    assert current["cases"] >= 2 and not current["p90_iso"].startswith("P0D")

    # Indicators 4 to 6: several earlier months each, with days between opening and close.
    def column(key, heading):
        found = sections[key]
        assert not found["error"] and not found["empty"]
        position = [column["label"] for column in found["columns"]].index(heading)
        return [row["cells"][position] for row in found["rows"]], found["totals"][0]["cells"][
            position
        ]

    for key, opened in (("excursions", "Opened"), ("deviations", "Created")):
        months, total = column(key, opened)
        assert sum(1 for cell in months[1:] if cell["value"]) >= 3, key
        assert total["value"] >= 3, key
        # The latest of the earlier closes can fall in the current month late in a month.
        months, total = column(key, "Closed")
        assert sum(1 for cell in months[1:] if cell["value"]) >= 2 and total["value"] >= 2, key
        _, total = column(key, "Median")
        assert not total["iso"].startswith("P0D"), key  # closed days after it began
        still_open, _ = column(key, "Open at month end")
        assert still_open[0]["value"] >= 2, key  # open or awaiting review now
        assert any(cell["value"] for cell in still_open[1:]), (
            key
        )  # one stayed open over a month end
    audits, _ = column("inventory-accuracy", "Audits")
    assert audits[0]["value"] == 2
    assert column("inventory-accuracy", "Boxes")[0][0]["value"] == 2
    assert column("inventory-accuracy", "Positions")[0][0]["value"] > 0
    share = column("inventory-accuracy", "No match")[0][0]["text"]
    assert share.endswith("%") and share != "0.0%"  # one audit found a tube missing
    assert column("inventory-accuracy", "Not found in picking")[0][0]["value"] == 1
    # Indicator 3: everything flows this month, aliquots and derivatives included; the
    # registrations reach back into earlier days of the seed.
    flow = sections["specimen-flow"]
    assert not flow["error"] and not flow["empty"]
    every, derived = flow["tables"]
    assert all(cell["value"] for cell in every["rows"][0]["cells"])
    assert derived["rows"][0]["cells"][0]["value"] and not derived["empty"]
    flow_links = [
        cell
        for shown in flow["tables"]
        for row in shown["rows"] + shown["totals"]
        for cell in row["cells"]
        if cell["value"]
    ]
    for cell in flow_links:
        listed = client.get(cell["url"]).context["page_obj"].paginator.count
        assert listed == cell["value"], cell["url"]
    # Indicator 7: the recipient reported one of the two items of a shipment thawed.
    received = sections["receipt-exceptions"]
    assert not received["error"] and not received["empty"]
    figures = [cell.get("value", cell.get("text")) for cell in received["rows"][0]["cells"]]
    assert figures[0] >= 1 and figures[2] >= 1 and figures[3].endswith("%"), figures
    # Each linked count opens its register with the same number of rows.
    followed = 0
    for key in ("excursions", "deviations", "inventory-accuracy"):
        for row in sections[key]["rows"] + sections[key]["totals"]:
            for cell in row["cells"]:
                if cell["kind"] == "link":
                    listed = client.get(cell["url"]).context["page_obj"].paginator.count
                    assert listed == cell["value"], (key, row["span"].key, cell["url"])
                    followed += 1
    assert followed == 15 * 5
