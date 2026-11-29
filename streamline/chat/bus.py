"""Moderation events over Redis pub/sub, one subscription per process.

Each process delivers an event to its own connections in the room. Pub/sub does not
store anything: a client that was away re-reads history when it reconnects.
"""

import asyncio
import json
import logging
import weakref

import redis.asyncio
from django.conf import settings
from redis.exceptions import RedisError

from streamline.core.redis import get_redis

logger = logging.getLogger(__name__)

CHANNEL = "chat:moderation"


def publish(room: int, frame: dict | None, target: int | None = None, notice: str = "") -> None:
    """`frame` goes to everyone in the room, `notice` only to the user `target`."""
    event = {"room": room, "frame": frame, "target": target, "notice": notice}
    get_redis().publish(CHANNEL, json.dumps(event))


class Bus:
    """The members of this process and the task that listens for them."""

    def __init__(self) -> None:
        self.rooms: dict[int, set] = {}
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()

    async def join(self, room: int, member) -> None:
        """`member.on_moderation(event)` is called for events of the room."""
        self.rooms.setdefault(room, set()).add(member)
        if self.task is None or self.task.done():
            self.ready = asyncio.Event()
            self.task = asyncio.create_task(self._listen(self.ready))
        try:
            await asyncio.wait_for(self.ready.wait(), 5)
        except TimeoutError:
            logger.warning("moderation events are not available yet")

    async def leave(self, room: int, member) -> None:
        members = self.rooms.get(room, set())
        members.discard(member)
        if not members:
            self.rooms.pop(room, None)
        if not self.rooms and self.task:
            self.task.cancel()
            self.task = None

    def deliver(self, event: dict) -> None:
        for member in list(self.rooms.get(event["room"], ())):
            member.on_moderation(event)

    async def _listen(self, ready: asyncio.Event) -> None:
        while True:
            client = redis.asyncio.from_url(
                settings.REDIS_URL, decode_responses=True, socket_timeout=20
            )
            try:
                async with client.pubsub() as pubsub:
                    await pubsub.subscribe(CHANNEL)
                    while True:
                        message = await pubsub.get_message(timeout=1.0)
                        if message is None:
                            continue
                        if message["type"] == "subscribe":
                            ready.set()
                        elif message["type"] == "message":
                            self.deliver(json.loads(message["data"]))
            except RedisError:
                logger.warning("moderation subscription lost; retrying")
                await asyncio.sleep(1)
            finally:
                await client.aclose()


_buses: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Bus] = weakref.WeakKeyDictionary()


def get_bus() -> Bus:
    loop = asyncio.get_running_loop()
    if loop not in _buses:
        _buses[loop] = Bus()
    return _buses[loop]
