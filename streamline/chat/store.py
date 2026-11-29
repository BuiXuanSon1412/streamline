"""Chat messages in one Redis stream per channel.

The stream entry id is the canonical, monotonic message id. Entries are trimmed only
after they have been written to Postgres (see writer.py), never on append.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from streamline.core.redis import get_redis

# ASCII digits only and nothing after them: Redis accepts no more than that.
ID_PATTERN = re.compile(r"\A[0-9]{1,15}-[0-9]{1,10}\Z")
START = "0-0"
# Channels with messages not yet in Postgres, so the writer knows where to look.
STREAMS_KEY = "chat:streams"

# Appends and returns the new id together with the one before it, atomically, so a
# subscriber can tell whether it missed anything in between.
_APPEND = """
local restriction = redis.call('GET', KEYS[3])
if restriction == 'ban' or restriction == 'timeout' then return false end
local last = redis.call('XREVRANGE', KEYS[1], '+', '-', 'COUNT', 1)
local previous = '0-0'
if #last > 0 then previous = last[1][1] end
local id = redis.call('XADD', KEYS[1], '*', 'user_id', ARGV[1], 'user', ARGV[2], 'text', ARGV[3])
redis.call('SADD', KEYS[2], ARGV[4])
return {id, previous}
"""


@dataclass(frozen=True)
class Message:
    id: str
    user: str
    text: str
    user_id: int

    @property
    def sent_at(self) -> datetime:
        return datetime.fromtimestamp(id_order(self.id)[0] / 1000, tz=UTC)

    def frame(self) -> dict:
        return {
            "type": "msg",
            "id": self.id,
            "user": self.user,
            "text": self.text,
            "ts": self.sent_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }


def id_order(message_id: str) -> tuple[int, int]:
    milliseconds, _, sequence = message_id.partition("-")
    return int(milliseconds), int(sequence)


def sortable(message_id: str) -> str:
    """The form stored in Postgres: zero-padded, so text order is id order."""
    milliseconds, sequence = id_order(message_id)
    return f"{milliseconds:015d}-{sequence:010d}"


def unpadded(stored_id: str) -> str:
    milliseconds, sequence = id_order(stored_id)
    return f"{milliseconds}-{sequence}"


def stream_key(channel_id: int) -> str:
    return f"chat:stream:{channel_id}"


def to_message(entry: tuple[str, dict]) -> Message:
    entry_id, fields = entry
    return Message(entry_id, fields["user"], fields["text"], int(fields["user_id"]))


def append(
    channel_id: int, user_id: int, username: str, text: str, restriction_key: str = ""
) -> tuple[Message, str] | None:
    """Store a message. Returns it with the id of the message before it, or None if
    the user has been restricted meanwhile: the same script checks and appends, so no
    message can slip in after moderation has set the key."""
    keys = (stream_key(channel_id), STREAMS_KEY, restriction_key)
    result = get_redis().eval(_APPEND, 3, *keys, user_id, username, text, channel_id)
    if not result:
        return None
    message_id, previous = result
    return Message(message_id, username, text, user_id), previous


def last_id(channel_id: int) -> str:
    entries = get_redis().xrevrange(stream_key(channel_id), count=1)
    return entries[0][0] if entries else START


def read_after(channel_id: int, after: str, upto: str = "+", count: int = 500) -> list[Message]:
    """Messages with after < id <= upto, oldest first."""
    entries = get_redis().xrange(stream_key(channel_id), min=f"({after}", max=upto, count=count)
    return [to_message(entry) for entry in entries]


def read_before(
    channel_id: int, before: str | None, limit: int, after: str | None = None
) -> list[Message]:
    """The newest `limit` messages with after < id < before, oldest first."""
    entries = get_redis().xrevrange(
        stream_key(channel_id),
        max=f"({before}" if before else "+",
        min=f"({after}" if after else "-",
        count=limit,
    )
    return [to_message(entry) for entry in reversed(entries)]


def get(channel_id: int, message_id: str) -> Message | None:
    entries = get_redis().xrange(stream_key(channel_id), min=message_id, max=message_id)
    return to_message(entries[0]) if entries else None


def all_messages(channel_id: int) -> list[Message]:
    return [to_message(entry) for entry in get_redis().xrange(stream_key(channel_id))]


def remove(channel_id: int, message_ids: list[str]) -> None:
    if message_ids:
        get_redis().xdel(stream_key(channel_id), *message_ids)
