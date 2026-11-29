"""Stream session state machine. Every operation is idempotent.

A publisher that drops only marks the session `disconnected_at`. The session ends
once that is older than the reconnect grace period; until then a reconnect resumes
it. All changes for one channel are serialised by locking the channel row.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from streamline.channels.models import Channel, StreamSession
from streamline.notifications.tasks import fan_out_live
from streamline.presence import store as presence

logger = logging.getLogger(__name__)


def grace_period() -> timedelta:
    return timedelta(seconds=settings.STREAM_RECONNECT_GRACE_SECONDS)


def _lock_channel(channel_id: int) -> None:
    Channel.objects.select_for_update().only("id").get(pk=channel_id)


def _end(session: StreamSession) -> None:
    session.status = StreamSession.Status.ENDED
    session.ended_at = session.disconnected_at
    session.save(update_fields=["status", "ended_at"])
    logger.info("session %s ended", session.pk)


def _resume(session: StreamSession, source_id: str) -> None:
    session.status = StreamSession.Status.LIVE
    session.ended_at = None
    session.disconnected_at = None
    session.source_id = source_id
    session.save(update_fields=["status", "ended_at", "disconnected_at", "source_id"])


def stream_ready(
    channel: Channel, source_id: str, now: datetime | None = None
) -> tuple[StreamSession, bool]:
    """A publisher is live. Returns (session, is_new); a resumed session is not new."""
    now = now or timezone.now()
    with transaction.atomic():
        _lock_channel(channel.pk)
        sessions = StreamSession.objects.filter(channel=channel)
        live = sessions.filter(status=StreamSession.Status.LIVE).first()
        if live:
            if live.disconnected_at and now - live.disconnected_at >= grace_period():
                _end(live)  # The delayed end task has not run yet.
            else:
                _resume(live, source_id)
                return live, False

        recent = (
            sessions.filter(status=StreamSession.Status.ENDED, ended_at__gt=now - grace_period())
            .order_by("-ended_at")
            .first()
        )
        if recent:
            _resume(recent, source_id)
            return recent, False

        session = StreamSession.objects.create(channel=channel, started_at=now, source_id=source_id)
        logger.info("session %s started for channel %s", session.pk, channel.slug)
        # Only a new session notifies; every resume path returned above.
        transaction.on_commit(lambda: presence.add_live(channel.pk, channel.slug, channel.category))
        transaction.on_commit(lambda: fan_out_live.delay(session.pk))
        return session, True


def stream_not_ready(source_id: str, now: datetime | None = None) -> StreamSession | None:
    """The publisher with this id dropped. Unknown or replaced publishers are ignored."""
    if not source_id:
        return None
    session = StreamSession.objects.filter(
        status=StreamSession.Status.LIVE, source_id=source_id
    ).first()
    if session is None:
        return None
    return mark_disconnected(session.pk, source_id, now)


def mark_disconnected(
    session_id: int, source_id: str, now: datetime | None = None
) -> StreamSession | None:
    from .tasks import end_session_if_gone

    with transaction.atomic():
        session = StreamSession.objects.get(pk=session_id)
        _lock_channel(session.channel_id)
        session.refresh_from_db()
        if session.status != StreamSession.Status.LIVE or session.source_id != source_id:
            return None
        if session.disconnected_at is None:  # Keep the first time on repeated calls.
            session.disconnected_at = now or timezone.now()
            session.save(update_fields=["disconnected_at"])
            countdown = settings.STREAM_RECONNECT_GRACE_SECONDS + 0.5
            transaction.on_commit(
                lambda: end_session_if_gone.apply_async((session_id,), countdown=countdown)
            )
        return session


def end_if_grace_elapsed(session_id: int, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    with transaction.atomic():
        session = StreamSession.objects.filter(pk=session_id).first()
        if session is None:
            return False
        _lock_channel(session.channel_id)
        session.refresh_from_db()
        if (
            session.status != StreamSession.Status.LIVE
            or session.disconnected_at is None
            or now - session.disconnected_at < grace_period()
        ):
            return False
        _end(session)
        return True
