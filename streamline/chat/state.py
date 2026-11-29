"""What a chat check needs to know, cached in Redis. Postgres is the truth.

chat:room:<channel_id>             owner, moderators, modes and banned terms
chat:ban:<channel_id>:<user_id>    "ok", "ban" or "timeout" (expiring with the timeout)

Saving or deleting the underlying rows drops the cache once the change commits;
short expiry times bound anything that slips through.
"""

import json
from dataclasses import dataclass

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from streamline.channels.models import Channel
from streamline.core.redis import get_redis

from .models import Ban, BannedTerm, ChannelRole

ROOM_TTL = 10
NOT_BANNED_TTL = 30
PERMANENT_TTL = 3600


@dataclass(frozen=True)
class Room:
    owner_id: int
    moderator_ids: list[int]
    slow_mode_seconds: int
    followers_only: bool
    banned_terms: list[str]

    def is_staff(self, user_id: int) -> bool:
        return user_id == self.owner_id or user_id in self.moderator_ids


@dataclass(frozen=True)
class Restriction:
    permanent: bool
    seconds_left: int | None = None


def _room_key(channel_id: int) -> str:
    return f"chat:room:{channel_id}"


def ban_key(channel_id: int, user_id: int) -> str:
    return f"chat:ban:{channel_id}:{user_id}"


def room(channel_id: int) -> Room:
    redis = get_redis()
    if cached := redis.get(_room_key(channel_id)):
        return Room(**json.loads(cached))
    channel = Channel.objects.get(pk=channel_id)
    data = {
        "owner_id": channel.owner_id,
        "moderator_ids": list(channel.roles.values_list("user_id", flat=True)),
        "slow_mode_seconds": channel.slow_mode_seconds,
        "followers_only": channel.followers_only,
        "banned_terms": [
            term.casefold() for term in channel.banned_terms.values_list("term", flat=True)
        ],
    }
    redis.set(_room_key(channel_id), json.dumps(data), ex=ROOM_TTL)
    return Room(**data)


def restriction(channel_id: int, user_id: int) -> Restriction | None:
    redis = get_redis()
    key = ban_key(channel_id, user_id)
    cached = redis.get(key)
    if cached == "ok":
        return None
    if cached == "ban":
        return Restriction(permanent=True)
    if cached == "timeout" and (left := redis.ttl(key)) > 0:
        return Restriction(permanent=False, seconds_left=left)

    ban = Ban.objects.filter(channel_id=channel_id, user_id=user_id).first()
    left = None
    if ban and ban.until:
        left = int((ban.until - timezone.now()).total_seconds()) + 1
    # NX: never overwrite what a moderation action wrote while we were reading.
    if ban is None or (left is not None and left <= 0):
        redis.set(key, "ok", ex=NOT_BANNED_TTL, nx=True)
        return None
    if left is None:
        redis.set(key, "ban", ex=PERMANENT_TTL, nx=True)
        return Restriction(permanent=True)
    redis.set(key, "timeout", ex=left, nx=True)
    return Restriction(permanent=False, seconds_left=left)


def set_restriction(channel_id: int, user_id: int, banned: bool, seconds: int | None = None):
    """Written by moderation after it commits. It overwrites, and readers only fill an
    empty key (NX), so a concurrent read cannot put the old state back."""
    key = ban_key(channel_id, user_id)
    if not banned:
        get_redis().set(key, "ok", ex=NOT_BANNED_TTL)
    elif seconds is None:
        get_redis().set(key, "ban", ex=PERMANENT_TTL)
    else:
        get_redis().set(key, "timeout", ex=seconds)


def _drop_later(key: str) -> None:
    transaction.on_commit(lambda: get_redis().delete(key))


@receiver([post_save, post_delete], sender=Channel)
def _channel_changed(sender, instance: Channel, **kwargs) -> None:
    _drop_later(_room_key(instance.pk))


@receiver([post_save, post_delete], sender=ChannelRole)
@receiver([post_save, post_delete], sender=BannedTerm)
def _room_rows_changed(sender, instance, **kwargs) -> None:
    _drop_later(_room_key(instance.channel_id))


@receiver([post_save, post_delete], sender=Ban)
def _ban_changed(sender, instance: Ban, **kwargs) -> None:
    _drop_later(ban_key(instance.channel_id, instance.user_id))
