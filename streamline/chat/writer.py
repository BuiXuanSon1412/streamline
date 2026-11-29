"""Write-behind: copy chat streams to Postgres.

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
    keep = settings.CHAT_STREAM_MAXLEN
    if redis.xlen(key) <= keep:
        return
    newest = redis.xrevrange(key, count=keep)
    boundary = newest[-1][0]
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


def persist_all() -> None:
    for channel_id in get_redis().smembers(store.STREAMS_KEY):
        try:
            persist_channel(int(channel_id))
        except Exception:  # One bad channel must not stop the others; it is retried.
            logger.exception("could not persist chat of channel %s", channel_id)
