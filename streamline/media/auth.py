"""Who may do what on the media server. Answers MediaMTX's HTTP auth callback."""

import hmac
import re

from django.conf import settings

from streamline.channels.models import SLUG_PATTERN, Channel

INGEST_PATH = re.compile(r"^ingest/([^/]+)$")
LIVE_PATH = re.compile(rf"^live/{SLUG_PATTERN[1:-1]}$")


def _matches(user: str, password: str, expected_user: str, expected_password: str) -> bool:
    user_ok = hmac.compare_digest(user.encode(), expected_user.encode())
    password_ok = hmac.compare_digest(password.encode(), expected_password.encode())
    return user_ok and password_ok


def ingest_key(path: str) -> str | None:
    match = INGEST_PATH.match(path)
    return match.group(1) if match else None


def is_allowed(action: str, path: str, user: str, password: str) -> bool:
    """Deny by default.

    - ingest/<key>: publish with a valid key; only the relay may read.
    - live/<slug>: only the relay publishes; anyone may watch.
    - Control API: only the application's own credential.
    """
    if action == "api":
        return _matches(user, password, settings.CONTROL_API_USER, settings.CONTROL_API_PASSWORD)

    is_relay = _matches(user, password, settings.RELAY_USER, settings.RELAY_PASSWORD)

    if key := ingest_key(path):
        if action == "publish":
            return Channel.find_by_stream_key(key) is not None
        return action == "read" and is_relay

    if LIVE_PATH.match(path):
        if action == "publish":
            return is_relay
        return action in {"read", "playback"}

    return False
