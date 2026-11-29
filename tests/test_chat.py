import asyncio
import threading
import uuid
from datetime import timedelta

import pytest
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken

from streamline.channels import follows
from streamline.chat import bus, consumers, posting, store, writer
from streamline.chat.fanout import get_fanout
from streamline.chat.models import Ban, BannedTerm, ChannelRole
from streamline.config.asgi import application

pytestmark = pytest.mark.django_db(transaction=True)

in_thread = sync_to_async


@pytest.fixture(autouse=True, params=["pubsub", "group"])
def _each_fanout(request, settings):
    """Everything here holds for both ways of reaching the sockets."""
    settings.CHAT_FANOUT = request.param


@pytest.fixture(autouse=True)
async def _close_worker_thread_connections():
    """Async code reaches the database from another thread; close its connection."""
    yield
    await sync_to_async(connections.close_all)()


@pytest.fixture
def room(make_channel):
    return make_channel("alice")[0]


@pytest.fixture
def make_user(db):
    def make(name=None):
        return get_user_model().objects.create_user(
            username=name or f"u{uuid.uuid4().hex[:8]}", password="pw-for-tests-123"
        )

    return make


@pytest.fixture
async def connect():
    clients = []

    async def open_socket(slug="alice", user=None, first=None):
        client = WebsocketCommunicator(application, f"/ws/chat/{slug}/")
        connected, _ = await client.connect()
        assert connected
        clients.append(client)
        if first:
            await client.send_json_to(first)
        if user:
            await client.send_json_to({"type": "auth", "token": str(AccessToken.for_user(user))})
            assert (await client.receive_json_from())["code"] == "authenticated"
        elif not first:
            await client.send_json_to({"type": "ping"})
            assert (await client.receive_json_from())["code"] == "pong"
        return client

    yield open_socket
    for client in clients:
        await client.disconnect()


async def say(client, text):
    await client.send_json_to({"type": "msg", "text": text})


async def refused(client, text):
    """Send a message that must be rejected and return the error frame."""
    await say(client, text)
    frame = await client.receive_json_from()
    assert frame["type"] == "error", frame
    return frame


async def accepted(client, text):
    await say(client, text)
    frame = await client.receive_json_from()
    assert frame["type"] == "msg", frame
    return frame


async def test_a_message_reaches_everyone_in_the_room(room, make_user, make_channel, connect):
    await in_thread(make_channel)("bob")
    sender = await connect(user=await in_thread(make_user)("sender"))
    listener = await connect()
    elsewhere = await connect("bob")

    sent = await accepted(sender, "<b>hello</b>")
    received = await listener.receive_json_from()
    assert received == sent
    assert (received["user"], received["text"]) == ("sender", "<b>hello</b>")  # stored raw
    assert store.ID_PATTERN.match(received["id"]) and received["ts"].endswith("Z")
    assert await elsewhere.receive_nothing()


async def test_anonymous_connections_are_read_only(room, connect):
    assert (await refused(await connect(), "hi"))["code"] == "auth_required"


@pytest.mark.parametrize("kind", ["garbage", "expired", "refresh", "number"])
async def test_bad_tokens_are_rejected_and_the_socket_closed(room, make_user, connect, kind):
    user = await in_thread(make_user)()
    if kind == "expired":
        token = AccessToken.for_user(user)
        token.set_exp(lifetime=-timedelta(seconds=1))
        token = str(token)
    elif kind == "refresh":
        from rest_framework_simplejwt.tokens import RefreshToken

        token = str(RefreshToken.for_user(user))
    else:
        token = {"garbage": "not-a-jwt", "number": 5}[kind]
    client = await connect(first={"type": "ping"})
    await client.receive_json_from()
    await client.send_json_to({"type": "auth", "token": token})
    assert (await client.receive_json_from())["code"] == "invalid_token"
    assert await client.receive_output() == {"type": "websocket.close", "code": 4001}


async def test_bad_token_as_the_first_frame(room, connect):
    client = WebsocketCommunicator(application, "/ws/chat/alice/")
    await client.connect()
    await client.send_json_to({"type": "auth", "token": "nope"})
    assert (await client.receive_json_from())["code"] == "invalid_token"
    assert (await client.receive_output())["type"] == "websocket.close"
    assert await client.receive_nothing()
    await client.disconnect()


