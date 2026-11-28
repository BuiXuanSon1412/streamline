from celery import shared_task

from . import lifecycle, reconciler


@shared_task
def end_session_if_gone(session_id: int) -> None:
    lifecycle.end_if_grace_elapsed(session_id)


@shared_task
def reconcile_streams() -> None:
    reconciler.reconcile()
