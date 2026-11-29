from celery import shared_task
from django.db.models.functions import Greatest

from streamline.channels.models import StreamSession

from . import store


@shared_task
def recompute_presence(now: float | None = None) -> None:
    """Count viewers of live channels, rebuild the ranking and record peaks."""
    sessions = list(
        StreamSession.objects.filter(status=StreamSession.Status.LIVE).select_related("channel")
    )
    counts = store.prune_and_count([session.channel_id for session in sessions], now)
    store.replace_ranking(
        [(s.channel_id, s.channel.category, counts[s.channel_id]) for s in sessions]
    )
    store.replace_live({s.channel.slug: s.channel_id for s in sessions})
    for session in sessions:
        viewers = counts[session.channel_id]
        if viewers > session.peak_viewers:
            StreamSession.objects.filter(pk=session.pk).update(
                peak_viewers=Greatest("peak_viewers", viewers)
            )
