from django.conf import settings
from django.core.validators import MaxValueValidator, RegexValidator
from django.db import models

from .keys import generate_stream_key, hash_stream_key

# The slug becomes a media path (live/<slug>), so keep it strict.
SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{2,29}$"
slug_validator = RegexValidator(
    SLUG_PATTERN, "Use 3-30 lowercase letters, digits or hyphens, not starting with a hyphen."
)


class Channel(models.Model):
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="channel"
    )
    slug = models.CharField(max_length=30, unique=True, validators=[slug_validator])
    title = models.CharField(max_length=140, blank=True)
    category = models.CharField(max_length=50, blank=True)
    stream_key_hash = models.CharField(max_length=64, unique=True)
    follower_count = models.PositiveIntegerField(default=0)
    slow_mode_seconds = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(600)]
    )
    followers_only = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.slug

    def set_new_stream_key(self) -> str:
        """Replace the key and return the plain value, which is never stored."""
        key = generate_stream_key()
        self.stream_key_hash = hash_stream_key(key)
        return key

    @classmethod
    def find_by_stream_key(cls, key: str) -> Channel | None:
        return cls.objects.filter(stream_key_hash=hash_stream_key(key)).first()


class StreamSession(models.Model):
    class Status(models.TextChoices):
        LIVE = "LIVE"
        ENDED = "ENDED"

    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="sessions")
    status = models.CharField(max_length=5, choices=Status.choices, default=Status.LIVE)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    peak_viewers = models.PositiveIntegerField(default=0)
    # Media server's id of the publisher connection, and when it was last seen to drop.
    source_id = models.CharField(max_length=64, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["channel"],
                condition=models.Q(status="LIVE"),
                name="one_live_session_per_channel",
            )
        ]

    def __str__(self) -> str:
        return f"{self.channel_id}:{self.status}:{self.pk}"


class Follow(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="follows"
    )
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="follows")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "channel"], name="one_follow_per_channel")
        ]

    def __str__(self) -> str:
        return f"{self.user_id}->{self.channel_id}"
