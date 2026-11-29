from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTStatelessUserAuthentication

from streamline.channels.models import Channel, StreamSession

from . import store
from .serializers import HeartbeatSerializer, ViewerCountSerializer


class _StatelessJWTScheme(SimpleJWTScheme):
    """The same bearer token as everywhere else, under its own name in the schema."""

    target_class = JWTStatelessUserAuthentication
    name = "jwtAuthNoUserLookup"
    priority = 1


class HeartbeatView(APIView):
    """Signed-in viewers are counted by user, anonymous ones by their session id.

    The most frequent request of all, so it normally stays out of the database: the
    token is checked by its signature alone, and Redis knows which channels are live.
    A deactivated account therefore still counts as a viewer until its token expires.
    """

    authentication_classes = [JWTStatelessUserAuthentication]
    permission_classes = [AllowAny]

    @extend_schema(request=HeartbeatSerializer, responses=ViewerCountSerializer)
    def post(self, request: Request, slug: str) -> Response:
        serializer = HeartbeatSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        address = None
        if request.user.is_authenticated:
            viewer = f"u:{request.user.pk}"
        elif session_id := serializer.validated_data.get("session_id"):
            viewer = f"a:{session_id}"
            # The same notion of client address as the throttles use.
            address = AnonRateThrottle().get_ident(request)
        else:
            raise exceptions.ValidationError({"session_id": ["This field is required."]})

        channel_id = store.live_channel(slug)
        if channel_id is None:
            # Offline, unknown, or Redis has lost the list: ask the database.
            channel = get_object_or_404(Channel, slug=slug)
            if not channel.sessions.filter(status=StreamSession.Status.LIVE).exists():
                return Response({"viewers": 0})
            channel_id = channel.pk
        limit = settings.ANON_VIEWERS_PER_IP
        return Response({"viewers": store.heartbeat(channel_id, viewer, address, limit)})
