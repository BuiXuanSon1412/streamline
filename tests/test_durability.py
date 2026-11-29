"""Write-behind, history and replay across Postgres, moderation and slow readers."""

import asyncio

import pytest
from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.db import connections
from rest_framework_simplejwt.tokens import AccessToken

from streamline.chat import history, moderation, posting, state, store, writer
from streamline.chat.bus import Bus, publish
from streamline.chat.models import Ban, ChannelRole, ChatMessage, ModerationAction
from streamline.config.asgi import application
from streamline.core.redis import get_redis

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
def users(django_user_model):
    return {
        name: django_user_model.objects.create_user(username=name, password="pw-for-tests-123")
        for name in ("mod", "mod2", "bob", "carol")
    }


@pytest.fixture
def moderators(room, users):
    for name in ("mod", "mod2"):
        ChannelRole.objects.create(channel=room, user=users[name], role="moderator")


def post(room, user, text):
    return posting.post_message(room.pk, user, text)[0]


def stored():
    return list(ChatMessage.objects.order_by("stream_id").values_list("text", "deleted"))


def texts(messages):
    return [m.text for m in messages]


# --- write-behind -----------------------------------------------------------------


class Crash(BaseException):
    """Like a killed process: nothing in the writer catches it."""


def test_messages_are_written_once(room, users):
    sent = [post(room, users["bob"], text) for text in ("one", "two")]
    writer.persist_all()
    writer.persist_all()
    rows = ChatMessage.objects.order_by("stream_id")
    assert [(store.unpadded(r.stream_id), r.text) for r in rows] == [(m.id, m.text) for m in sent]
    assert rows[0].created_at == sent[0].sent_at and rows[0].user == users["bob"]
    assert get_redis().xpending(store.stream_key(room.pk), writer.GROUP)["pending"] == 0


def waiting() -> set[str]:
    return get_redis().smembers(store.STREAMS_KEY)


def test_the_writer_only_visits_channels_with_something_to_write(room, users, monkeypatch):
    post(room, users["bob"], "one")
    assert waiting() == {str(room.pk)}
    writer.persist_all()
    assert waiting() == set()
    post(room, users["bob"], "two")
    assert waiting() == {str(room.pk)}

    # Appended while the writer was busy with the channel: it must not be forgotten.
    original = writer._trim

    def trim_then_post(channel_id):
        original(channel_id)
        post(room, users["bob"], "three")

    with monkeypatch.context() as patch:
        patch.setattr(writer, "_trim", trim_then_post)
        writer.persist_all()
    assert waiting() == {str(room.pk)}
    writer.persist_all()
    assert waiting() == set()
    assert [text for text, _ in stored()] == ["one", "two", "three"]


@pytest.mark.parametrize("moment", ["before the commit", "after the commit"])
def test_a_crashed_writer_loses_and_duplicates_nothing(room, users, settings, monkeypatch, moment):
    post(room, users["bob"], "survivor")

    def crash(*args, **kwargs):
        raise Crash

    with monkeypatch.context() as patch:
        if moment == "before the commit":
            patch.setattr(ChatMessage.objects, "bulk_create", crash)
        else:
            patch.setattr(get_redis(), "xack", crash)
        with pytest.raises(Crash):
            writer.persist_all()
    assert len(stored()) == (0 if moment == "before the commit" else 1)
    writer.persist_all()  # The entry is still pending, so the channel is not forgotten.
    assert waiting() == {str(room.pk)}

    post(room, users["bob"], "later")
    settings.CHAT_CLAIM_IDLE_MS = 0  # the crashed writer's entries are old enough
    writer.persist_all()
    assert stored() == [("survivor", False), ("later", False)]
    assert get_redis().xpending(store.stream_key(room.pk), writer.GROUP)["pending"] == 0


def test_unstored_messages_survive_trimming(room, users, settings, monkeypatch):
    settings.CHAT_STREAM_MAXLEN = 2
    for number in range(5):
        post(room, users["bob"], f"m{number}")

    def crash(*args, **kwargs):
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(ChatMessage.objects, "bulk_create", crash)
        with pytest.raises(Crash):
            writer.persist_all()
    writer.persist_all()  # the five are pending and not yet claimable
    assert len(store.all_messages(room.pk)) == 5
    settings.CHAT_CLAIM_IDLE_MS = 0
    writer.persist_all()
    assert len(stored()) == 5 and len(store.all_messages(room.pk)) == 2


