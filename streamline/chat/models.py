from django.conf import settings
from django.db import models


class ChannelRole(models.Model):
    class Role(models.TextChoices):
        MODERATOR = "moderator"

    channel = models.ForeignKey("channels.Channel", on_delete=models.CASCADE, related_name="roles")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    role = models.CharField(max_length=20, choices=Role.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["channel", "user"], name="one_role_per_channel")
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.role}:{self.channel_id}"


class Ban(models.Model):
    """The current ban or timeout of a user in a channel. `until` null means permanent."""

    channel = models.ForeignKey("channels.Channel", on_delete=models.CASCADE, related_name="bans")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    until = models.DateTimeField(null=True, blank=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    reason = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["channel", "user"], name="one_ban_per_channel")
        ]

    def __str__(self) -> str:
        return f"{self.user_id}@{self.channel_id} until {self.until}"


class BannedTerm(models.Model):
    channel = models.ForeignKey(
        "channels.Channel", on_delete=models.CASCADE, related_name="banned_terms"
    )
    term = models.CharField(max_length=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["channel", "term"], name="unique_banned_term")
        ]

    def __str__(self) -> str:
        return self.term


class ChatMessage(models.Model):
    """The durable copy of a message, written behind the Redis stream.

    `stream_id` is the stream entry id, zero-padded (see store.sortable) so that text
    order is message order.
    """

    pk = models.CompositePrimaryKey("channel_id", "stream_id")
    channel = models.ForeignKey("channels.Channel", on_delete=models.CASCADE, related_name="+")
    stream_id = models.CharField(max_length=26, db_collation="C")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    text = models.TextField()
    created_at = models.DateTimeField()
    deleted = models.BooleanField(default=False)

    def __str__(self) -> str:
        return f"{self.channel_id}/{self.stream_id}"


class ModerationAction(models.Model):
    """Audit record: who did what to whom."""

    class Action(models.TextChoices):
        TIMEOUT = "timeout"
        BAN = "ban"
        UNBAN = "unban"
        DELETE = "delete"
        ADD_MODERATOR = "add_moderator"
        REMOVE_MODERATOR = "remove_moderator"
        ADD_TERM = "add_term"
        REMOVE_TERM = "remove_term"

    channel = models.ForeignKey("channels.Channel", on_delete=models.CASCADE, related_name="+")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    target = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    action = models.CharField(max_length=20, choices=Action.choices)
    detail = models.CharField(max_length=200, blank=True)
    reason = models.CharField(max_length=200, blank=True)
    until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.action}@{self.channel_id}"
