from celery import shared_task

from . import writer


@shared_task
def persist_chat() -> None:
    writer.persist_all()