def test_trimming_reads_only_what_it_removes(room, users, settings, monkeypatch):
    """Found by the load tests: the writer read the whole kept stream on every pass."""
    settings.CHAT_STREAM_MAXLEN = 10
    for number in range(12):
        store.append(room.pk, users["bob"].pk, "bob", f"m{number}")
    read = []
    for name in ("xrange", "xrevrange"):
        original = getattr(get_redis(), name)

        def spy(*args, _original=original, **kwargs):
            read.append(kwargs.get("count"))
            return _original(*args, **kwargs)

        monkeypatch.setattr(get_redis(), name, spy)
    writer.persist_all()
    assert texts(store.all_messages(room.pk)) == [f"m{number}" for number in range(2, 12)]
    assert read[:1] == [3]  # Two to remove, and the first one to keep.
    assert len(stored()) == 12


def test_a_large_backlog_is_trimmed_over_several_passes(room, users, settings, monkeypatch):
    settings.CHAT_STREAM_MAXLEN = 2
    monkeypatch.setattr(writer, "TRIM_BATCH", 3)
    for number in range(10):
        store.append(room.pk, users["bob"].pk, "bob", f"m{number}")
    writer.persist_all()
    assert len(store.all_messages(room.pk)) == 7
    assert len(stored()) == 10


def test_deleted_accounts_and_channels_do_not_block_the_writer(room, users, make_channel):
    other = make_channel("zed")[0]
    post(room, users["bob"], "from a leaver")
    post(room, users["carol"], "stays")
    post(other, users["carol"], "channel goes away")
    users["bob"].delete()
    other_id = other.pk
    other.delete()
    writer.persist_all()
    assert stored() == [("stays", False)]
    assert not get_redis().exists(store.stream_key(other_id))


# --- history and replay beyond the stream -----------------------------------------


def test_history_and_replay_continue_into_postgres(api, room, users, settings):
    settings.CHAT_STREAM_MAXLEN = 3
    sent = [post(room, users["bob"], f"m{number}") for number in range(8)]
    writer.persist_all()
    assert len(store.all_messages(room.pk)) == 3

    assert texts(history.recent(room.pk, 100)) == [f"m{n}" for n in range(8)]
    assert texts(history.recent(room.pk, 4)) == ["m4", "m5", "m6", "m7"]
    assert texts(history.recent(room.pk, 3, before=sent[4].id)) == ["m1", "m2", "m3"]
    page = api.get(f"/api/v1/channels/alice/chat?before_id={sent[2].id}").json()
    assert [(m["id"], m["user"], m["text"]) for m in page] == [
        (sent[0].id, "bob", "m0"),
        (sent[1].id, "bob", "m1"),
    ]
    messages, gap = history.missed(room.pk, sent[1].id, 500)
    assert (texts(messages), gap) == ([f"m{n}" for n in range(2, 8)], False)
    messages, gap = history.missed(room.pk, sent[1].id, 4)
    assert (texts(messages), gap) == (["m4", "m5", "m6", "m7"], True)


async def test_resume_from_before_the_stream(room, users, settings):
    settings.CHAT_STREAM_MAXLEN = 2
    settings.CHAT_SEND_QUEUE = 3  # a replay longer than the queue must still arrive
    sent = [await in_thread(post)(room, users["bob"], f"m{number}") for number in range(10)]
    await in_thread(writer.persist_all)()

    client = WebsocketCommunicator(application, "/ws/chat/alice/")
    assert (await client.connect())[0]
    await client.send_json_to({"type": "resume", "last_id": sent[0].id})
    got = [(await client.receive_json_from())["id"] for _ in range(9)]
    assert got == [m.id for m in sent[1:]]
    assert await client.receive_nothing()
    await client.disconnect()


# --- moderation -------------------------------------------------------------------


