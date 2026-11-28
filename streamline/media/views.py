"""Internal endpoints called by the media server. Blocked at the reverse proxy."""

import base64
import binascii
import hmac
import json
from collections.abc import Callable
from functools import wraps

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_POST

from streamline.channels.models import Channel
from streamline.core.errors import error_body

from . import lifecycle
from .auth import ingest_key, is_allowed


def _presented_secret(request: HttpRequest) -> str:
    """The hook scripts send X-Internal-Secret. MediaMTX's auth callback cannot add
    headers, so it carries the secret as the password of its URL (HTTP Basic)."""
    if secret := request.headers.get("X-Internal-Secret"):
        return secret
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return ""
    try:
        return base64.b64decode(value, validate=True).decode().partition(":")[2]
    except binascii.Error, UnicodeDecodeError:
        return ""


def internal_endpoint(view: Callable[[HttpRequest, dict], HttpResponse]):
    """POST with a JSON object body and the shared secret."""

    @require_POST
    @wraps(view)
    def wrapper(request: HttpRequest) -> HttpResponse:
        presented = _presented_secret(request).encode()
        if not hmac.compare_digest(presented, settings.INTERNAL_SECRET.encode()):
            return JsonResponse(error_body("forbidden", "Forbidden."), status=403)
        try:
            body = json.loads(request.body)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return JsonResponse(error_body("bad_request", "Bad request."), status=400)
        return view(request, body)

    return wrapper


def _text(body: dict, name: str) -> str:
    value = body.get(name)
    return value if isinstance(value, str) else ""


@internal_endpoint
def auth(request: HttpRequest, body: dict) -> HttpResponse:
    allowed = is_allowed(
        action=_text(body, "action"),
        path=_text(body, "path"),
        user=_text(body, "user"),
        password=_text(body, "password"),
    )
    if allowed:
        return HttpResponse(status=200)
    return JsonResponse(error_body("unauthorized", "Not allowed."), status=401)


@internal_endpoint
def ready(request: HttpRequest, body: dict) -> HttpResponse:
    key = ingest_key(_text(body, "path"))
    channel = Channel.find_by_stream_key(key) if key else None
    if channel is None:
        return JsonResponse(error_body("unknown_stream", "Unknown stream."), status=404)
    lifecycle.stream_ready(channel, _text(body, "source_id"))
    return JsonResponse({"relay_path": f"live/{channel.slug}"})


@internal_endpoint
def not_ready(request: HttpRequest, body: dict) -> HttpResponse:
    # Matched by publisher id, so it works even if the key was rotated meanwhile.
    lifecycle.stream_not_ready(_text(body, "source_id"))
    return JsonResponse({"status": "ok"})
