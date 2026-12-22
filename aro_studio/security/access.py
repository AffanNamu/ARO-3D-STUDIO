"""Who may use the Studio over HTTP.

* A password is set (``ARO_ACCESS_TOKEN``): every request must carry it, and wrong guesses are limited.
* No password is set: only a browser on the same computer may use the Studio. Everybody else is refused until the owner sets one.

Everything is closed unless it is listed in ``is_open_path``, so a new route can never be left open by accident.
"""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from aro_studio.config import Settings
from aro_studio.core.errors import RateLimitedError, StudioLockedError, UnauthorizedError
from aro_studio.security.ratelimit import RateLimiter

SHORT_PASSWORD = 12
# The page itself (public code, holds no user data: it has to load before a password can be typed) and the container health check.
OPEN_PATHS = frozenset({"/", "/api/health"})
# Any of these means the request came through a proxy or tunnel, so the person asking is not on this computer.
FORWARDING_HEADERS = frozenset({"forwarded", "via", "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip"})
# Starlette's in-memory TestClient (the test suite and aro_worker/headless.py). A real connection always has an IP address here, and a
# proxy header that tries to write this name is refused before it is looked at.
IN_PROCESS_CLIENT = "testclient"


def route_path(scope: Mapping[str, Any]) -> str:
    """The path the router will match.

    ``request.url.path`` is not safe for this: older Starlette releases build it from the Host header, which the visitor controls
    (CVE-2026-48710), and it keeps the ``--root-path`` prefix that the router removes.
    """
    path: str = scope["path"]
    root: str = scope.get("root_path", "")
    if root and (path == root or path.startswith(root.rstrip("/") + "/")):
        return path[len(root.rstrip("/")) :] or "/"
    return path


def is_open_path(path: str) -> bool:
    return path in OPEN_PATHS or path.startswith("/static/")


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def _url_host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def is_local_request(scope: Mapping[str, Any]) -> bool:
    """True only when the request was made on this computer and nothing says that it was passed on for somebody else.

    The Host and Origin checks also stop another website, opened in the owner's browser, from using the Studio behind their back.
    A proxy that hides itself completely cannot be recognised: the documentation says to set a password behind any proxy.
    """
    headers = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in scope["headers"]]
    if any(k in FORWARDING_HEADERS or k.startswith("x-forwarded-") for k, _ in headers):
        return False
    client = scope.get("client")
    peer = client[0] if client else None
    if peer == IN_PROCESS_CLIENT:
        return True
    hosts = [v for k, v in headers if k == "host"]
    origins = [v for k, v in headers if k == "origin"]
    return (
        _is_loopback(peer)
        and bool(hosts)
        and all(_is_loopback(_url_host(f"//{v}")) for v in hosts)
        and all(_is_loopback(_url_host(v)) for v in origins)
    )


class AccessGuard:
    def __init__(self, settings: Settings):
        token = settings.access_token
        self._password = token.get_secret_value().encode() if token else None
        self._wrong_guesses = RateLimiter(settings.password_attempts_per_minute)

    def check(self, scope: Mapping[str, Any]) -> str:
        """Refuse the request, or return the name that its rate limits are counted under."""
        client = scope.get("client")
        peer = str(client[0]) if client else "unknown"
        if self._password is None:
            if is_local_request(scope):
                return peer
            raise StudioLockedError(
                "This Studio is locked because no password has been set.",
                recommended_action="If you own it, set ARO_ACCESS_TOKEN to a long password and restart the Studio.",
            )
        wait = self._wrong_guesses.retry_after(peer)
        if wait is not None:
            raise RateLimitedError(
                "Too many wrong passwords.",
                recommended_action=f"Wait about {wait}s and try again.",
                details={"retry_after_s": wait},
            )
        supplied = next((v.decode("latin-1") for k, v in scope["headers"] if k.lower() == b"authorization"), "")
        supplied = supplied[7:].strip() if supplied.lower().startswith("bearer ") else ""
        if hmac.compare_digest(supplied.encode(), self._password):
            return "token"
        if supplied:  # opening the page without a password is not a guess
            self._wrong_guesses.check(peer)
        raise UnauthorizedError(
            "That password is not right." if supplied else "This Studio needs a password.",
            recommended_action="Enter the access token that the owner set as ARO_ACCESS_TOKEN.",
        )


def startup_warnings(settings: Settings) -> list[str]:
    """What the owner should know about access, for the log. Never contains the password."""
    if settings.access_token is None:
        return [
            "No password is set, so only a browser on this computer can use the Studio. Everyone else sees a locked page. "
            "Set ARO_ACCESS_TOKEN to a long password to open it to other devices."
        ]
    password = settings.access_token.get_secret_value()
    out = []
    if len(password) < SHORT_PASSWORD:
        out.append(f"ARO_ACCESS_TOKEN is shorter than {SHORT_PASSWORD} characters and easy to guess. Use a longer one.")
    if not password.isascii() or not password.isprintable():
        out.append("ARO_ACCESS_TOKEN has characters that a browser cannot send. Use plain letters, numbers and symbols.")
    return out
