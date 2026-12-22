"""Read only the deployment's named providers. Never echo configuration in errors."""

import json
import re
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


def provider_apps(raw):
    apps = []
    try:
        providers = json.loads(raw or "{}")
        if not isinstance(providers, dict):
            raise ValueError
        for key, entry in providers.items():
            if not re.fullmatch(r"[a-z0-9-]{1,64}", key):
                raise ValueError
            name, issuer, client, secret = (
                entry[field] for field in ("name", "issuer", "client_id", "secret")
            )
            if not all(isinstance(s, str) and s.strip() for s in (name, issuer, client, secret)):
                raise ValueError
            url = urlsplit(issuer)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.query
                or url.fragment
                or any(app["settings"]["issuer"] == issuer for app in apps)
            ):
                raise ValueError
            apps.append(
                {
                    "provider_id": key,
                    "name": name,
                    "client_id": client,
                    "secret": secret,
                    "settings": {"issuer": issuer, "server_url": issuer.rstrip("/")},
                }
            )
    except ValueError, KeyError, TypeError:
        raise ImproperlyConfigured(
            "OIDC_PROVIDERS needs distinct HTTPS issuers, lowercase provider IDs, "
            "names, client IDs and secrets. See docs/operations.md."
        ) from None
    return apps
