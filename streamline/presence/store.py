"""Viewer presence and the live ranking, both in Redis and both rebuildable.

presence:<channel_id>      sorted set of viewers, scored by their last heartbeat
discovery:all              sorted set of live channel ids, scored by viewers
discovery:cat:<category>   the same, per category
discovery:live             hash of live channel slug -> id, for heartbeats
"""

import time

from streamline.core.redis import get_redis

# A viewer counts while their last heartbeat is newer than this.
WINDOW_SECONDS = 45

ALL_KEY = "discovery:all"
CATEGORIES_KEY = "discovery:categories"
LIVE_SLUGS_KEY = "discovery:live"


def _presence_key(channel_id: int) -> str:
    return f"presence:{channel_id}"


def _category_key(category: str) -> str:
    return f"discovery:cat:{category.strip().casefold()}"


def touch(channel_id: int, viewer: str, now: float | None = None) -> None:
    """Record a heartbeat. The same viewer (one user, or one browser) counts once."""
    key = _presence_key(channel_id)
    redis = get_redis()
    redis.zadd(key, {viewer: now or time.time()})
    redis.expire(key, WINDOW_SECONDS * 2)


# A whole heartbeat in one round trip. With a second key, the viewer is anonymous: one
# address may stand for at most `limit` anonymous viewers of a channel at a time, so
# made-up browser ids cannot inflate the count without bound.
_HEARTBEAT = """
local now, viewer, window = tonumber(ARGV[1]), ARGV[2], tonumber(ARGV[3])
local admitted = true
if KEYS[2] then
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - window)
  if not redis.call('ZSCORE', KEYS[2], viewer)
      and redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then
    admitted = false
  else
    redis.call('ZADD', KEYS[2], now, viewer)
    redis.call('EXPIRE', KEYS[2], window)
  end
end
if admitted then
  redis.call('ZADD', KEYS[1], now, viewer)
  redis.call('EXPIRE', KEYS[1], window * 2)
end
return redis.call('ZCOUNT', KEYS[1], '(' .. (now - window), '+inf')
"""


def heartbeat(channel_id: int, viewer: str, address: str | None = None, limit: int = 0) -> int:
    """Record a heartbeat and return the viewer count. Give `address` and `limit` for
    an anonymous viewer."""
    keys = [_presence_key(channel_id)]
    if address is not None:
        keys.append(f"presence:ip:{channel_id}:{address}")
    args = (time.time(), viewer, WINDOW_SECONDS, limit)
    return get_redis().eval(_HEARTBEAT, len(keys), *keys, *args)


def live_channel(slug: str) -> int | None:
    """The id of a live channel, if Redis knows it as live."""
    found = get_redis().hget(LIVE_SLUGS_KEY, slug)
    return int(found) if found else None


def replace_live(channels: dict[str, int]) -> None:
    """Atomically replace the live channels, given as slug -> id."""
    pipeline = get_redis().pipeline(transaction=True)
    pipeline.delete(LIVE_SLUGS_KEY)
    if channels:
        pipeline.hset(LIVE_SLUGS_KEY, mapping=channels)
    pipeline.execute()


def count(channel_id: int, now: float | None = None) -> int:
    cutoff = (now or time.time()) - WINDOW_SECONDS
    return get_redis().zcount(_presence_key(channel_id), f"({cutoff}", "+inf")


def prune_and_count(channel_ids: list[int], now: float | None = None) -> dict[int, int]:
    cutoff = (now or time.time()) - WINDOW_SECONDS
    pipeline = get_redis().pipeline(transaction=False)
    for channel_id in channel_ids:
        pipeline.zremrangebyscore(_presence_key(channel_id), "-inf", cutoff)
        pipeline.zcard(_presence_key(channel_id))
    return dict(zip(channel_ids, pipeline.execute()[1::2], strict=True))


def add_live(channel_id: int, slug: str, category: str) -> None:
    """List a channel as soon as it goes live; the next tick fills in its count."""
    pipeline = get_redis().pipeline()
    pipeline.zadd(ALL_KEY, {channel_id: 0}, nx=True)
    pipeline.hset(LIVE_SLUGS_KEY, slug, channel_id)
    if category.strip():
        pipeline.zadd(_category_key(category), {channel_id: 0}, nx=True)
        pipeline.sadd(CATEGORIES_KEY, _category_key(category))
    pipeline.execute()


def replace_ranking(entries: list[tuple[int, str, int]]) -> None:
    """Atomically rebuild the ranking from (channel_id, category, viewers) entries."""
    rankings: dict[str, dict[int, int]] = {}
    for channel_id, category, viewers in entries:
        rankings.setdefault(ALL_KEY, {})[channel_id] = viewers
        if category.strip():
            rankings.setdefault(_category_key(category), {})[channel_id] = viewers

    redis = get_redis()
    stale = redis.smembers(CATEGORIES_KEY)
    pipeline = redis.pipeline(transaction=True)
    pipeline.delete(ALL_KEY, CATEGORIES_KEY, *stale, *rankings)
    for key, members in rankings.items():
        pipeline.zadd(key, members)
        if key != ALL_KEY:
            pipeline.sadd(CATEGORIES_KEY, key)
    pipeline.execute()


def top(limit: int, category: str = "") -> list[tuple[int, int]]:
    """The most watched live channels as (channel_id, viewers)."""
    key = _category_key(category) if category.strip() else ALL_KEY
    rows = get_redis().zrevrange(key, 0, limit - 1, withscores=True)
    return [(int(channel_id), int(viewers)) for channel_id, viewers in rows]
