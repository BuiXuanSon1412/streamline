from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import exceptions
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from streamline.accounts.models import User
from streamline.channels.models import Channel

from . import history, moderation, store
from .models import Ban, ChannelRole
from .serializers import (
    BanSerializer,
    ChatMessageSerializer,
    HistoryQuerySerializer,
    ModerationStateSerializer,
    TargetSerializer,
    TermRowSerializer,
    TermSerializer,
    TimeoutSerializer,
)


class ChatHistoryView(APIView):
    """Recent messages, oldest first."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(parameters=[HistoryQuerySerializer], responses=ChatMessageSerializer(many=True))
    def get(self, request: Request, slug: str) -> Response:
        query = HistoryQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        channel = get_object_or_404(Channel.objects.only("pk"), slug=slug)
        messages = history.recent(
            channel.pk, query.validated_data["limit"], before=query.validated_data.get("before_id")
        )
        return Response(
            [{k: v for k, v in message.frame().items() if k != "type"} for message in messages]
        )


class ModerationBase(APIView):
    def handle_exception(self, exc: Exception) -> Response:
        if isinstance(exc, moderation.NotAllowed):
            exc = exceptions.PermissionDenied(str(exc))
        return super().handle_exception(exc)

    def channel(self, slug: str) -> Channel:
        return get_object_or_404(Channel, slug=slug)

    def body(self, request: Request, serializer_class) -> dict:
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    def staff_only(self, request: Request, slug: str) -> Channel:
        """Check the role before looking at the body, so outsiders learn nothing."""
        channel = self.channel(slug)
        moderation.require_role(request.user, channel)
        return channel


class ChatMessageDeleteView(ModerationBase):
    @extend_schema(request=None, responses={204: None})
    def delete(self, request: Request, slug: str, stream_id: str) -> Response:
        channel = self.staff_only(request, slug)
        if not store.ID_PATTERN.match(stream_id) or not moderation.delete_message(
            request.user, channel, stream_id
        ):
            raise exceptions.NotFound("No such message.")
        return Response(status=204)


class TimeoutView(ModerationBase):
    @extend_schema(request=TimeoutSerializer, responses={204: None})
    def post(self, request: Request, slug: str) -> Response:
        channel = self.staff_only(request, slug)
        data = self.body(request, TimeoutSerializer)
        target = get_object_or_404(User, username=data["username"])
        moderation.timeout(request.user, channel, target, data["duration_seconds"], data["reason"])
        return Response(status=204)


class BanView(ModerationBase):
    @extend_schema(request=BanSerializer, responses={204: None})
    def post(self, request: Request, slug: str) -> Response:
        channel = self.staff_only(request, slug)
        data = self.body(request, BanSerializer)
        target = get_object_or_404(User, username=data["username"])
        moderation.ban(request.user, channel, target, data["reason"])
        return Response(status=204)


class UnbanView(ModerationBase):
    @extend_schema(request=TargetSerializer, responses={204: None})
    def post(self, request: Request, slug: str) -> Response:
        channel = self.staff_only(request, slug)
        data = self.body(request, TargetSerializer)
        target = get_object_or_404(User, username=data["username"])
        moderation.unban(request.user, channel, target)
        return Response(status=204)


class ModerationStateView(ModerationBase):
    """The caller's role; for moderators also the lists they manage."""

    @extend_schema(responses=ModerationStateSerializer)
    def get(self, request: Request, slug: str) -> Response:
        channel = self.channel(slug)
        role = moderation.role_of(request.user, channel)
        if role is None:
            return Response({"role": None})
        active = Ban.objects.filter(
            Q(until__isnull=True) | Q(until__gt=timezone.now()), channel=channel
        ).select_related("user")
        return Response(
            {
                "role": role,
                "moderators": list(
                    ChannelRole.objects.filter(channel=channel)
                    .order_by("user__username")
                    .values_list("user__username", flat=True)
                ),
                "banned_terms": TermRowSerializer(
                    channel.banned_terms.order_by("term"), many=True
                ).data,
                "bans": [
                    {"username": b.user.username, "until": b.until, "reason": b.reason}
                    for b in active.order_by("-created_at")[:100]
                ],
            }
        )


class ModeratorsView(ModerationBase):
    @extend_schema(request=TargetSerializer, responses={204: None})
    def post(self, request: Request, slug: str) -> Response:
        channel = self.channel(slug)
        moderation.require_role(request.user, channel, moderation.OWNER, moderation.ADMIN)
        target = get_object_or_404(User, username=self.body(request, TargetSerializer)["username"])
        moderation.add_moderator(request.user, channel, target)
        return Response(status=204)


class ModeratorView(ModerationBase):
    @extend_schema(responses={204: None})
    def delete(self, request: Request, slug: str, username: str) -> Response:
        channel = self.channel(slug)
        moderation.require_role(request.user, channel, moderation.OWNER, moderation.ADMIN)
        if "\x00" in username:  # Postgres cannot even compare against it.
            raise exceptions.NotFound()
        moderation.remove_moderator(
            request.user, channel, get_object_or_404(User, username=username)
        )
        return Response(status=204)


class TermsView(ModerationBase):
    @extend_schema(request=TermSerializer, responses={201: TermRowSerializer})
    def post(self, request: Request, slug: str) -> Response:
        channel = self.staff_only(request, slug)
        row = moderation.add_term(request.user, channel, self.body(request, TermSerializer)["term"])
        return Response(TermRowSerializer(row).data, status=201)


class TermView(ModerationBase):
    @extend_schema(responses={204: None})
    def delete(self, request: Request, slug: str, term_id: int) -> Response:
        channel = self.staff_only(request, slug)
        if not moderation.remove_term(request.user, channel, term_id):
            raise exceptions.NotFound("No such term.")
        return Response(status=204)