async def join(user=None):
    client = WebsocketCommunicator(application, "/ws/chat/alice/")
    assert (await client.connect())[0]
    if user:
        await client.send_json_to({"type": "auth", "token": str(AccessToken.for_user(user))})
    else:
        await client.send_json_to({"type": "ping"})
    assert (await client.receive_json_from())["type"] == "notice"
    return client


@pytest.mark.parametrize("persisted", [False, True])
async def test_a_ban_clears_and_blocks_at_once(room, users, moderators, persisted):
    first = await in_thread(post)(room, users["bob"], "bad one")
    await in_thread(post)(room, users["carol"], "fine")
    if persisted:
        await in_thread(writer.persist_all)()
    target, watcher = await join(users["bob"]), await join()
    await in_thread(moderation.ban)(users["mod"], room, users["bob"], "spam")

    cleared = {"type": "clear_user", "user": "bob"}
    assert await watcher.receive_json_from() == cleared
    assert await target.receive_json_from() == cleared
    assert await target.receive_json_from() == {"type": "notice", "code": "banned"}
    assert await watcher.receive_nothing()
    await target.send_json_to({"type": "msg", "text": "again"})
    assert (await target.receive_json_from())["code"] == "banned"

    await in_thread(writer.persist_all)()
    assert await in_thread(stored)() == [("bad one", True), ("fine", False)]
    assert texts(await in_thread(history.recent)(room.pk, 50)) == ["fine"]
    assert (await in_thread(history.missed)(room.pk, "0-0", 50))[0][0].id != first.id
    action = await in_thread(ModerationAction.objects.get)()
    assert (action.action, action.reason) == ("ban", "spam")

    await in_thread(moderation.unban)(users["mod"], room, users["bob"])
    assert await target.receive_json_from() == {"type": "notice", "code": "unbanned"}
    await target.send_json_to({"type": "msg", "text": "sorry"})
    assert (await target.receive_json_from())["text"] == "sorry"
    for client in (target, watcher):
        await client.disconnect()


async def test_deleting_a_message_reaches_everyone(room, users, moderators, settings):
    settings.CHAT_STREAM_MAXLEN = 1
    old = await in_thread(post)(room, users["bob"], "old")
    new = await in_thread(post)(room, users["bob"], "new")
    await in_thread(writer.persist_all)()  # "old" is now only in Postgres
    watcher = await join()

    for message in (old, new):
        assert await in_thread(moderation.delete_message)(users["mod"], room, message.id)
        assert await watcher.receive_json_from() == {"type": "delete", "id": message.id}
    assert await in_thread(history.recent)(room.pk, 50) == []
    assert not await in_thread(moderation.delete_message)(users["mod"], room, old.id)
    await watcher.disconnect()


async def test_a_moderation_event_reaches_every_process(room):
    """Two buses stand for two processes: each has its own subscription."""

    class Member:
        def __init__(self):
            self.events = asyncio.Queue()

        def on_moderation(self, event):
            self.events.put_nowait(event)

    buses, members = [Bus(), Bus()], [Member(), Member()]
    for bus, member in zip(buses, members, strict=True):
        await bus.join(room.pk, member)
    await in_thread(publish)(room.pk, {"type": "delete", "id": "1-0"})
    for member in members:
        event = await asyncio.wait_for(member.events.get(), 3)
        assert event["frame"] == {"type": "delete", "id": "1-0"}
    for bus, member in zip(buses, members, strict=True):
        await bus.leave(room.pk, member)


def test_a_restricted_user_cannot_slip_a_message_in(room, users):
    """Moderation between the checks and the append: the append itself refuses."""
    state.set_restriction(room.pk, users["bob"].pk, banned=True, seconds=60)
    key = state.ban_key(room.pk, users["bob"].pk)
    assert store.append(room.pk, users["bob"].pk, "bob", "late", key) is None
    assert store.all_messages(room.pk) == []


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        ("owner", "mod", True),
        ("owner", "bob", True),
        ("mod", "bob", True),
        ("mod", "mod2", False),
        ("mod", "owner", False),
        ("mod", "mod", False),
        ("bob", "carol", False),
        ("owner", "owner", False),
    ],
)
def test_who_may_ban_whom(client_for, room, users, moderators, actor, target, allowed):
    people = users | {"owner": room.owner}
    response = client_for(people[actor]).post(
        "/api/v1/channels/alice/mod/ban", {"username": people[target].username}, "json"
    )
    assert response.status_code == (204 if allowed else 403), response.content
    assert Ban.objects.exists() == allowed
    assert ModerationAction.objects.exists() == allowed


