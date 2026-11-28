import pytest
from rest_framework.test import APIClient

from streamline.channels.models import Channel
from streamline.media import lifecycle

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery-staple"


def register_and_login(api, username="bob"):
    credentials = {"username": username, "password": PASSWORD}
    assert api.post("/api/v1/auth/register", credentials).status_code == 201
    tokens = api.post("/api/v1/auth/token", credentials).json()
    api.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['access']}")
    return tokens


def test_register_login_refresh_and_me():
    api = APIClient()
    api.default_format = "json"
    tokens = register_and_login(api)
    assert api.get("/api/v1/auth/me").json()["username"] == "bob"
    assert api.get("/api/v1/auth/me").json()["channel"] is None
    assert "access" in api.post("/api/v1/auth/refresh", {"refresh": tokens["refresh"]}).json()


def test_weak_password_is_rejected(api):
    response = api.post("/api/v1/auth/register", {"username": "bob", "password": "123"}, "json")
    assert response.status_code == 400
    assert "password" in response.json()["error"]["details"]


def test_create_channel_returns_the_key_once_and_stores_only_a_hash(client_for, django_user_model):
    user = django_user_model.objects.create_user(username="bob", password=PASSWORD)
    client = client_for(user)
    response = client.post("/api/v1/channels", {"slug": "bobs-show", "title": "Hi"}, "json")
    assert response.status_code == 201
    key = response.json()["stream_key"]
    assert key.startswith("sk_") and len(key) > 40

    channel = Channel.objects.get()
    assert key not in str(vars(channel))
    assert Channel.find_by_stream_key(key) == channel
    assert "stream_key" not in client.get("/api/v1/channels/bobs-show").json()
    assert client.get("/api/v1/auth/me").json()["channel"] == "bobs-show"

    second = client.post("/api/v1/channels", {"slug": "another"}, "json")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"


@pytest.mark.parametrize("slug", ["ab", "-abc", "Upper", "with space", "a/b", "x" * 31])
def test_invalid_slugs_are_rejected(client_for, django_user_model, slug):
    user = django_user_model.objects.create_user(username="bob", password=PASSWORD)
    response = client_for(user).post("/api/v1/channels", {"slug": slug}, "json")
    assert response.status_code == 400
    assert "slug" in response.json()["error"]["details"]


def test_playback_url_only_while_live(api, make_channel, django_capture_on_commit_callbacks):
    channel, _ = make_channel(title="Show", category="music")
    offline = api.get("/api/v1/channels/alice").json()
    assert (offline["is_live"], offline["playback_url"]) == (False, None)
    assert api.get("/api/v1/streams").json() == []

    with django_capture_on_commit_callbacks(execute=True):
        lifecycle.stream_ready(channel, "conn-1")
    live = api.get("/api/v1/channels/alice").json()
    assert live["is_live"] is True
    assert live["playback_url"] == "/hls/live/alice/index.m3u8"
    assert live["started_at"].endswith("Z")
    assert [item["slug"] for item in api.get("/api/v1/streams").json()] == ["alice"]
    assert api.get("/api/v1/streams?category=games").json() == []
    assert api.get("/api/v1/streams?limit=101").status_code == 400


def test_public_reads_ignore_a_bad_token(api, make_channel):
    make_channel()
    api.credentials(HTTP_AUTHORIZATION="Bearer nonsense")
    assert api.get("/api/v1/channels/alice").status_code == 200
    assert api.get("/api/v1/streams").status_code == 200


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/api/v1/auth/me"),
        ("post", "/api/v1/channels"),
        ("patch", "/api/v1/channels/alice"),
        ("post", "/api/v1/channels/alice/stream-key/rotate"),
    ],
)
def test_anonymous_requests_are_refused(api, make_channel, method, url):
    make_channel()
    assert getattr(api, method)(url, {}, "json").status_code == 401


@pytest.mark.parametrize(
    ("method", "url"),
    [("patch", "/api/v1/channels/alice"), ("post", "/api/v1/channels/alice/stream-key/rotate")],
)
def test_only_the_owner_can_change_a_channel(client_for, make_channel, method, url):
    make_channel("alice")
    intruder, _ = make_channel("mallory")
    response = getattr(client_for(intruder.owner), method)(url, {"title": "x"}, "json")
    assert response.status_code == 403


def test_owner_can_update_but_not_rename(client_for, make_channel):
    channel, _ = make_channel()
    response = client_for(channel.owner).patch(
        "/api/v1/channels/alice", {"title": "New", "slug": "stolen"}, "json"
    )
    assert response.status_code == 200
    assert (response.json()["title"], response.json()["slug"]) == ("New", "alice")


def test_rotation_disconnects_a_live_publisher(client_for, make_channel, monkeypatch):
    kicked = []
    monkeypatch.setattr("streamline.channels.views.kick_publisher", kicked.append)
    channel, _ = make_channel()
    lifecycle.stream_ready(channel, "conn-1")
    client_for(channel.owner).post("/api/v1/channels/alice/stream-key/rotate")
    assert kicked == ["conn-1"]
