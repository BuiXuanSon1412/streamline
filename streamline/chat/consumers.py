"""WebSocket chat. Protocol: JSON frames with a "type".

Client: auth {token}, msg {text}, resume {last_id}, ping.
Server: msg {id, user, text, ts}, notice {code, ...}, error {code, message, retry_after?}.
(delete and clear_user arrive with moderation.)

A connection starts receiving after its first frame. If that frame is `resume`, delivery
continues from `last_id`; otherwise from the newest message. The token is sent in a frame,
never in the URL. Without `auth` a connection is read-only.

Order: a connection keeps the id of the last message it sent. A live event says which
message precedes it; if that is not the last one sent, the gap is read from the stream.
So every connection sees ids in increasing order, with none repeated or skipped.
"""

import json

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import AccessToken

from streamline.accounts.models import User
from streamline.channels.models import Channel

from . import store
from .fanout import fanout
from .posting import ChatError, post_message

MAX_FRAME_CHARS = 4096
CLOSE_BAD_TOKEN = 4001
CLOSE_NO_CHANNEL = 4004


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
    closing = False
    cursor: str | None = None  # Id of the last message sent; None until the first frame.

    async def connect(self) -> None:
        self.room = await _channel_id(self.scope["url_route"]["kwargs"]["slug"])
        if self.room is None:
            await self.accept()  # So that the browser gets to see the close code.
            await self.close(code=CLOSE_NO_CHANNEL)
            return
        await fanout.join(self.room, self)
        await self.accept()

    async def disconnect(self, code: int) -> None:
        if self.room is not None:
            await fanout.leave(self.room, self)

    async def _send(self, frame: dict) -> None:
        await self.send(text_data=json.dumps(frame))

    async def _error(self, code: str, message: str) -> None:
        await self._send({"type": "error", "code": code, "message": message})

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
            await self._error("bad_frame", "Send a JSON object of at most 4096 characters.")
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
            await self._send({"type": "notice", "code": "pong"})
        else:
            await self._error("bad_frame", "Unknown frame type.")
        if first and not self.closing:
            await self._catch_up()

    async def _resume(self, frame: dict, first: bool) -> None:
        last_id = frame.get("last_id")
        if not first:
            await self._error("resume_not_first", "resume must be the first frame.")
        elif not isinstance(last_id, str) or not store.ID_PATTERN.match(last_id):
            await self._error("bad_frame", "resume needs a message id in last_id.")
        else:
            self.cursor, gap = await _redis_call(
                store.replay_start, self.room, last_id, settings.CHAT_REPLAY_LIMIT
            )
            if gap:
                await self._send({"type": "notice", "code": "history_gap"})
            await self._catch_up()

    async def _authenticate(self, token: object) -> None:
        user = await _user_for_token(token) if isinstance(token, str) else None
        if user is None:
            await self._error("invalid_token", "The token is invalid or has expired.")
            self.closing = True
            await self.close(code=CLOSE_BAD_TOKEN)
            return
        self.user = user
        await self._send({"type": "notice", "code": "authenticated", "user": user.username})

    async def _post(self, text: object) -> None:
        try:
            message, previous = await database_sync_to_async(post_message)(
                self.room, self.user, text
            )
        except ChatError as error:
            await self._send(error.frame())
            return
        await fanout.publish(self.room, {"previous": previous, "frame": message.frame()})

    async def chat_event(self, message: dict) -> None:
        await self.on_event(message["event"])

    async def on_event(self, event: dict) -> None:
        if self.cursor is None or self.closing:
            return
        frame = event["frame"]
        if store.id_order(frame["id"]) <= store.id_order(self.cursor):
            return  # Already sent while catching up.
        if store.id_order(event["previous"]) <= store.id_order(self.cursor):
            await self._send(frame)
            self.cursor = frame["id"]
        else:
            await self._catch_up(upto=frame["id"])

    async def _catch_up(self, upto: str = "+") -> None:
        while True:
            batch = await _redis_call(store.read_after, self.room, self.cursor, upto, 200)
            for message in batch:
                await self._send(message.frame())
                self.cursor = message.id
            if len(batch) < 200:
                return
