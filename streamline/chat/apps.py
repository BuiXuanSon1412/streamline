from django.apps import AppConfig


class ChatConfig(AppConfig):
    name = "streamline.chat"

    def ready(self) -> None:
        from . import state  # noqa: F401 - connects the cache invalidation signals
