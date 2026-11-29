"""Go-live fan-out.

`fan_out_live` walks the followers in id order and hands each range to its own task.
Every task can be run again, or crash and be redelivered, without duplicates: the
set of followers is fixed at the session start and inserts ignore conflicts.
"""

from celery import shared_task
from django.conf import settings
from django.db import DatabaseError

from streamline.channels.models import Follow, StreamSession

from .models import Notification

RETRY = {
    "autoretry_for": (DatabaseError,),
    "retry_backoff": True,
    "max_retries": 5,
    "reject_on_worker_lost": True,
}


def _followers_at_start(session: StreamSession):
    return Follow.objects.filter(channel_id=session.channel_id, created_at__lte=session.started_at)


@shared_task(**RETRY)
def fan_out_live(session_id: int) -> None:
    session = StreamSession.objects.filter(pk=session_id).first()
    if session is None:
        return
    followers = _followers_at_start(session)
    after = 0
    size = settings.NOTIFY_CHUNK_SIZE
    while True:
        ids = list(
            followers.filter(pk__gt=after).order_by("pk").values_list("pk", flat=True)[:size]
        )
        if not ids:
            return
        notify_chunk.delay(session_id, after, ids[-1])
        after = ids[-1]


@shared_task(**RETRY)
def notify_chunk(session_id: int, after_id: int, upto_id: int) -> None:
    """Notify the followers whose follow id is in (after_id, upto_id]."""
    session = StreamSession.objects.filter(pk=session_id).first()
    if session is None:
        return
    user_ids = (
        _followers_at_start(session)
        .filter(pk__gt=after_id, pk__lte=upto_id)
        .values_list("user_id", flat=True)
    )
    Notification.objects.bulk_create(
        [
            Notification(
                user_id=user_id,
                type=Notification.Type.LIVE,
                channel_id=session.channel_id,
                session_id=session_id,
            )
            for user_id in user_ids
        ],
        ignore_conflicts=True,
    )
