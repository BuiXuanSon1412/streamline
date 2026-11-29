"""Events over Redis pub/sub, one subscription per process and kind.

Each process delivers an event to its own connections in the room: moderation events
always, chat messages when CHAT_FANOUT is "pubsub". Pub/sub does not store anything:
a client that was away re-reads history when it reconnects, and members that can
repair a gap are told to when the subscription is re-established.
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

    def __init__(self, channel: str = CHANNEL, handler: str = "on_moderation") -> None:
        self.channel = channel
        self.handler = handler
        self.rooms: dict[int, set] = {}
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()

    async def join(self, room: int, member) -> None:
        """The handler method of `member` is called for events of the room."""
        self.rooms.setdefault(room, set()).add(member)
        if self.task is None or self.task.done():
            self.ready = asyncio.Event()
            self.task = asyncio.create_task(self._listen(self.ready))
        try:
            await asyncio.wait_for(self.ready.wait(), 5)
        except TimeoutError:
            logger.warning("events from %s are not available yet", self.channel)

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
            getattr(member, self.handler)(event)

    def _resubscribed(self) -> None:
        """Something may have been missed while the subscription was down."""
        for members in list(self.rooms.values()):
            for member in list(members):
                if resync := getattr(member, "resync", None):
                    resync()

    async def _listen(self, ready: asyncio.Event) -> None:
        while True:
            client = redis.asyncio.from_url(
                settings.REDIS_URL, decode_responses=True, socket_timeout=20
            )
            try:
                async with client.pubsub() as pubsub:
                    await pubsub.subscribe(self.channel)
                    while True:
                        message = await pubsub.get_message(timeout=1.0)
                        if message is None:
                            continue
                        if message["type"] == "subscribe":
                            if ready.is_set():  # Again, after the connection was lost.
                                self._resubscribed()
                            ready.set()
                        elif message["type"] == "message":
                            self.deliver(json.loads(message["data"]))
            except RedisError:
                logger.warning("subscription to %s lost; retrying", self.channel)
                await asyncio.sleep(1)
            finally:
                await client.aclose()


_buses: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, Bus]] = (
    weakref.WeakKeyDictionary()
)


def get_bus(channel: str = CHANNEL, handler: str = "on_moderation") -> Bus:
    """This process's bus for a pub/sub channel."""
    buses = _buses.setdefault(asyncio.get_running_loop(), {})
    if channel not in buses:
        buses[channel] = Bus(channel, handler)
    return buses[channel]
