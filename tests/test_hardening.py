"""Regressions for what the security review and the load tests found."""

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import pytest
from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.db import connections
from rest_framework_simplejwt.tokens import AccessToken

from streamline.chat import moderation, posting
from streamline.chat.fanout import get_fanout
from streamline.chat.models import BannedTerm, ChannelRole
from streamline.config.asgi import application
from streamline.core.logging import JsonFormatter
from streamline.media import lifecycle

pytestmark = pytest.mark.django_db(transaction=True)

in_thread = sync_to_async


@pytest.fixture(autouse=True)
async def _close_worker_thread_connections():
    yield
    await sync_to_async(connections.close_all)()


@pytest.fixture
def room(make_channel):
    return make_channel("alice")[0]


@pytest.fixture
def bob(django_user_model):
    return django_user_model.objects.create_user(username="bob", password="pw-for-tests-123")


async def join(path="/ws/chat/alice/", ip=None):
    headers = [(b"x-forwarded-for", ip.encode())] if ip else []
    client = WebsocketCommunicator(application, path, headers=headers)
    connected, code = await client.connect()
    return client, connected, code


async def exchange(client, frame):
    await client.send_json_to(frame)
    return await client.receive_json_from()


# --- input that used to crash --------------------------------------------------------


@pytest.mark.parametrize("last_id", ["١-١", "1-0\n", "１-0"])
async def test_odd_message_ids_are_refused(room, last_id):
    client, *_ = await join()
    assert (await exchange(client, {"type": "resume", "last_id": last_id}))["code"] == "bad_frame"
    await client.disconnect()


async def test_a_token_that_is_not_valid_text_is_refused(room):
    client, *_ = await join()
    assert (await exchange(client, {"type": "auth", "token": "\ud800"}))["code"] == "invalid_token"
    await client.disconnect()


@pytest.mark.parametrize("path", ["/ws/chat/BAD!/", "/ws/elsewhere", "/"])
async def test_unknown_websocket_paths_are_closed_quietly(path):
    client, connected, _ = await join(path)
    if connected:
        assert (await client.receive_output())["code"] == 4004


def test_odd_ids_and_names_get_client_errors(api, client_for, room):
    assert api.get("/api/v1/channels/alice/chat?before_id=%D9%A1-%D9%A1").status_code == 400
    owner = client_for(room.owner)
    assert owner.delete("/api/v1/channels/alice/mod/moderators/%00").status_code == 404
    assert owner.delete("/api/v1/channels/alice/chat/1-0%0A").status_code == 404


# --- secrets in logs ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "gone"),
    [
        ("Not Found: /api/v1/channels/sk_" + "a1-_" * 10, "a1-_a1-_"),
        ('1.2.3.4:5 - "WebSocket /ws/chat/x/?token=eyJhbGci.abc" [accepted]', "eyJhbGci"),
    ],
)
def test_secrets_are_removed_from_log_lines(message, gone):
    record = logging.LogRecord("x", logging.INFO, "f", 1, message, None, None)
    record.path = message
    line = JsonFormatter().format(record)
    assert gone not in line and "[redacted]" in line
    json.loads(line)


# --- limits ---------------------------------------------------------------------------


async def test_a_flood_of_frames_closes_the_connection(room, settings):
    settings.CHAT_FRAME_BURST = 5
    settings.CHAT_FRAMES_PER_SECOND = 1
    client, *_ = await join()
    for _ in range(5):
        assert (await exchange(client, {"type": "ping"}))["code"] == "pong"
    assert (await exchange(client, {"type": "ping"}))["code"] == "rate_limited"
    assert (await client.receive_output())["code"] == 4029


