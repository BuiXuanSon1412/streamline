from django.conf import settings
from django.db import models


class Notification(models.Model):
    class Type(models.TextChoices):
        LIVE = "live"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    type = models.CharField(max_length=20, choices=Type.choices)
    channel = models.ForeignKey("channels.Channel", on_delete=models.CASCADE)
    session = models.ForeignKey("channels.StreamSession", on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "session", "type"], name="one_notification_per_session"
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.type}:{self.session_id}"
