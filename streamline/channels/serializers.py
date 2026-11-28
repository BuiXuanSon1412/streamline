from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from .models import Channel, StreamSession, slug_validator


def playback_url(slug: str) -> str:
    """Public HLS path. Derived from the slug only, never from the stream key."""
    return f"/hls/live/{slug}/index.m3u8"


class ChannelSerializer(serializers.ModelSerializer):
    """Public view of a channel. Expects `live_session` and `viewers` set on the instance."""

    owner = serializers.CharField(source="owner.username", read_only=True)
    is_live = serializers.SerializerMethodField()
    started_at = serializers.SerializerMethodField()
    playback_url = serializers.SerializerMethodField()
    viewers = serializers.IntegerField(read_only=True)

    class Meta:
        model = Channel
        fields = [
            "slug",
            "title",
            "category",
            "owner",
            "is_live",
            "started_at",
            "playback_url",
            "viewers",
            "follower_count",
            "slow_mode_seconds",
            "followers_only",
        ]
        read_only_fields = ["slug", "follower_count"]

    def get_is_live(self, channel: Channel) -> bool:
        return channel.live_session is not None

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_started_at(self, channel: Channel):
        session: StreamSession | None = channel.live_session
        if session is None:
            return None
        return serializers.DateTimeField().to_representation(session.started_at)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_playback_url(self, channel: Channel) -> str | None:
        return playback_url(channel.slug) if channel.live_session else None


class ChannelCreateSerializer(serializers.ModelSerializer):
    slug = serializers.CharField(
        validators=[slug_validator, UniqueValidator(queryset=Channel.objects.all())]
    )

    class Meta:
        model = Channel
        fields = ["slug", "title", "category"]


class StreamKeySerializer(serializers.Serializer):
    stream_key = serializers.CharField(help_text="Shown once. Only a hash is stored.")


class ChannelCreatedSerializer(ChannelCreateSerializer, StreamKeySerializer):
    class Meta(ChannelCreateSerializer.Meta):
        fields = ["slug", "title", "category", "stream_key"]


class StreamsQuerySerializer(serializers.Serializer):
    category = serializers.CharField(required=False, max_length=50)
    limit = serializers.IntegerField(required=False, default=24, min_value=1, max_value=100)


class FollowStateSerializer(serializers.Serializer):
    following = serializers.BooleanField()
    follower_count = serializers.IntegerField()
