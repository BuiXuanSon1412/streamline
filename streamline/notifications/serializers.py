from rest_framework import serializers

from .models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    channel = serializers.CharField(source="channel.slug")
    channel_title = serializers.CharField(source="channel.title")

    class Meta:
        model = Notification
        fields = ["id", "type", "channel", "channel_title", "created_at", "read_at"]


class NotificationListSerializer(serializers.Serializer):
    unread = serializers.IntegerField()
    results = NotificationSerializer(many=True)


class ListQuerySerializer(serializers.Serializer):
    limit = serializers.IntegerField(required=False, default=30, min_value=1, max_value=100)


class MarkReadSerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        required=False,
        max_length=100,
        help_text="Omit to mark everything read.",
    )


class UnreadSerializer(serializers.Serializer):
    unread = serializers.IntegerField()
