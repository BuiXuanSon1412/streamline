from django.apps import AppConfig


class ChannelsConfig(AppConfig):
    name = "streamline.channels"

    def ready(self) -> None:
        from . import follows  # noqa: F401 - connects the signal handler
