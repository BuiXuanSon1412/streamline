"""Chat messages in one capped Redis stream per channel.

The stream entry id is the canonical, monotonic message id.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.conf import settings

from streamline.core.redis import get_redis

ID_PATTERN = re.compile(r"^\d{1,15}-\d{1,10}$")
START = "0-0"

# Appends and returns the new id together with the one before it, atomically, so a
# subscriber can tell whether it missed anything in between.
_APPEND = """
local last = redis.call('XREVRANGE', KEYS[1], '+', '-', 'COUNT', 1)
local previous = '0-0'
if #last > 0 then previous = last[1][1] end
local id = redis.call('XADD', KEYS[1], 'MAXLEN', '~', ARGV[1], '*',
                      'user_id', ARGV[2], 'user', ARGV[3], 'text', ARGV[4])
return {id, previous}
"""


@dataclass(frozen=True)
class Message:
    id: str
    user: str
    text: str

    def frame(self) -> dict:
        sent = datetime.fromtimestamp(int(self.id.split("-")[0]) / 1000, tz=UTC)
        return {
            "type": "msg",
            "id": self.id,
            "user": self.user,
            "text": self.text,
            "ts": sent.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }


def id_order(message_id: str) -> tuple[int, int]:
    milliseconds, _, sequence = message_id.partition("-")
    return int(milliseconds), int(sequence)


def _key(channel_id: int) -> str:
    return f"chat:stream:{channel_id}"


def _message(entry: tuple[str, dict]) -> Message:
    entry_id, fields = entry
    return Message(entry_id, fields["user"], fields["text"])


def append(channel_id: int, user_id: int, username: str, text: str) -> tuple[Message, str]:
    """Store a message. Returns it with the id of the message before it."""
    message_id, previous = get_redis().eval(
        _APPEND, 1, _key(channel_id), settings.CHAT_STREAM_MAXLEN, user_id, username, text
    )
    return Message(message_id, username, text), previous


def last_id(channel_id: int) -> str:
    entries = get_redis().xrevrange(_key(channel_id), count=1)
    return entries[0][0] if entries else START


def read_after(channel_id: int, after: str, upto: str = "+", count: int = 500) -> list[Message]:
    """Messages with after < id <= upto, oldest first."""
    entries = get_redis().xrange(_key(channel_id), min=f"({after}", max=upto, count=count)
    return [_message(entry) for entry in entries]


def read_before(channel_id: int, before: str | None, limit: int) -> list[Message]:
    """The newest `limit` messages older than `before`, oldest first."""
    maximum = f"({before}" if before else "+"
    entries = get_redis().xrevrange(_key(channel_id), max=maximum, count=limit)
    return [_message(entry) for entry in reversed(entries)]


def replay_start(channel_id: int, after: str, limit: int) -> tuple[str, bool]:
    """Where to resume from. If more than `limit` messages were missed, skip the oldest
    and report the gap."""
    newest = get_redis().xrevrange(_key(channel_id), min=f"({after}", count=limit + 1)
    if len(newest) > limit:
        return newest[limit][0], True
    return after, False
