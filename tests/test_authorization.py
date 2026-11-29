"""Every endpoint of the API against every kind of caller.

A route or method that is not listed here fails the test, so a new endpoint cannot
ship without saying who may use it.
"""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from streamline.chat.models import ChannelRole

pytestmark = pytest.mark.django_db

CALLERS = ("anonymous", "stranger", "moderator", "owner", "admin")
PUBLIC = (True, True, True, True, True)
SIGNED_IN = (False, True, True, True, True)
MODERATORS = (False, False, True, True, True)
OWNER_OR_ADMIN = (False, False, False, True, True)
OWNER = (False, False, False, True, False)

BASE = "/api/v1/channels/alice"
TARGET = {"username": "target"}

# (route, method) -> (url, body, who is allowed)
MATRIX = {
    ("auth/register", "post"): (
        "/api/v1/auth/register",
        {"username": "newcomer", "password": "long-enough-passphrase-1"},
        PUBLIC,
    ),
    ("auth/token", "post"): (
        "/api/v1/auth/token",
        {"username": "target", "password": "pw-for-tests-123"},
        PUBLIC,
    ),
    ("auth/refresh", "post"): ("/api/v1/auth/refresh", {"refresh": "REFRESH"}, PUBLIC),
    ("auth/me", "get"): ("/api/v1/auth/me", None, SIGNED_IN),
    ("channels", "post"): ("/api/v1/channels", {"slug": "fresh-one"}, SIGNED_IN),
    ("channels/<slug:slug>", "get"): (BASE, None, PUBLIC),
    ("channels/<slug:slug>", "patch"): (BASE, {"title": "x"}, OWNER),
    ("channels/<slug:slug>", "patch modes"): (BASE, {"slow_mode_seconds": 1}, MODERATORS),
    ("channels/<slug:slug>/stream-key/rotate", "post"): (
        f"{BASE}/stream-key/rotate",
        None,
        OWNER,
    ),
    ("channels/<slug:slug>/follow", "get"): (f"{BASE}/follow", None, SIGNED_IN),
    # The owner is signed in but may not follow their own channel.
    ("channels/<slug:slug>/follow", "post"): (
        f"{BASE}/follow",
        None,
        (False, True, True, False, True),
    ),
    ("channels/<slug:slug>/follow", "delete"): (
        f"{BASE}/follow",
        None,
        (False, True, True, False, True),
    ),
    ("streams", "get"): ("/api/v1/streams", None, PUBLIC),
    ("channels/<slug:slug>/heartbeat", "post"): (
        f"{BASE}/heartbeat",
        {"session_id": "a-browser-0123456789"},
        PUBLIC,
    ),
    ("notifications", "get"): ("/api/v1/notifications", None, SIGNED_IN),
    ("notifications/read", "post"): ("/api/v1/notifications/read", {}, SIGNED_IN),
    ("channels/<slug:slug>/chat", "get"): (f"{BASE}/chat", None, PUBLIC),
    ("channels/<slug:slug>/chat/<str:stream_id>", "delete"): (
        f"{BASE}/chat/1-0",
        None,
        MODERATORS,
    ),
    # Anyone signed in may ask; what it returns depends on the role (test_durability).
    ("channels/<slug:slug>/mod", "get"): (f"{BASE}/mod", None, SIGNED_IN),
    ("channels/<slug:slug>/mod/timeout", "post"): (
        f"{BASE}/mod/timeout",
        TARGET | {"duration_seconds": 5},
        MODERATORS,
    ),
    ("channels/<slug:slug>/mod/ban", "post"): (f"{BASE}/mod/ban", TARGET, MODERATORS),
    ("channels/<slug:slug>/mod/unban", "post"): (f"{BASE}/mod/unban", TARGET, MODERATORS),
    ("channels/<slug:slug>/mod/moderators", "post"): (
        f"{BASE}/mod/moderators",
        TARGET,
        OWNER_OR_ADMIN,
    ),
    ("channels/<slug:slug>/mod/moderators/<str:username>", "delete"): (
        f"{BASE}/mod/moderators/target",
        None,
        OWNER_OR_ADMIN,
    ),
    ("channels/<slug:slug>/mod/terms", "post"): (f"{BASE}/mod/terms", {"term": "x"}, MODERATORS),
    ("channels/<slug:slug>/mod/terms/<int:term_id>", "delete"): (
        f"{BASE}/mod/terms/1",
        None,
        MODERATORS,
    ),
}


def api_routes(patterns=None, prefix=""):
    for pattern in patterns or get_resolver().url_patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from api_routes(pattern.url_patterns, route)
        elif isinstance(pattern, URLPattern) and route.startswith("api/v1/"):
            view = pattern.callback.view_class
            for method in ("get", "post", "put", "patch", "delete"):
                if hasattr(view, method):
                    yield route.removeprefix("api/v1/"), method


def test_every_endpoint_is_in_the_matrix():
    listed = {(route, method.split()[0]) for route, method in MATRIX}
    assert set(api_routes()) == listed


@pytest.fixture
def callers(make_channel, django_user_model):
    channel, _ = make_channel("alice")

    def user(name, **extra):
        return django_user_model.objects.create_user(
            username=name, password="pw-for-tests-123", **extra
        )

    moderator = user("moderator")
    ChannelRole.objects.create(channel=channel, user=moderator, role="moderator")
    user("target")
    return {
        "anonymous": None,
        "stranger": user("stranger"),
        "moderator": moderator,
        "owner": channel.owner,
        "admin": user("admin", is_staff=True),
    }


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("endpoint", list(MATRIX), ids=lambda e: f"{e[1]} {e[0]}")
def test_who_may_call(callers, endpoint, caller):
    from rest_framework_simplejwt.tokens import RefreshToken

    url, body, allowed = MATRIX[endpoint]
    client = APIClient()
    if user := callers[caller]:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
    if body and body.get("refresh") == "REFRESH":
        body = {"refresh": str(RefreshToken.for_user(callers["owner"]))}

    method = endpoint[1].split()[0]
    status = getattr(client, method)(url, body, "json").status_code

    if allowed[CALLERS.index(caller)]:
        # Allowed callers get past authorization: success, or a plain "no such thing".
        assert status < 400 or status in (404, 409), status
    elif caller == "anonymous":
        assert status == 401
    else:
        assert status in (400, 403), status
