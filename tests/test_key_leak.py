"""Drive every flow that touches a stream key and look for it in responses and logs.

The only places it may appear are the two responses that hand it to its owner.
`make e2e` repeats the log scan across all containers.
"""

import logging

import pytest

from streamline.core.logging import JsonFormatter
from streamline.media import lifecycle, reconciler

from .conftest import RELAY, SECRET_HEADERS

pytestmark = pytest.mark.django_db


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def logs():
    handler = Capture()
    # These do not propagate to the root logger (see LOGGING in settings).
    names = ("", "django", "uvicorn", "celery", "streamline")
    loggers = [logging.getLogger(name) for name in names]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    # SQL debug logging only happens with DEBUG on, which no deployment uses.
    yield handler.lines
    for logger, level in zip(loggers, levels, strict=True):
        logger.removeHandler(handler)
        logger.setLevel(level)


def test_stream_key_appears_only_where_handed_out(client_for, django_user_model, logs, client):
    user = django_user_model.objects.create_user(username="bob", password="pw-for-tests-123")
    owner = client_for(user)
    responses = []

    def internal(url, **body):
        response = client.post(
            f"/internal/media/{url}", body, content_type="application/json", headers=SECRET_HEADERS
        )
        responses.append(response)

    first = owner.post("/api/v1/channels", {"slug": "bobs-show"}, "json").json()["stream_key"]
    internal("auth", action="publish", path=f"ingest/{first}")
    internal("auth", action="read", path=f"ingest/{first}", **RELAY)
    internal("auth", action="publish", path=f"ingest/{first}x")  # denied
    internal("auth", action="read", path=f"ingest/{first}")  # denied
    internal("ready", path=f"ingest/{first}", source_id="conn-1")
    reconciler.reconcile(
        list_paths=lambda: [
            {"name": f"ingest/{first}", "available": True, "source": {"id": "conn-1"}}
        ],
        kick=lambda _: True,
    )
    for url in ("/api/v1/channels/bobs-show", "/api/v1/streams", "/api/v1/auth/me", "/api/schema/"):
        responses.append(owner.get(url))
    responses.append(owner.patch("/api/v1/channels/bobs-show", {"title": "t"}, "json"))
    responses.append(owner.get(f"/api/v1/channels/{first}"))  # 404
    second = owner.post("/api/v1/channels/bobs-show/stream-key/rotate").json()["stream_key"]
    internal("ready", path=f"ingest/{first}", source_id="conn-1")  # revoked
    reconciler.reconcile(
        list_paths=lambda: [
            {"name": f"ingest/{first}", "available": True, "source": {"id": "conn-1"}}
        ],
        kick=lambda _: True,
    )
    internal("not-ready", path=f"ingest/{first}", source_id="conn-1")
    lifecycle.stream_not_ready("conn-1")

    assert logs, "the capture handler saw nothing, so this test would prove nothing"
    for key in (first, second):
        for response in responses:
            assert key.encode() not in response.content
            assert all(key not in value for value in response.headers.values())
        # The 404 request above put a key in a URL on purpose; that is the caller's
        # doing, so it is the one log line excluded.
        leaked = [line for line in logs if key in line and f"/api/v1/channels/{first}" not in line]
        assert leaked == []
