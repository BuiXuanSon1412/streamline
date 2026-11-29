"""The checks every chat message passes, in order, each with its own error code."""

import hashlib
import unicodedata
import uuid

from django.conf import settings

from streamline.channels.models import Follow
from streamline.core.redis import get_redis

from . import state, store

MAX_LENGTH = 500
DUPLICATE_SECONDS = 30
# Directional overrides can make text read differently from what was typed.
BIDI_CONTROLS = {chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))}

# A sliding window kept in one script, so concurrent messages cannot slip past it.
# Returns 0 when allowed, otherwise the milliseconds until a slot frees up.
_RATE_LIMIT = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local window = tonumber(ARGV[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  if not oldest[2] then return window end  -- a limit of zero
  return oldest[2] + window - now
end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 0
"""


class ChatError(Exception):
    def __init__(self, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retry_after = retry_after

    def frame(self) -> dict:
        frame = {"type": "error", "code": self.code, "message": self.message}
        if self.retry_after is not None:
            frame["retry_after"] = self.retry_after
        return frame


def clean_text(text: str) -> str:
    """Turn line breaks and tabs into spaces and drop other control characters."""
    kept = []
    for char in text:
        if char in "\n\r\t  ":
            kept.append(" ")
        elif unicodedata.category(char) not in {"Cc", "Cs"} and char not in BIDI_CONTROLS:
            kept.append(char)
    return "".join(kept).strip()


def fold(text: str) -> str:
    """The form text is compared in: compatibility characters unified, invisible format
    characters removed, case ignored. It is never stored or shown."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(c for c in text if unicodedata.category(c) != "Cf").casefold()


def _check_restriction(channel_id: int, user_id: int) -> None:
    if found := state.restriction(channel_id, user_id):
        if found.permanent:
            raise ChatError("banned", "You are banned from this chat.")
        raise ChatError("timed_out", "You are timed out.", found.seconds_left)


def _check_modes(room: state.Room, channel_id: int, user_id: int) -> str | None:
    """Followers-only and slow mode. Returns the slow-mode key that was claimed."""
    if (
        room.followers_only
        and not Follow.objects.filter(channel_id=channel_id, user_id=user_id).exists()
    ):
        raise ChatError("followers_only", "Only followers can chat here.")
    if not room.slow_mode_seconds:
        return None
    redis = get_redis()
    key = f"chat:slow:{channel_id}:{user_id}"
    if not redis.set(key, 1, nx=True, ex=room.slow_mode_seconds):
        raise ChatError("slow_mode", "Slow mode is on.", max(redis.ttl(key), 1))
    return key


def _check_rate(user_id: int) -> None:
    wait = get_redis().eval(
        _RATE_LIMIT,
        1,
        f"chat:rate:{user_id}",
        settings.CHAT_RATE_WINDOW_SECONDS * 1000,
        settings.CHAT_RATE_LIMIT,
        uuid.uuid4().hex,
    )
    if wait:
        raise ChatError("rate_limited", "You are sending messages too fast.", wait // 1000 + 1)


def _check_content(room: state.Room, channel_id: int, user_id: int, text: str) -> None:
    folded = fold(text)
    if any((blocked := fold(term)) and blocked in folded for term in room.banned_terms):
        raise ChatError("banned_term", "Your message contains a blocked term.")
    digest = hashlib.sha256(" ".join(folded.split()).encode()).hexdigest()
    key = f"chat:dup:{channel_id}:{user_id}:{digest}"
    if not get_redis().set(key, 1, nx=True, ex=DUPLICATE_SECONDS):
        raise ChatError("duplicate", "You just sent that.")


def post_message(channel_id: int, user, text: object) -> tuple[store.Message, str]:
    """Check and store one message from `user` (None when anonymous)."""
    if user is None:
        raise ChatError("auth_required", "Log in to chat.")
    _check_restriction(channel_id, user.pk)
    room = state.room(channel_id)
    # The owner and moderators are not subject to the channel's chat modes.
    slow_key = None if room.is_staff(user.pk) else _check_modes(room, channel_id, user.pk)
    try:
        _check_rate(user.pk)
        if not isinstance(text, str):
            raise ChatError("bad_frame", "The message text is missing.")
        text = clean_text(text)
        if not text:
            raise ChatError("empty", "The message is empty.")
        if len(text) > MAX_LENGTH:
            raise ChatError("too_long", f"Messages are limited to {MAX_LENGTH} characters.")
        _check_content(room, channel_id, user.pk, text)
    except ChatError:
        if slow_key:  # A rejected message must not use up the slow-mode slot.
            get_redis().delete(slow_key)
        raise
    key = state.ban_key(channel_id, user.pk)
    if stored := store.append(channel_id, user.pk, user.username, text, key):
        return stored
    _check_restriction(channel_id, user.pk)  # Restricted while we were checking.
    raise ChatError("timed_out", "You are timed out.")
