"""How a stored message reaches the connected sockets.

Two implementations behind one interface, chosen by CHAT_FANOUT. Delivery may be lossy
or out of order: each consumer repairs that from the stream (see consumers.py).

"group"   the channel layer's group send: one copy through Redis per socket.
"pubsub"  one subscription per process: one copy through Redis per process, which
          then hands it to its own sockets. See docs/BENCHMARKS.md for the difference.
"""

import asyncio
import json
import weakref
from typing import Protocol

from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings

from streamline.core.redis import get_redis

from .bus import Bus, get_bus

CHANNEL = "chat:messages"


class Fanout(Protocol):
    async def join(self, room: int, consumer) -> None: ...

    async def leave(self, room: int, consumer) -> None: ...

    async def publish(self, room: int, event: dict) -> None:
        """Have `consumer.deliver(event)` called on every member of the room."""


class ChannelLayerFanout:
    """The channel layer's group send. Consumers receive it as `chat.event`.

    Calls are limited per process: the layer's Redis pool holds 100 connections and
    raises beyond that. Without the limit, sockets closing together failed to leave
    their group and stayed in it for a day, slowing every later message.
    """

    CONCURRENCY = 50

    def __init__(self) -> None:
        self._slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _slot(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if loop not in self._slots:
            self._slots[loop] = asyncio.Semaphore(self.CONCURRENCY)
        return self._slots[loop]

    @staticmethod
    def _group(room: int) -> str:
        return f"chat.{room}"

    async def join(self, room: int, consumer) -> None:
        async with self._slot():
            await get_channel_layer().group_add(self._group(room), consumer.channel_name)

    async def leave(self, room: int, consumer) -> None:
        async with self._slot():
            await get_channel_layer().group_discard(self._group(room), consumer.channel_name)

    async def publish(self, room: int, event: dict) -> None:
        async with self._slot():
            await get_channel_layer().group_send(
                self._group(room), {"type": "chat.event", "event": event}
            )


class LocalFanout:
    """Redis pub/sub to each process, then straight to the sockets of that process.

    All rooms share one pub/sub channel, so every process sees every message. With a
    few API processes that is far cheaper than a copy per socket.
    """

    @staticmethod
    def _bus() -> Bus:
        return get_bus(CHANNEL, "deliver")

    async def join(self, room: int, consumer) -> None:
        await self._bus().join(room, consumer)

    async def leave(self, room: int, consumer) -> None:
        await self._bus().leave(room, consumer)

    async def publish(self, room: int, event: dict) -> None:
        payload = json.dumps({"room": room, **event})
        await sync_to_async(get_redis().publish, thread_sensitive=False)(CHANNEL, payload)


_IMPLEMENTATIONS: dict[str, Fanout] = {"group": ChannelLayerFanout(), "pubsub": LocalFanout()}


def get_fanout() -> Fanout:
    return _IMPLEMENTATIONS[settings.CHAT_FANOUT]
