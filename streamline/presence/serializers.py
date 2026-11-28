from rest_framework import serializers


class HeartbeatSerializer(serializers.Serializer):
    # Chosen by the browser and kept there, so several tabs count once.
    session_id = serializers.RegexField(r"^[A-Za-z0-9-]{16,64}$", required=False)


class ViewerCountSerializer(serializers.Serializer):
    viewers = serializers.IntegerField()
