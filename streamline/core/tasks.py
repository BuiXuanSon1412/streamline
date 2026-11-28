from celery import shared_task

from .redis import get_redis

BEAT_KEY = "ops:beat-heartbeat"
BEAT_TTL_SECONDS = 45


@shared_task
def beat_heartbeat() -> None:
    """Scheduled by beat and run by a worker; the key proves both are alive."""
    get_redis().set(BEAT_KEY, "1", ex=BEAT_TTL_SECONDS)
