"""WebSocket chat. Protocol: JSON frames with a "type".

Client: auth {token}, msg {text}, resume {last_id}, ping.
Server: msg {id, user, text, ts}, delete {id}, clear_user {user},
        notice {code, ...}, error {code, message, retry_after?}.

A connection starts receiving after its first frame. If that frame is `resume`, delivery
continues from `last_id`; otherwise from the newest message. The token is sent in a frame,
never in the URL. Without `auth` a connection is read-only.

Order: a connection keeps the id of the last message it sent. A live event says which
message precedes it; if that is not the last one sent, the gap is read from the stream.
So every connection sees ids in increasing order, with none repeated or skipped.

Slow readers: everything goes through a bounded queue per connection. When it fills,
that connection is dropped; nobody else waits for it.
"""

import asyncio
import contextlib
import json
import logging

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import AccessToken

from streamline.accounts.models import User
from streamline.channels.models import Channel

from . import history, store
from .bus import get_bus
from .fanout import fanout
from .posting import ChatError, post_message

logger = logging.getLogger(__name__)

MAX_FRAME_CHARS = 4096
CLOSE_BAD_TOKEN = 4001
CLOSE_NO_CHANNEL = 4004
CLOSE_TOO_SLOW = 4008


@database_sync_to_async
def _channel_id(slug: str) -> int | None:
    return Channel.objects.filter(slug=slug).values_list("pk", flat=True).first()


@database_sync_to_async
def _user_for_token(token: str) -> User | None:
    try:
        claims = AccessToken(token)
    except TokenError:
        return None
    return User.objects.filter(pk=claims.get(api_settings.USER_ID_CLAIM), is_active=True).first()


def _redis_call(function, *args):
    """Redis only: no need for the single thread that serialises database access."""
    return sync_to_async(function, thread_sensitive=False)(*args)


