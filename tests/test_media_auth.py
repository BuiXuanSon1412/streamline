"""The auth decision matrix, through the endpoint the media server calls."""

import pytest

from .conftest import RELAY, SECRET_HEADERS, basic_auth

pytestmark = pytest.mark.django_db

NOBODY = {"user": "", "password": ""}
BAD_RELAY = {"user": "relay", "password": "wrong"}
CONTROL = {"user": "control", "password": "test-control-password"}


def ask(client, action, path, credentials=NOBODY):
    body = {"action": action, "path": path, "protocol": "rtmp", "ip": "10.0.0.1", **credentials}
    return client.post(
        "/internal/media/auth", body, content_type="application/json", headers=SECRET_HEADERS
    ).status_code


@pytest.mark.parametrize(
    ("action", "path", "credentials", "expected"),
    [
        ("publish", "ingest/{key}", NOBODY, 200),
        ("publish", "ingest/sk_wrong-key", NOBODY, 401),
        ("publish", "ingest/", NOBODY, 401),
        ("publish", "ingest/{key}/extra", NOBODY, 401),
        ("publish", "{key}", NOBODY, 401),
        ("publish", "other/{key}", NOBODY, 401),
        ("read", "ingest/{key}", NOBODY, 401),
        ("playback", "ingest/{key}", NOBODY, 401),
        ("read", "ingest/{key}", RELAY, 200),
        ("read", "ingest/{key}", BAD_RELAY, 401),
        ("publish", "live/alice", NOBODY, 401),
        ("publish", "live/alice", BAD_RELAY, 401),
        ("publish", "live/alice", {"user": "alice", "password": "pw-for-tests-123"}, 401),
        ("publish", "live/alice", RELAY, 200),
        ("publish", "live/NOT_A_SLUG", RELAY, 401),
        ("read", "live/alice", NOBODY, 200),
        ("playback", "live/alice", NOBODY, 200),
        ("api", "live/alice", NOBODY, 401),
        ("api", "", NOBODY, 401),
        ("api", "", RELAY, 401),
        ("api", "", CONTROL, 200),
        ("metrics", "", CONTROL, 401),
        ("delete", "ingest/{key}", RELAY, 401),
    ],
)
def test_decision_matrix(client, make_channel, action, path, credentials, expected):
    _, key = make_channel("alice")
    assert ask(client, action, path.format(key=key), credentials) == expected


def test_rotated_key_stops_working(client, client_for, make_channel):
    channel, old_key = make_channel()
    response = client_for(channel.owner).post("/api/v1/channels/alice/stream-key/rotate")
    new_key = response.json()["stream_key"]

    assert ask(client, "publish", f"ingest/{old_key}") == 401
    assert ask(client, "publish", f"ingest/{new_key}") == 200


@pytest.mark.parametrize("url", ["auth", "ready", "not-ready"])
@pytest.mark.parametrize(
    "headers", [{}, {"X-Internal-Secret": "nope"}, basic_auth("mediamtx", "nope")]
)
def test_internal_endpoints_require_the_secret(client, url, headers):
    response = client.post(
        f"/internal/media/{url}", {}, content_type="application/json", headers=headers
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


def test_secret_is_accepted_as_basic_auth_password(client, make_channel):
    _, key = make_channel()
    response = client.post(
        "/internal/media/auth",
        {"action": "publish", "path": f"ingest/{key}"},
        content_type="application/json",
        headers=basic_auth("mediamtx", "test-internal-secret"),
    )
    assert response.status_code == 200


@pytest.mark.parametrize("body", ["not json", "[1]"])
def test_malformed_bodies_are_rejected(client, body):
    response = client.post(
        "/internal/media/auth", body, content_type="application/json", headers=SECRET_HEADERS
    )
    assert response.status_code == 400
