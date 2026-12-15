"""A batch of 200 specimens (specimens.services.MAX_BATCH) must get through the production server.

The selection travels as `id=` in the URL: Gunicorn refuses request lines longer than
`--limit-request-line` (4094 bytes by default) before the application sees them, so the container
command raises it to 8190, Gunicorn's maximum. The batch forms then post a few fields per row:
Django refuses more than `DATA_UPLOAD_MAX_NUMBER_FIELDS` (1000 by default) with a bare 400, so the
settings raise it. These tests run the Dockerfile's own command.
"""

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.conf import settings
from django.db import connection
from django.test import Client

# The world and people of the specimens tests (imported fixtures are found by pytest).
from specimens import services as specimens
from specimens.models import CustodyEvent, Specimen
from specimens.tests.conftest import ago, people, registration, world  # noqa: F401
from storage import services as storage

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (
    "/specimens/labels/",
    "/specimens/store/",
    "/specimens/pull-list/",
    "/specimens/pull-list/pdf/",
    "/specimens/check-out/",
    "/specimens/check-in/",
    "/specimens/relocate/",
)


def container_command():
    match = re.search(r"^CMD (\[.*\])$", (ROOT / "Dockerfile").read_text(), re.MULTILINE)
    argv = json.loads(match.group(1))
    assert argv[:2] == ["sh", "-c"]
    return argv[2]


@contextmanager
def container_server(database_url):
    """The Dockerfile's command, bound to the loopback interface only, on a free port."""
    command = container_command()
    assert "--bind 0.0.0.0:" in command
    port = free_port()
    env = {
        **os.environ,
        "PORT": str(port),
        "WEB_CONCURRENCY": "1",
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "DATABASE_URL": database_url,
        "DEBUG": "true",
    }
    env.pop("TEST_DATABASE_NAME", None)  # the server may be pointed at the test database
    with tempfile.TemporaryFile() as log:
        server = subprocess.Popen(
            ["sh", "-c", command.replace("--bind 0.0.0.0:", "--bind 127.0.0.1:")],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=1).close()
                    break
                except OSError:
                    if server.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(0.2)
            yield port
        except BaseException as exc:
            log.seek(0)
            exc.add_note("Server log (end):\n" + log.read().decode(errors="replace")[-4000:])
            raise
        finally:
            server.terminate()
            server.wait(timeout=20)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def status_of(port, target):
    request = f"GET {target} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(request.encode())
        reply = sock.recv(4096).decode("latin-1")
    return int(reply.split(" ", 2)[1])


def test_routes_named_here_are_the_batch_routes():
    from django.urls import reverse

    names = (
        "label-preview",
        "store",
        "pull-list",
        "pull-list-pdf",
        "check-out-specimens",
        "check-in-specimens",
        "relocate-specimens",
    )
    assert tuple(reverse(f"specimens:{name}") for name in names) == ROUTES


def test_compose_runs_gunicorn_with_the_same_request_line_limit():
    limit = shlex.split(container_command())
    compose = (ROOT / "compose.yaml").read_text()
    index = limit.index("--limit-request-line")
    assert limit[index + 1] == "8190"
    assert "--limit-request-line 8190" in compose


def test_200_selected_ids_reach_the_application_through_the_container_command():
    # An anonymous request is redirected to sign in before anything reads the database.
    with container_server("postgresql://nobody:nobody@127.0.0.1:9/none") as port:
        ids = "&".join(f"id={uuid.uuid4()}" for _ in range(200))
        for route in ROUTES:
            target = f"{route}?{ids}"
            assert len(f"GET {target} HTTP/1.1") > 4094  # over Gunicorn's default
            # Reached Django: sign in first (302), not Gunicorn's 400 "Request Line is too large".
            assert status_of(port, target) == 302, route


# --- 200 rows posted ---------------------------------------------------------------------------


