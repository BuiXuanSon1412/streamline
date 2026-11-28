from rest_framework import serializers

from . import store


class HistoryQuerySerializer(serializers.Serializer):
    before_id = serializers.RegexField(store.ID_PATTERN, required=False)
    limit = serializers.IntegerField(required=False, default=50, min_value=1, max_value=100)


class ChatMessageSerializer(serializers.Serializer):
    id = serializers.CharField()
    user = serializers.CharField()
    text = serializers.CharField()
    ts = serializers.DateTimeField()
