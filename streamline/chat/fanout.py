"""How a stored message reaches the connected sockets.

Behind an interface so M6 can compare implementations. Delivery may be lossy or out of
order: each consumer repairs that from the stream (see consumers.py).
"""

from typing import Protocol

from channels.layers import get_channel_layer


class Fanout(Protocol):
    async def join(self, room: int, consumer) -> None: ...

    async def leave(self, room: int, consumer) -> None: ...

    async def publish(self, room: int, event: dict) -> None:
        """Have `consumer.on_event(event)` called on every member of the room."""


class ChannelLayerFanout:
    """The channel layer's group send. Consumers receive it as `chat.event`."""

    @staticmethod
    def _group(room: int) -> str:
        return f"chat.{room}"

    async def join(self, room: int, consumer) -> None:
        await get_channel_layer().group_add(self._group(room), consumer.channel_name)

    async def leave(self, room: int, consumer) -> None:
        await get_channel_layer().group_discard(self._group(room), consumer.channel_name)

    async def publish(self, room: int, event: dict) -> None:
        await get_channel_layer().group_send(
            self._group(room), {"type": "chat.event", "event": event}
        )


fanout: Fanout = ChannelLayerFanout()
