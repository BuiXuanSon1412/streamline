"""Repair differences between the media server and the database.

Hooks can be lost (API restarting, media server killed), so the media server's list
of active ingest paths is compared with the sessions in Postgres.
"""

import logging
from collections.abc import Callable
from datetime import datetime

from streamline.channels.models import Channel, StreamSession

from . import control, lifecycle
from .auth import ingest_key

logger = logging.getLogger(__name__)


def reconcile(
    list_paths: Callable[[], list[dict]] | None = None,
    kick: Callable[[str], bool] | None = None,
    now: datetime | None = None,
) -> None:
    list_paths = list_paths or control.list_paths
    kick = kick or control.kick_publisher

    # Read the database first: a session created while we ask the media server must
    # not be mistaken for a stale one.
    live_before = list(StreamSession.objects.filter(status=StreamSession.Status.LIVE))
    try:
        paths = list_paths()
    except OSError, ValueError, KeyError:
        # Unknown is not the same as offline: change nothing.
        logger.warning("reconciler: media server did not answer")
        return

    publishing: dict[int, tuple[Channel, str]] = {}
    for path in paths:
        key = ingest_key(path.get("name", ""))
        if not key or not path.get("available"):
            continue
        source_id = (path.get("source") or {}).get("id", "")
        channel = Channel.find_by_stream_key(key)
        if channel is None:
            logger.warning("reconciler: disconnecting a publisher with a revoked key")
            kick(source_id)
            continue
        publishing[channel.pk] = (channel, source_id)

    current = {
        session.channel_id: session
        for session in StreamSession.objects.filter(
            status=StreamSession.Status.LIVE, channel_id__in=publishing
        )
    }
    for channel_id, (channel, source_id) in publishing.items():
        session = current.get(channel_id)
        if session is None or session.disconnected_at or session.source_id != source_id:
            logger.info("reconciler: channel %s is publishing; repairing", channel.slug)
            lifecycle.stream_ready(channel, source_id, now)

    for session in live_before:
        if session.channel_id in publishing:
            continue
        if session.disconnected_at is None:
            logger.info("reconciler: session %s has no publisher", session.pk)
            lifecycle.mark_disconnected(session.pk, session.source_id, now)
        else:
            lifecycle.end_if_grace_elapsed(session.pk, now)
