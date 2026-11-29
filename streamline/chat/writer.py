"""Write-behind: copy chat streams to Postgres.

Only channels with something still to be written are visited (store.STREAMS_KEY).

A consumer group reads batches, inserts them ignoring conflicts, and acknowledges
only after the commit. Delivery is at least once and the insert is idempotent on
(channel_id, stream_id), so a crash at any point leaves each message exactly once.
"""

import logging

import redis as redis_errors
from django.conf import settings
from django.db import transaction

from streamline.accounts.models import User
from streamline.channels.models import Channel
from streamline.core.redis import get_redis

from . import store
from .models import ChatMessage

logger = logging.getLogger(__name__)

GROUP = "writer"
# One name for all writers: what matters for recovery is how long an entry is pending.
CONSUMER = "writer"
BATCH = 500
TRIM_BATCH = 10_000  # Most entries removed from a stream in one pass.

# Forget the channel if everything in its stream is stored. One script, so a message
# appended at the same moment cannot be overlooked: appending adds the channel again.
_FORGET_IF_DRAINED = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  for _, group in ipairs(redis.call('XINFO', 'GROUPS', KEYS[1])) do
    local info = {}
    for i = 1, #group, 2 do info[group[i]] = group[i + 1] end
    if info['name'] == ARGV[1] then
      local after = '(' .. info['last-delivered-id']
      if info['pending'] > 0
          or #redis.call('XRANGE', KEYS[1], after, '+', 'COUNT', 1) > 0 then
        return 0
      end
      return redis.call('SREM', KEYS[2], ARGV[2])
    end
  end
  return 0
end
return redis.call('SREM', KEYS[2], ARGV[2])
"""


def _forget_if_drained(channel_id: int) -> None:
    keys = (store.stream_key(channel_id), store.STREAMS_KEY)
    get_redis().eval(_FORGET_IF_DRAINED, 2, *keys, GROUP, channel_id)


def _ensure_group(key: str) -> None:
    try:
        get_redis().xgroup_create(key, GROUP, id="0")
    except redis_errors.ResponseError as error:
        if "BUSYGROUP" not in str(error):
            raise


def _store(channel_id: int, entries: list) -> None:
    if not entries:
        return
    # Entries removed by a moderator come back without fields; just acknowledge them.
    messages = [store.to_message(entry) for entry in entries if entry[1]]
    users = set(
        User.objects.filter(pk__in={m.user_id for m in messages}).values_list("pk", flat=True)
    )
    with transaction.atomic():
        ChatMessage.objects.bulk_create(
            [
                ChatMessage(
                    channel_id=channel_id,
                    stream_id=store.sortable(m.id),
                    user_id=m.user_id,
                    text=m.text,
                    created_at=m.sent_at,
                )
                for m in messages
                if m.user_id in users  # A deleted account takes its messages with it.
            ],
            ignore_conflicts=True,  # Redelivery, or a moderator stored it first.
        )
    get_redis().xack(store.stream_key(channel_id), GROUP, *[entry[0] for entry in entries])


def _trim(channel_id: int) -> None:
    """Keep the newest CHAT_STREAM_MAXLEN entries, plus anything not yet in Postgres."""
    redis = get_redis()
    key = store.stream_key(channel_id)
    excess = redis.xlen(key) - settings.CHAT_STREAM_MAXLEN
    if excess <= 0:
        return
    # Found from the old end, so the cost follows what is removed, not what is kept:
    # reading back the whole kept part on every pass could not keep up with busy chats.
    oldest = redis.xrange(key, count=min(excess, TRIM_BATCH) + 1)
    boundary = oldest[-1][0]  # The first entry to keep.
    pending = redis.xpending(key, GROUP)
    group = next(g for g in redis.xinfo_groups(key) if g["name"] == GROUP)
    # Not yet stored: anything pending, and anything after the last entry handed out.
    unstored_from = pending["min"] if pending["pending"] else group["last-delivered-id"]
    redis.xtrim(key, minid=min(boundary, unstored_from, key=store.id_order), approximate=False)


def persist_channel(channel_id: int) -> None:
    redis = get_redis()
    key = store.stream_key(channel_id)
    if not Channel.objects.filter(pk=channel_id).exists():
        redis.delete(key)
        redis.srem(store.STREAMS_KEY, channel_id)
        return
    if not redis.exists(key):
        _forget_if_drained(channel_id)
        return
    _ensure_group(key)

    # First take over what a crashed writer read but never acknowledged.
    cursor = "0-0"
    while True:
        cursor, entries, *_ = redis.xautoclaim(
            key, GROUP, CONSUMER, settings.CHAT_CLAIM_IDLE_MS, start_id=cursor, count=BATCH
        )
        _store(channel_id, entries)
        if cursor == "0-0":
            break

    while True:
        response = redis.xreadgroup(GROUP, CONSUMER, {key: ">"}, count=BATCH)
        if not response:
            break
        _store(channel_id, response[0][1] if isinstance(response, list) else response[key][0])
    _trim(channel_id)
    _forget_if_drained(channel_id)


def persist_all() -> None:
    for channel_id in get_redis().smembers(store.STREAMS_KEY):
        try:
            persist_channel(int(channel_id))
        except Exception:  # One bad channel must not stop the others; it is retried.
            logger.exception("could not persist chat of channel %s", channel_id)