class ChatConsumer(AsyncWebsocketConsumer):
    room: int | None = None
    user: User | None = None
    cursor: str | None = None  # Id of the last message queued; None until the first frame.
    closing = False
    writer: asyncio.Task | None = None
    background: asyncio.Task | None = None

    async def connect(self) -> None:
        self.room = await _channel_id(self.scope["url_route"]["kwargs"]["slug"])
        if self.room is None:
            await self.accept()  # So that the browser gets to see the close code.
            await self.close(code=CLOSE_NO_CHANNEL)
            return
        # Items are frames to send, or an int: close with that code and stop.
        self.queue: asyncio.Queue[str | int] = asyncio.Queue(settings.CHAT_SEND_QUEUE)
        await fanout.join(self.room, self)
        await get_bus().join(self.room, self)
        await self.accept()
        self.writer = asyncio.create_task(self._write())

    async def disconnect(self, code: int) -> None:
        self.closing = True
        if self.writer:
            self.writer.cancel()
        await self._leave()

    async def _leave(self) -> None:
        if self.room is not None:
            await get_bus().leave(self.room, self)
            await fanout.leave(self.room, self)

    # --- outgoing ---------------------------------------------------------------------

    async def _write(self) -> None:
        """The only place that sends. It blocks when the client does not keep up."""
        with contextlib.suppress(OSError, RuntimeError):  # The client has gone.
            while True:
                item = await self.queue.get()
                if isinstance(item, int):
                    await self.close(code=item)
                    return
                await self.send(text_data=item)

    def _push(self, frame: dict) -> None:
        """Queue a frame without waiting. A full queue means the client is too slow."""
        if self.closing:
            return
        try:
            self.queue.put_nowait(json.dumps(frame))
        except asyncio.QueueFull:
            self._drop()

    async def _push_waiting(self, frame: dict) -> None:
        """For replay, which can be longer than the queue: wait for room, but not forever."""
        if self.closing:
            return
        try:
            async with asyncio.timeout(settings.CHAT_SEND_TIMEOUT_SECONDS):
                await self.queue.put(json.dumps(frame))
        except TimeoutError:
            self._drop()

    def _drop(self) -> None:
        if self.closing:
            return
        self.closing = True
        logger.warning("dropping a slow chat connection in channel %s", self.room)
        if self.writer:
            self.writer.cancel()
        while not self.queue.empty():
            self.queue.get_nowait()
        # The close frame waits behind unsent data, so do not wait for it here. A client
        # that never reads is cut off by the server's keepalive.
        self.background = asyncio.create_task(self._abandon())

    async def _abandon(self) -> None:
        await self._leave()
        with contextlib.suppress(OSError, RuntimeError):
            await self.close(code=CLOSE_TOO_SLOW)

    def _error(self, code: str, message: str) -> None:
        self._push({"type": "error", "code": code, "message": message})

    # --- incoming ---------------------------------------------------------------------

    async def receive(self, text_data: str | None = None, bytes_data: bytes | None = None) -> None:
        if self.room is None or self.closing:
            return
        frame = None
        if text_data is not None and len(text_data) <= MAX_FRAME_CHARS:
            try:
                frame = json.loads(text_data)
            except ValueError, RecursionError:
                frame = None
        if not isinstance(frame, dict):
            self._error("bad_frame", "Send a JSON object of at most 4096 characters.")
            return

        kind = frame.get("type")
        first = self.cursor is None
        if kind == "resume":
            await self._resume(frame, first)
            return
        if first:
            self.cursor = await _redis_call(store.last_id, self.room)

        if kind == "auth":
            await self._authenticate(frame.get("token"))
        elif kind == "msg":
            await self._post(frame.get("text"))
        elif kind == "ping":
            self._push({"type": "notice", "code": "pong"})
        else:
            self._error("bad_frame", "Unknown frame type.")
        if first and not self.closing:
            await self._catch_up()

    async def _resume(self, frame: dict, first: bool) -> None:
        last_id = frame.get("last_id")
        if not first:
            self._error("resume_not_first", "resume must be the first frame.")
            return
        if not isinstance(last_id, str) or not store.ID_PATTERN.match(last_id):
            self._error("bad_frame", "resume needs a message id in last_id.")
            return
        messages, gap = await database_sync_to_async(history.missed)(
            self.room, last_id, settings.CHAT_REPLAY_LIMIT
        )
        if gap:
            self._push({"type": "notice", "code": "history_gap"})
        self.cursor = last_id
        for message in messages:
            await self._push_waiting(message.frame())
            self.cursor = message.id
        await self._catch_up()

    async def _authenticate(self, token: object) -> None:
        user = await _user_for_token(token) if isinstance(token, str) else None
        if user is None:
            self._error("invalid_token", "The token is invalid or has expired.")
            if self.queue.full():
                self._drop()
            elif not self.closing:
                self.queue.put_nowait(CLOSE_BAD_TOKEN)  # After the error has been sent.
                self.closing = True
            return
        self.user = user
        self._push({"type": "notice", "code": "authenticated", "user": user.username})

    async def _post(self, text: object) -> None:
        try:
            message, previous = await database_sync_to_async(post_message)(
                self.room, self.user, text
            )
        except ChatError as error:
            self._push(error.frame())
            return
        await fanout.publish(self.room, {"previous": previous, "frame": message.frame()})

    # --- events from other connections -------------------------------------------------

    async def chat_event(self, message: dict) -> None:
        await self.on_event(message["event"])

    async def on_event(self, event: dict) -> None:
        if self.cursor is None or self.closing:
            return
        frame = event["frame"]
        if store.id_order(frame["id"]) <= store.id_order(self.cursor):
            return  # Already sent while catching up.
        if store.id_order(event["previous"]) <= store.id_order(self.cursor):
            self._push(frame)
            self.cursor = frame["id"]
        else:
            await self._catch_up(upto=frame["id"])

    def on_moderation(self, event: dict) -> None:
        if event["frame"]:
            self._push(event["frame"])
        if self.user is not None and self.user.pk == event["target"]:
            self._push({"type": "notice", "code": event["notice"]})

    async def _catch_up(self, upto: str = "+") -> None:
        while not self.closing:
            batch = await _redis_call(store.read_after, self.room, self.cursor, upto, 200)
            for message in batch:
                await self._push_waiting(message.frame())
                self.cursor = message.id
            if len(batch) < 200:
                return
