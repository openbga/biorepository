"""One safe access-log line per request, correlated with any error logged during it.

Logs method, matched URL route pattern, status, duration and a server-generated request
ID. The raw path is never logged: URL segments carry reset and confirmation tokens and record
identifiers, so the route pattern (for example ``accounts/confirm-email/<key>/``) is logged
instead, and unmatched paths show as ``<unmatched>``. Query strings, bodies, cookies, headers,
usernames and results are never read. API views supply numeric account and token IDs and a count.
The request ID is always generated here and returned in the X-Request-ID response header.

Django's own request/security error records embed the raw path or request details, and
exception messages can too. The filter below rewrites those records to route, status and
exception class, and keeps the traceback frames but drops exception messages.
"""

import logging
import time
import traceback
import uuid
from contextvars import ContextVar
from urllib.parse import quote

logger = logging.getLogger("vapor.request")
_request_id = ContextVar("request_id", default="-")


def route_label(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return "<unmatched>" if request is not None else "<unknown>"
    return quote(str(match.route)[:200], safe="/<>:-_.~^$()[]+*?\\")


class RequestIdFilter(logging.Filter):
    """Tags every record with the request ID and removes request-derived text from errors."""

    def filter(self, record):
        request = getattr(record, "request", None)
        # Django logs some 4xx after the middleware returns; recover the ID from the request.
        record.request_id = getattr(request, "request_id", None) or _request_id.get()
        if getattr(record, "scrubbed", False):  # already handled by another handler
            return True
        record.scrubbed = True
        exc_info = record.exc_info if isinstance(record.exc_info, tuple) else None
        exception = exc_info[0].__name__ if exc_info and exc_info[0] else None
        if record.name == "django.request" or record.name.startswith("django.security"):
            record.msg = "problem status=%s route=%s exception=%s"
            record.args = (
                getattr(record, "status_code", "-"),
                route_label(request),
                exception or "-",
            )
        if exc_info and exc_info[0]:
            # Frames show where it failed; the message may hold request details, so omit it.
            record.exc_text = (
                "Traceback (most recent call last):\n"
                + "".join(traceback.format_tb(exc_info[2]))
                + f"{exception} (message withheld)"
            )
            record.exc_info = None
        return True


class RequestLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = request.request_id = uuid.uuid4().hex
        token = _request_id.set(request_id)
        started = time.monotonic()
        try:
            response = self.get_response(request)
            response["X-Request-ID"] = request_id
            status = response.status_code
            access = ""
            if hasattr(request, "api_access"):
                user_id, token_id, count = request.api_access
                access = f" user_id={user_id or '-'} token_id={token_id or '-'} records={count}"
            logger.log(
                logging.ERROR if status >= 500 else logging.INFO,
                "method=%s route=%s status=%s duration_ms=%.1f%s",
                quote(request.method[:16], safe=""),
                route_label(request),
                status,
                (time.monotonic() - started) * 1000,
                access,
            )
            return response
        finally:
            _request_id.reset(token)
