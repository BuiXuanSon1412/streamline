import logging

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions, status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from streamline.chat import moderation
from streamline.media.control import kick_publisher
from streamline.presence import store as presence

from . import follows
from .models import Channel, Follow, StreamSession
from .serializers import (
    ChannelCreatedSerializer,
    ChannelCreateSerializer,
    ChannelSerializer,
    FollowStateSerializer,
    StreamKeySerializer,
    StreamsQuerySerializer,
)

logger = logging.getLogger(__name__)


class Conflict(exceptions.APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "The request conflicts with existing data."
    default_code = "conflict"


def _with_live_session(channel: Channel) -> Channel:
    channel.live_session = channel.sessions.filter(status=StreamSession.Status.LIVE).first()
    channel.viewers = presence.count(channel.pk) if channel.live_session else 0
    return channel


def _owned_channel(request: Request, slug: str) -> Channel:
    channel = get_object_or_404(Channel.objects.select_related("owner"), slug=slug)
    if channel.owner_id != request.user.id:
        raise exceptions.PermissionDenied("Only the channel owner can do this.")
    return channel


class ChannelCreateView(APIView):
    @extend_schema(request=ChannelCreateSerializer, responses={201: ChannelCreatedSerializer})
    def post(self, request: Request) -> Response:
        serializer = ChannelCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        channel = Channel(owner=request.user, **serializer.validated_data)
        stream_key = channel.set_new_stream_key()
        try:
            with transaction.atomic():
                channel.save()
        except IntegrityError as error:
            raise Conflict("You already have a channel, or the slug is taken.") from error
        data = {**ChannelCreateSerializer(channel).data, "stream_key": stream_key}
        return Response(data, status=status.HTTP_201_CREATED, headers={"Cache-Control": "no-store"})


class ChannelDetailView(APIView):
    def _is_public(self) -> bool:
        # There is no request while the OpenAPI schema is being generated.
        return getattr(self.request, "method", None) == "GET"

    def get_permissions(self):
        return [AllowAny()] if self._is_public() else super().get_permissions()

    def get_authenticators(self):
        # Reading is public: a stale token must not turn it into a 401.
        return [] if self._is_public() else super().get_authenticators()

    @extend_schema(responses=ChannelSerializer)
    def get(self, request: Request, slug: str) -> Response:
        channel = get_object_or_404(Channel.objects.select_related("owner"), slug=slug)
        return Response(ChannelSerializer(_with_live_session(channel)).data)

    @extend_schema(request=ChannelSerializer, responses=ChannelSerializer)
    def patch(self, request: Request, slug: str) -> Response:
        channel = get_object_or_404(Channel.objects.select_related("owner"), slug=slug)
        role = moderation.role_of(request.user, channel)
        if role is None:
            raise exceptions.PermissionDenied("Only the owner or a moderator can do this.")
        serializer = ChannelSerializer(channel, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        # Moderators and admins manage the chat modes; the rest is the owner's.
        owner_only = set(serializer.validated_data) - {"slow_mode_seconds", "followers_only"}
        if owner_only and role != moderation.OWNER:
            raise exceptions.PermissionDenied("Only the channel owner can change that.")
        for field, value in serializer.validated_data.items():
            setattr(channel, field, value)
        channel.save(update_fields=list(serializer.validated_data))
        return Response(ChannelSerializer(_with_live_session(channel)).data)


class StreamKeyRotateView(APIView):
    @extend_schema(request=None, responses=StreamKeySerializer)
    def post(self, request: Request, slug: str) -> Response:
        channel = _owned_channel(request, slug)
        stream_key = channel.set_new_stream_key()
        channel.save(update_fields=["stream_key_hash"])
        # Whoever is publishing with the old key is disconnected. If this fails, the
        # reconciler does it, because the old ingest path no longer matches a channel.
        if session := _with_live_session(channel).live_session:
            kick_publisher(session.source_id)
        logger.info("stream key rotated for channel %s", channel.slug)
        return Response({"stream_key": stream_key}, headers={"Cache-Control": "no-store"})


class LiveStreamsView(APIView):
    """Top live channels by viewers. No pagination: the ranking changes constantly."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(parameters=[StreamsQuerySerializer], responses=ChannelSerializer(many=True))
    def get(self, request: Request) -> Response:
        query = StreamsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        ranking = presence.top(
            query.validated_data["limit"], query.validated_data.get("category", "")
        )
        # The database decides what is live; the ranking may be a few seconds old.
        sessions = {
            session.channel_id: session
            for session in StreamSession.objects.filter(
                status=StreamSession.Status.LIVE, channel_id__in=[pk for pk, _ in ranking]
            ).select_related("channel__owner")
        }
        channels = []
        for channel_id, viewers in ranking:
            if session := sessions.get(channel_id):
                channel = session.channel
                channel.live_session, channel.viewers = session, viewers
                channels.append(channel)
        return Response(ChannelSerializer(channels, many=True).data)


class FollowView(APIView):
    def _state(self, request: Request, slug: str, change=None) -> Response:
        channel = get_object_or_404(Channel, slug=slug)
        if change:
            if channel.owner_id == request.user.id:
                raise exceptions.ValidationError({"channel": ["You cannot follow yourself."]})
            change(request.user, channel)
            channel.refresh_from_db(fields=["follower_count"])
        following = Follow.objects.filter(user=request.user, channel=channel).exists()
        return Response({"following": following, "follower_count": channel.follower_count})

    @extend_schema(responses=FollowStateSerializer)
    def get(self, request: Request, slug: str) -> Response:
        return self._state(request, slug)

    @extend_schema(request=None, responses=FollowStateSerializer)
    def post(self, request: Request, slug: str) -> Response:
        return self._state(request, slug, follows.follow)

    @extend_schema(responses=FollowStateSerializer)
    def delete(self, request: Request, slug: str) -> Response:
        return self._state(request, slug, follows.unfollow)