class FormFields(HTMLParser):
    """The fields a browser would submit from the page's batch form (the one with row forms)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self.select = self.option = self.textarea = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.forms.append({"action": a.get("action") or "", "fields": []})
        elif not self.forms or "disabled" in a:
            return
        fields = self.forms[-1]["fields"] if self.forms else None
        if tag == "input" and a.get("name"):
            kind = a.get("type", "text")
            if kind in ("submit", "button", "image", "reset", "file"):
                return
            if kind in ("checkbox", "radio") and "checked" not in a:
                return
            fields.append((a["name"], a.get("value", "on" if kind == "checkbox" else "")))
        elif tag == "select" and a.get("name"):
            self.select = {"name": a["name"], "first": None, "chosen": None}
        elif tag == "option" and self.select is not None:
            self.option = {"value": a.get("value"), "text": "", "selected": "selected" in a}
        elif tag == "textarea" and a.get("name"):
            self.textarea = [a["name"], ""]

    def handle_data(self, data):
        if self.option is not None:
            self.option["text"] += data
        if self.textarea is not None:
            self.textarea[1] += data

    def handle_endtag(self, tag):
        if tag == "option" and self.option is not None:
            value = self.option["value"]
            value = self.option["text"].strip() if value is None else value
            if self.select["first"] is None:
                self.select["first"] = value
            if self.option["selected"]:
                self.select["chosen"] = value
            self.option = None
        elif tag == "select" and self.select is not None:
            chosen = self.select["chosen"]
            value = self.select["first"] if chosen is None else chosen
            if value is not None:
                self.forms[-1]["fields"].append((self.select["name"], value))
            self.select = None
        elif tag == "textarea" and self.textarea is not None:
            self.forms[-1]["fields"].append(tuple(self.textarea))
            self.textarea = None


class Browser:
    """A signed-in session through the production server: GET a batch form, post it back."""

    def __init__(self, port, user):
        client = Client()
        client.force_login(user)
        self.port = port
        self.cookies = {
            settings.SESSION_COOKIE_NAME: client.cookies[settings.SESSION_COOKIE_NAME].value
        }

    def request(self, method, target, body=None):
        connection_ = HTTPConnection("127.0.0.1", self.port, timeout=120)
        headers = {
            "Host": "localhost",
            "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()),
        }
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection_.request(method, target, body=body, headers=headers)
        response = connection_.getresponse()
        page = response.read().decode()
        for header in response.headers.get_all("Set-Cookie") or []:
            for name, morsel in SimpleCookie(header).items():
                self.cookies[name] = morsel.value
        connection_.close()
        return response.status, page

    def open(self, target):
        status, page = self.request("GET", target)
        assert status == 200, (target.split("?")[0], status, page[:500])
        return target, self.fields(page)

    def post(self, opened, fields, expect, **changes):
        target, posted = opened
        posted = [(name, value) for name, value in posted if name not in changes]
        posted += [(name, value) for name, value in changes.items()]
        # Over Django's default of 1000 fields: refused with a bare 400 without the setting.
        assert len(posted) > 1000, len(posted)
        status, page = self.request("POST", target, urlencode(posted))
        assert status == expect, (target.split("?")[0], status, page[:2000])
        return target, self.fields(page) if status == 200 else None

    @staticmethod
    def fields(page):
        parser = FormFields()
        parser.feed(page)
        (form,) = (f for f in parser.forms if any(n == "rows-TOTAL_FORMS" for n, _ in f["fields"]))
        return form["fields"]


def big_box(manager, shelf, code, slot):
    grid = storage.save_storage_catalogue(
        actor=manager,
        kind="container_type",
        object_id=None,
        expected_revision=None,
        values={
            "code": f"GRID-15X15-{code}",
            "name": f"15 x 15 {code}",
            "rows": 15,
            "columns": 15,
            "label_scheme": "alpha_numeric",
            "fill_order": "row_major",
        },
        reason="",
    )
    return storage.create_box(
        actor=manager,
        node_id=shelf.pk,
        code=code,
        name=code,
        slot=slot,
        container_type_id=grid.pk,
    )


@pytest.mark.django_db(transaction=True)
def test_200_rows_post_through_the_container_command_on_every_batch_form(request):
    """Store, Record check-out, Check in and Relocate 200 rows each, posted as a browser does."""
    staff, place = request.getfixturevalue("people"), request.getfixturevalue("world")
    tech, manager = staff["technician"], staff["manager"]
    first, second = (
        big_box(manager, place.shelf2, code, slot)
        for code, slot in (("BOX-201", 1), ("BOX-202", 2))
    )
    batch = [
        specimens.register_specimen(
            actor=tech,
            data=registration(place),
            occurred_at=ago(270),
            reason="Received from collection site",
        )
        for _ in range(specimens.MAX_BATCH)
    ]
    ids = "&".join(f"id={s.pk}" for s in batch)
    db = connection.settings_dict
    url = f"postgresql://{db['USER']}:{db['PASSWORD']}@{db['HOST']}:{db['PORT']}/{db['NAME']}"
    with container_server(url) as port:
        browser = Browser(port, tech)

        form = browser.open(f"/specimens/store/?{ids}")
        form = browser.post(form, form[1], 200, box=str(first.pk), propose="1")
        browser.post(form, form[1], 302, reason="Delivery 7")

        form = browser.open(f"/specimens/check-out/?{ids}")
        taken = {f"rows-{n}-confirmed": "on" for n in range(specimens.MAX_BATCH)}
        browser.post(form, form[1], 302, destination="Bench 2", reason="Assay run", **taken)

        form = browser.open(f"/specimens/check-in/?{ids}")
        form = browser.post(form, form[1], 200, box=str(first.pk), propose="1")
        form = browser.post(form, form[1], 200, thaw_all="no", answer_all="1")
        browser.post(form, form[1], 302, reason="Returned after the assay")

        form = browser.open(f"/specimens/relocate/?{ids}")
        form = browser.post(form, form[1], 200, box=str(second.pk), propose="1")
        browser.post(form, form[1], 302, reason="Consolidating boxes")

    assert Specimen.objects.filter(occupancy__position__box=second).count() == 200
    for kind in ("place", "check_out", "check_in", "relocate"):
        assert CustodyEvent.objects.filter(kind=kind).count() == 200, kind