async def test_unknown_channel(db):
    client = WebsocketCommunicator(application, "/ws/chat/nobody/")
    assert (await client.connect())[0]
    assert await client.receive_output() == {"type": "websocket.close", "code": 4004}


@pytest.mark.parametrize("raw", ["not json", "[1]", '{"type": "dance"}', "x" * 5000])
async def test_bad_frames(room, connect, raw):
    client = await connect()
    await client.send_to(text_data=raw)
    assert (await client.receive_json_from())["code"] == "bad_frame"


# --- one test per check, in the order they run ---------------------------------------


@pytest.mark.parametrize(("until", "code"), [(None, "banned"), (timedelta(minutes=5), "timed_out")])
async def test_banned_and_timed_out(room, make_user, connect, until, code):
    user = await in_thread(make_user)()
    client = await connect(user=user)
    await accepted(client, "before")  # caches "not banned": the ban must still apply
    await in_thread(Ban.objects.create)(
        channel=room, user=user, until=until and timezone.now() + until
    )
    error = await refused(client, "after")
    assert error["code"] == code
    if until:
        assert 290 <= error["retry_after"] <= 301


async def test_an_expired_timeout_and_a_lifted_ban_allow_chat(room, make_user, connect):
    user = await in_thread(make_user)()
    ban = await in_thread(Ban.objects.create)(
        channel=room, user=user, until=timezone.now() - timedelta(seconds=1)
    )
    client = await connect(user=user)
    await accepted(client, "one")
    ban.until = None
    await in_thread(ban.save)()
    assert (await refused(client, "two"))["code"] == "banned"
    await in_thread(ban.delete)()
    await accepted(client, "three")


async def test_followers_only(room, make_user, connect):
    room.followers_only = True
    await in_thread(room.save)()
    user = await in_thread(make_user)()
    client = await connect(user=user)
    assert (await refused(client, "hi"))["code"] == "followers_only"
    await in_thread(follows.follow)(user, room)
    await accepted(client, "hi")


async def test_slow_mode_exempts_staff(room, make_user, connect):
    room.slow_mode_seconds = 60
    await in_thread(room.save)()
    viewer, moderator = await in_thread(make_user)(), await in_thread(make_user)()
    await in_thread(ChannelRole.objects.create)(channel=room, user=moderator, role="moderator")

    client = await connect(user=viewer)
    await accepted(client, "one")
    error = await refused(client, "two")
    assert (error["code"], 1 <= error["retry_after"] <= 60) == ("slow_mode", True)

    for user in (moderator, room.owner):
        staff = await connect(user=user)
        await accepted(staff, f"{user.username} one")
        await accepted(staff, f"{user.username} two")


async def test_a_rejected_message_does_not_use_the_slow_mode_slot(room, make_user, connect):
    room.slow_mode_seconds = 60
    await in_thread(room.save)()
    client = await connect(user=await in_thread(make_user)())
    assert (await refused(client, "x" * 501))["code"] == "too_long"
    await accepted(client, "short enough")


async def test_rate_limit(room, make_user, connect, settings):
    settings.CHAT_RATE_LIMIT = 3
    client = await connect(user=await in_thread(make_user)())
    for number in range(3):
        await accepted(client, f"message {number}")
    error = await refused(client, "one too many")
    assert (error["code"], 1 <= error["retry_after"] <= 31) == ("rate_limited", True)


async def test_length_and_control_characters(room, make_user, connect):
    client = await connect(user=await in_thread(make_user)())
    assert (await accepted(client, "x" * 500))["text"] == "x" * 500
    assert (await refused(client, "y" * 501))["code"] == "too_long"
    assert (await refused(client, " \x00\x1b\n "))["code"] == "empty"
    frame = await accepted(client, "a\x00b\nc‮d \ud800e \U0001f469‍\U0001f4bb")
    assert frame["text"] == "ab cd e \U0001f469‍\U0001f4bb"
    await client.send_json_to({"type": "msg"})
    assert (await client.receive_json_from())["code"] == "bad_frame"


async def test_banned_terms(room, make_user, connect):
    await in_thread(BannedTerm.objects.create)(channel=room, term="Spoiler")
    client = await connect(user=await in_thread(make_user)())
    assert (await refused(client, "big sPOILERs ahead"))["code"] == "banned_term"
    await accepted(client, "nothing to see")


