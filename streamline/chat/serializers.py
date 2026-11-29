from rest_framework import serializers

from . import store

MAX_TIMEOUT_SECONDS = 14 * 24 * 3600


class HistoryQuerySerializer(serializers.Serializer):
    before_id = serializers.RegexField(store.ID_PATTERN, required=False)
    limit = serializers.IntegerField(required=False, default=50, min_value=1, max_value=100)


class ChatMessageSerializer(serializers.Serializer):
    id = serializers.CharField()
    user = serializers.CharField()
    text = serializers.CharField()
    ts = serializers.DateTimeField()


class TargetSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)


class BanSerializer(TargetSerializer):
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class TimeoutSerializer(BanSerializer):
    duration_seconds = serializers.IntegerField(min_value=1, max_value=MAX_TIMEOUT_SECONDS)


class TermSerializer(serializers.Serializer):
    term = serializers.CharField(max_length=100)


class TermRowSerializer(TermSerializer):
    id = serializers.IntegerField()


class BanRowSerializer(serializers.Serializer):
    username = serializers.CharField()
    until = serializers.DateTimeField(allow_null=True)
    reason = serializers.CharField()


class ModerationStateSerializer(serializers.Serializer):
    role = serializers.CharField(allow_null=True)
    moderators = serializers.ListField(child=serializers.CharField(), required=False)
    banned_terms = TermRowSerializer(many=True, required=False)
    bans = BanRowSerializer(many=True, required=False)
