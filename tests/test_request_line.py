"""A selection of 200 specimens travels as `id=` in the URL and must reach Django through the
production server.

Gunicorn refuses request lines longer than `--limit-request-line` (4094 bytes by default) before
the application sees them, so the container command raises it to 8190, Gunicorn's maximum. This
runs the Dockerfile's own command and sends the longest selection the batch pages accept.
"""

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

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
    port = free_port()
    env = {
        **os.environ,
        "PORT": str(port),
        "WEB_CONCURRENCY": "1",
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
        # An anonymous request is redirected to sign in before anything reads the database.
        "DATABASE_URL": "postgresql://nobody:nobody@127.0.0.1:9/none",
        "DEBUG": "true",
    }
    server = subprocess.Popen(
        ["sh", "-c", container_command()],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                if server.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(server.stderr.read().decode() if server.stderr else "no server")
                time.sleep(0.2)
        ids = "&".join(f"id={uuid.uuid4()}" for _ in range(200))
        for route in ROUTES:
            target = f"{route}?{ids}"
            assert len(f"GET {target} HTTP/1.1") > 4094  # over Gunicorn's default
            # Reached Django: sign in first (302), not Gunicorn's 400 "Request Line is too large".
            assert status_of(port, target) == 302, route
    finally:
        server.terminate()
        server.wait(timeout=20)