async def test_duplicates(room, make_user, connect):
    client = await connect(user=await in_thread(make_user)())
    await accepted(client, "same")
    assert (await refused(client, "same"))["code"] == "duplicate"
    await accepted(client, "different")
    other = await connect(user=await in_thread(make_user)())
    await accepted(other, "same")


async def test_checks_run_in_the_documented_order(room, make_user, connect, settings):
    settings.CHAT_RATE_LIMIT = 0  # every later check would also fail
    room.followers_only = True
    await in_thread(room.save)()
    user = await in_thread(make_user)()
    ban = await in_thread(Ban.objects.create)(channel=room, user=user)
    client = await connect(user=user)
    assert (await refused(client, "x" * 501))["code"] == "banned"
    await in_thread(ban.delete)()
    assert (await refused(client, "x" * 501))["code"] == "followers_only"
    await in_thread(follows.follow)(user, room)
    assert (await refused(client, "x" * 501))["code"] == "rate_limited"
    settings.CHAT_RATE_LIMIT = 100
    assert (await refused(client, "x" * 501))["code"] == "too_long"


# --- ordering and resume --------------------------------------------------------------


async def test_subscribers_see_the_same_order(room, make_user, connect):
    users = [await in_thread(make_user)() for _ in range(6)]
    senders = [await connect(user=user) for user in users]
    listeners = [await connect() for _ in range(4)]

    async def burst(number, client):
        for index in range(5):
            await say(client, f"{number}-{index}")

    await asyncio.gather(*(burst(n, client) for n, client in enumerate(senders)))

    async def drain(client):
        return [(await client.receive_json_from(timeout=5))["id"] for _ in range(30)]

    sequences = await asyncio.gather(*(drain(client) for client in listeners + senders))
    assert all(sequence == sequences[0] for sequence in sequences)
    assert sequences[0] == sorted(sequences[0], key=store.id_order)
    assert len(set(sequences[0])) == 30


async def test_out_of_order_and_lost_events_are_repaired(room, connect):
    """Publish by hand: the newest first, one never, one twice."""
    client = await connect()
    stored = [await in_thread(store.append)(room.pk, 1, "u", f"m{number}") for number in range(4)]
    events = [{"previous": previous, "frame": message.frame()} for message, previous in stored]
    for index in (2, 0, 3, 3):  # m1 is never published
        await get_fanout().publish(room.pk, events[index])
    texts = [(await client.receive_json_from())["text"] for _ in range(4)]
    assert texts == ["m0", "m1", "m2", "m3"]
    assert await client.receive_nothing()


async def test_resume_replays_what_was_missed_exactly_once(room, make_user, connect):
    sender = await connect(user=await in_thread(make_user)())
    seen = await accepted(sender, "seen")
    for text in ("missed one", "missed two"):
        await accepted(sender, text)

    client = await connect(first={"type": "resume", "last_id": seen["id"]})
    assert [(await client.receive_json_from())["text"] for _ in range(2)] == [
        "missed one",
        "missed two",
    ]
    await accepted(sender, "live again")
    assert (await client.receive_json_from())["text"] == "live again"
    assert await client.receive_nothing()
    await client.send_json_to({"type": "resume", "last_id": seen["id"]})
    assert (await client.receive_json_from())["code"] == "resume_not_first"


async def test_resume_reports_a_gap_when_too_much_was_missed(room, connect, settings):
    settings.CHAT_REPLAY_LIMIT = 2
    for number in range(5):
        await in_thread(store.append)(room.pk, 1, "u", f"m{number}")
    client = await connect(first={"type": "resume", "last_id": "0-0"})
    assert (await client.receive_json_from())["code"] == "history_gap"
    assert [(await client.receive_json_from())["text"] for _ in range(2)] == ["m3", "m4"]
    assert await client.receive_nothing()


@pytest.mark.parametrize("last_id", ["abc", "$", "+", 5, None])
async def test_resume_needs_a_message_id(room, connect, last_id):
    client = await connect(first={"type": "resume", "last_id": last_id})
    assert (await client.receive_json_from())["code"] == "bad_frame"