async def test_connections_per_address_are_limited(room, settings):
    settings.CHAT_MAX_CONNECTIONS_PER_IP = 2
    first, *_ = await join(ip="203.0.113.7")
    second, *_ = await join(ip="203.0.113.7")
    third, *_ = await join(ip="198.51.100.1, 203.0.113.7")  # only the proxy's entry counts
    assert (await third.receive_output())["code"] == 4029
    other, *_ = await join(ip="203.0.113.8")
    assert (await exchange(other, {"type": "ping"}))["code"] == "pong"
    await first.disconnect()
    again, *_ = await join(ip="203.0.113.7")
    assert (await exchange(again, {"type": "ping"}))["code"] == "pong"
    for client in (second, third, other, again):
        await client.disconnect()


def test_one_address_cannot_invent_many_viewers(api, room, settings, bob, client_for):
    settings.ANON_VIEWERS_PER_IP = 3
    lifecycle.stream_ready(room, "conn-1")

    def beat(number, ip="203.0.113.7", client=api):
        body = {"session_id": f"made-up-browser-{number:04d}"}
        url = "/api/v1/channels/alice/heartbeat"
        return client.post(url, body, "json", HTTP_X_FORWARDED_FOR=ip).json()["viewers"]

    assert [beat(n) for n in range(6)] == [1, 2, 3, 3, 3, 3]
    assert beat(0) == 3  # a known browser keeps counting
    assert beat(100, ip="203.0.113.8") == 4
    assert beat(0, client=client_for(bob)) == 5  # signed in: counted by account


# --- chat rules -----------------------------------------------------------------------


@pytest.mark.parametrize("text", ["SPOIL​ER", "s­poiler", "ｓｐｏｉｌｅｒ"])
def test_banned_terms_see_through_disguises(room, bob, text):
    BannedTerm.objects.create(channel=room, term="spoiler")
    with pytest.raises(posting.ChatError, match="banned_term"):
        posting.post_message(room.pk, bob, text)


def test_duplicates_ignore_case_and_spacing(room, bob):
    posting.post_message(room.pk, bob, "Buy now")
    with pytest.raises(posting.ChatError, match="duplicate"):
        posting.post_message(room.pk, bob, "buy   NOW")


def test_banning_a_moderator_removes_the_role(room, bob):
    ChannelRole.objects.create(channel=room, user=bob, role="moderator")
    moderation.ban(room.owner, room, bob)
    assert moderation.role_of(bob, room) is None


async def test_sending_needs_a_token_that_is_still_valid(room, bob):
    token = AccessToken.for_user(bob)
    token["exp"] = int(time.time()) + 2
    client, *_ = await join()
    assert (await exchange(client, {"type": "auth", "token": str(token)}))["code"] == (
        "authenticated"
    )
    assert (await exchange(client, {"type": "msg", "text": "in time"}))["type"] == "msg"
    await in_thread(time.sleep)(3)
    assert (await exchange(client, {"type": "msg", "text": "late"}))["code"] == "invalid_token"
    assert (await client.receive_output())["code"] == 4001


async def test_a_deactivated_account_cannot_keep_chatting(room, bob, settings):
    settings.CHAT_USER_RECHECK_SECONDS = 0
    client, *_ = await join()
    await exchange(client, {"type": "auth", "token": str(AccessToken.for_user(bob))})
    bob.is_active = False
    await in_thread(bob.save)()
    assert (await exchange(client, {"type": "msg", "text": "still me"}))["code"] == "invalid_token"
    await client.disconnect()


@pytest.mark.django_db(transaction=True)
async def test_many_sockets_can_leave_a_chat_group_at_once(settings):
    """Found by the load tests: a mass disconnect exhausted the Redis connection pool,
    and the sockets that failed to leave stayed in the group for a day."""
    settings.CHAT_FANOUT = "group"
    layer = get_channel_layer()
    members = [SimpleNamespace(channel_name=await layer.new_channel()) for _ in range(500)]
    await asyncio.gather(*(get_fanout().join(7, member) for member in members))
    await asyncio.gather(*(get_fanout().leave(7, member) for member in members))
    assert await layer.connection(layer.consistent_hash("chat.7")).zcard("asgi:group:chat.7") == 0
