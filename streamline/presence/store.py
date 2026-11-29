"""Viewer presence and the live ranking, both in Redis and both rebuildable.

presence:<channel_id>      sorted set of viewers, scored by their last heartbeat
discovery:all              sorted set of live channel ids, scored by viewers
discovery:cat:<category>   the same, per category
"""

import time

from streamline.core.redis import get_redis

# A viewer counts while their last heartbeat is newer than this.
WINDOW_SECONDS = 45

ALL_KEY = "discovery:all"
CATEGORIES_KEY = "discovery:categories"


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


# One address may stand for at most `limit` anonymous viewers of a channel at a time,
# so made-up browser ids cannot inflate the count without bound.
_ADMIT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1] - ARGV[3])
if not redis.call('ZSCORE', KEYS[1], ARGV[2])
    and redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[4]) then
  return 0
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""


def admit_anonymous(channel_id: int, address: str, session_id: str, limit: int) -> bool:
    key = f"presence:ip:{channel_id}:{address}"
    return bool(get_redis().eval(_ADMIT, 1, key, time.time(), session_id, WINDOW_SECONDS, limit))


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


def add_live(channel_id: int, category: str) -> None:
    """List a channel as soon as it goes live; the next tick fills in its count."""
    pipeline = get_redis().pipeline()
    pipeline.zadd(ALL_KEY, {channel_id: 0}, nx=True)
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