def test_moderation_api(api, client_for, room, users, moderators):
    mod, bob, owner = (client_for(u) for u in (users["mod"], users["bob"], room.owner))
    base = "/api/v1/channels/alice"
    message = post(room, users["bob"], "hello")

    assert api.post(f"{base}/mod/timeout", {}, "json").status_code == 401
    assert bob.post(f"{base}/mod/timeout", {}, "json").status_code == 403
    assert bob.delete(f"{base}/chat/{message.id}").status_code == 403
    assert bob.get(f"{base}/mod").json() == {"role": None}

    timeout = {"username": "bob", "duration_seconds": 60}
    assert mod.post(f"{base}/mod/timeout", timeout, "json").status_code == 204
    with pytest.raises(posting.ChatError) as error:
        post(room, users["bob"], "more")
    assert error.value.code == "timed_out" and 0 < error.value.retry_after <= 61
    assert mod.get(f"{base}/mod").json()["bans"][0]["username"] == "bob"
    assert mod.post(f"{base}/mod/unban", {"username": "bob"}, "json").status_code == 204
    for body in ({"username": "bob", "duration_seconds": 0}, {"username": "bob"}):
        assert mod.post(f"{base}/mod/timeout", body, "json").status_code == 400
    assert mod.post(f"{base}/mod/ban", {"username": "nobody"}, "json").status_code == 404

    assert mod.delete(f"{base}/chat/nonsense").status_code == 404
    assert mod.delete(f"{base}/chat/1-0").status_code == 404

    # Moderators set the chat modes, nothing else.
    assert mod.patch(base, {"slow_mode_seconds": 3}, "json").status_code == 200
    assert mod.patch(base, {"title": "mine now"}, "json").status_code == 403
    assert bob.patch(base, {"followers_only": True}, "json").status_code == 403

    term = mod.post(f"{base}/mod/terms", {"term": "Spoiler"}, "json")
    assert (term.status_code, term.json()["term"]) == (201, "spoiler")
    with pytest.raises(posting.ChatError, match="banned_term"):
        post(room, users["carol"], "a SPOILER here")
    assert mod.delete(f"{base}/mod/terms/{term.json()['id']}").status_code == 204
    post(room, users["carol"], "a spoiler here")

    # Only the owner hands out the moderator role.
    assert mod.post(f"{base}/mod/moderators", {"username": "bob"}, "json").status_code == 403
    assert owner.post(f"{base}/mod/moderators", {"username": "bob"}, "json").status_code == 204
    assert bob.get(f"{base}/mod").json()["role"] == "moderator"
    assert owner.delete(f"{base}/mod/moderators/bob").status_code == 204
    assert bob.get(f"{base}/mod").json() == {"role": None}


# --- slow readers -----------------------------------------------------------------


async def test_a_slow_reader_is_dropped_and_nobody_else_notices(room, users, settings):
    settings.CHAT_SEND_QUEUE = 5
    settings.CHAT_RATE_LIMIT = 1000
    stuck = asyncio.Event()  # never set: that client stops reading
    closed = []

    async def not_reading(scope, receive, send):
        async def blocking_send(message):
            if message["type"] == "websocket.send":
                await stuck.wait()
            if message["type"] == "websocket.close":
                closed.append(message["code"])
            await send(message)

        await application(scope, receive, blocking_send)

    slow = WebsocketCommunicator(not_reading, "/ws/chat/alice/")
    assert (await slow.connect())[0]
    await slow.send_json_to({"type": "resume", "last_id": "0-0"})
    fast, sender = await join(), await join(users["bob"])

    for number in range(20):
        await sender.send_json_to({"type": "msg", "text": f"m{number}"})
        assert (await sender.receive_json_from())["text"] == f"m{number}"
        assert (await fast.receive_json_from())["text"] == f"m{number}"
    assert closed == [4008]
    for client in (slow, fast, sender):
        await client.disconnect()
