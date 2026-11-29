from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from streamline.channels.models import Channel, StreamSession

from . import store
from .serializers import HeartbeatSerializer, ViewerCountSerializer


class HeartbeatView(APIView):
    """Signed-in viewers are counted by user, anonymous ones by their session id."""

    permission_classes = [AllowAny]

    @extend_schema(request=HeartbeatSerializer, responses=ViewerCountSerializer)
    def post(self, request: Request, slug: str) -> Response:
        serializer = HeartbeatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if request.user.is_authenticated:
            viewer = f"u:{request.user.pk}"
        elif session_id := serializer.validated_data.get("session_id"):
            viewer = f"a:{session_id}"
        else:
            raise exceptions.ValidationError({"session_id": ["This field is required."]})

        # Deliberately straightforward: M6 measures this before optimizing it.
        channel = get_object_or_404(Channel, slug=slug)
        if not channel.sessions.filter(status=StreamSession.Status.LIVE).exists():
            return Response({"viewers": 0})
        # The same notion of client address as the throttles use.
        if request.user.is_authenticated or store.admit_anonymous(
            channel.pk,
            AnonRateThrottle().get_ident(request),
            viewer,
            settings.ANON_VIEWERS_PER_IP,
        ):
            store.touch(channel.pk, viewer)
        return Response({"viewers": store.count(channel.pk)})
