"""Create the demo accounts and give the demo channel a fresh stream key.

Prints only the key, so that `make demo` can hand it to the broadcaster without it
being shown. Safe to run again.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from streamline.accounts.models import User
from streamline.channels import follows
from streamline.channels.models import Channel

STREAMER, VIEWER, SLUG = "demo", "demo-viewer", "demo"


def _demo_user(username: str) -> User:
    user = User.objects.filter(username=username).first()
    if user is None:
        return User.objects.create_user(username=username, password=settings.DEMO_PASSWORD)
    if not user.check_password(settings.DEMO_PASSWORD):
        # Someone registered this name themselves: leave their account alone.
        raise CommandError(f"The account '{username}' exists with another password.")
    return user


class Command(BaseCommand):
    help = "Create the demo users and channel; print a new stream key."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        if not settings.DEMO_PASSWORD:
            raise CommandError("Demo accounts are disabled (DEMO_PASSWORD is not set).")
        streamer, viewer = _demo_user(STREAMER), _demo_user(VIEWER)
        channel = Channel.objects.filter(owner=streamer).first()
        if channel is None:
            if Channel.objects.filter(slug=SLUG).exists():
                raise CommandError(f"The channel '{SLUG}' belongs to someone else.")
            channel = Channel(owner=streamer, slug=SLUG, title="Demo stream", category="demo")
        key = channel.set_new_stream_key()
        channel.save()
        follows.follow(viewer, channel)
        self.stdout.write(key)
