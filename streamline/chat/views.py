from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from streamline.channels.models import Channel

from . import store
from .serializers import ChatMessageSerializer, HistoryQuerySerializer


class ChatHistoryView(APIView):
    """Recent messages, oldest first. Older than the stream arrives with persistence."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(parameters=[HistoryQuerySerializer], responses=ChatMessageSerializer(many=True))
    def get(self, request: Request, slug: str) -> Response:
        query = HistoryQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        channel = get_object_or_404(Channel.objects.only("pk"), slug=slug)
        messages = store.read_before(
            channel.pk, query.validated_data.get("before_id"), query.validated_data["limit"]
        )
        return Response(
            [{k: v for k, v in message.frame().items() if k != "type"} for message in messages]
        )
