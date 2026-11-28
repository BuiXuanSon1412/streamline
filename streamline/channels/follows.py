"""Following. `Channel.follower_count` changes in the same transaction as the row."""

from django.db import transaction
from django.db.models import F
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Channel, Follow


def follow(user, channel: Channel) -> None:
    with transaction.atomic():
        _, created = Follow.objects.get_or_create(user=user, channel=channel)
        if created:
            Channel.objects.filter(pk=channel.pk).update(follower_count=F("follower_count") + 1)


def unfollow(user, channel: Channel) -> None:
    with transaction.atomic():
        # The lock makes a concurrent unfollow wait and then find nothing to delete.
        row = Follow.objects.select_for_update().filter(user=user, channel=channel).first()
        if row:
            row.delete()


@receiver(post_delete, sender=Follow)
def _decrement_follower_count(sender, instance: Follow, **kwargs) -> None:
    # A signal so that deleting a user (cascade) keeps the count right too.
    # Never below zero: a count that drifted (e.g. rows bulk-loaded without updating it)
    # must not make unfollowing or deleting an account fail on the column's constraint.
    Channel.objects.filter(pk=instance.channel_id, follower_count__gt=0).update(
        follower_count=F("follower_count") - 1
    )
