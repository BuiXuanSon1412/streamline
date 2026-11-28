from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Notification
from .serializers import (
    ListQuerySerializer,
    MarkReadSerializer,
    NotificationListSerializer,
    NotificationSerializer,
    UnreadSerializer,
)


def _mine(request: Request):
    return Notification.objects.filter(user=request.user)


class NotificationListView(APIView):
    @extend_schema(parameters=[ListQuerySerializer], responses=NotificationListSerializer)
    def get(self, request: Request) -> Response:
        query = ListQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        rows = _mine(request).select_related("channel").order_by("-id")
        return Response(
            {
                "unread": _mine(request).filter(read_at__isnull=True).count(),
                "results": NotificationSerializer(
                    rows[: query.validated_data["limit"]], many=True
                ).data,
            }
        )


class NotificationReadView(APIView):
    @extend_schema(request=MarkReadSerializer, responses=UnreadSerializer)
    def post(self, request: Request) -> Response:
        serializer = MarkReadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        unread = _mine(request).filter(read_at__isnull=True)
        ids = serializer.validated_data.get("ids")
        # Ids that belong to someone else simply match nothing.
        (unread if ids is None else unread.filter(pk__in=ids)).update(read_at=timezone.now())
        return Response({"unread": _mine(request).filter(read_at__isnull=True).count()})