async def test_an_idle_connection_stays_open(room, connect):
    """The channel layer blocks on Redis for 5 s; the socket timeout must outlast that."""
    client = await connect()
    await asyncio.sleep(12)
    message, previous = await in_thread(store.append)(room.pk, 1, "u", "still there?")
    await get_fanout().publish(room.pk, {"previous": previous, "frame": message.frame()})
    assert (await client.receive_json_from(timeout=5))["text"] == "still there?"


async def test_a_message_published_during_a_replay_arrives_once_and_in_order(
    room, connect, monkeypatch
):
    """The replay is held up; a message published meanwhile must neither be lost,
    doubled, nor sent ahead of it."""
    first, _ = await in_thread(store.append)(room.pk, 1, "u", "m0")
    await in_thread(store.append)(room.pk, 1, "u", "m1")
    release = asyncio.Event()
    push = consumers.ChatConsumer._push_waiting

    async def slow_push(self, frame):
        await release.wait()
        await push(self, frame)

    monkeypatch.setattr(consumers.ChatConsumer, "_push_waiting", slow_push)
    client = await connect(first={"type": "resume", "last_id": first.id})
    await asyncio.sleep(0.2)  # The replay of m1 is now waiting.
    message, previous = await in_thread(store.append)(room.pk, 1, "u", "m2")
    await get_fanout().publish(room.pk, {"previous": previous, "frame": message.frame()})
    await asyncio.sleep(0.2)
    release.set()
    assert [(await client.receive_json_from())["text"] for _ in range(2)] == ["m1", "m2"]
    assert await client.receive_nothing()


async def test_a_restored_subscription_makes_members_read_what_they_missed():
    class Member:
        resynced = 0

        def resync(self):
            self.resynced += 1

    class Deaf:  # A member with no way to repair, as for moderation events.
        pass

    subscription = bus.Bus("test:channel", "deliver")
    member = Member()
    subscription.rooms = {1: {member}, 2: {Deaf()}}
    subscription._resubscribed()
    assert member.resynced == 1


# --- synchronous pieces ----------------------------------------------------------------


def test_rate_limit_is_atomic_across_threads(settings, room, make_user):
    settings.CHAT_RATE_LIMIT = 5
    user = make_user()
    results = []

    def send(number):
        try:
            posting.post_message(room.pk, user, f"message {number}")
            results.append("ok")
        except posting.ChatError as error:
            results.append(error.code)
        finally:
            connection.close()

    threads = [threading.Thread(target=send, args=(n,)) for n in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == ["ok"] * 5 + ["rate_limited"] * 15


def test_history(api, room):
    ids = [store.append(room.pk, 1, "u", f"m{number}")[0].id for number in range(5)]

    def page(query=""):
        return [m["text"] for m in api.get(f"/api/v1/channels/alice/chat{query}").json()]

    assert page() == ["m0", "m1", "m2", "m3", "m4"]
    assert page("?limit=2") == ["m3", "m4"]
    assert page(f"?limit=2&before_id={ids[3]}") == ["m1", "m2"]
    assert page(f"?before_id={ids[0]}") == []
    assert api.get("/api/v1/channels/alice/chat?limit=101").status_code == 400
    assert api.get("/api/v1/channels/alice/chat?before_id=zzz").status_code == 400
    assert api.get("/api/v1/channels/nobody/chat").status_code == 404


def test_the_stream_is_trimmed_to_its_size_once_stored(settings, room):
    settings.CHAT_STREAM_MAXLEN = 10
    for number in range(30):
        store.append(room.pk, room.owner_id, "alice", str(number))
    assert len(store.all_messages(room.pk)) == 30  # nothing is dropped before it is stored
    writer.persist_all()
    kept = store.all_messages(room.pk)
    assert [m.text for m in kept] == [str(number) for number in range(20, 30)]


def test_chat_modes_are_owner_settings(client_for, room):
    response = client_for(room.owner).patch(
        "/api/v1/channels/alice", {"slow_mode_seconds": 5, "followers_only": True}, "json"
    )
    assert (response.json()["slow_mode_seconds"], response.json()["followers_only"]) == (5, True)
    too_slow = client_for(room.owner).patch(
        "/api/v1/channels/alice", {"slow_mode_seconds": 601}, "json"
    )
    assert too_slow.status_code == 400
