from datetime import timedelta

import pytest
from django.utils import timezone

from streamline.channels.models import StreamSession
from streamline.media import lifecycle, tasks

from .conftest import SECRET_HEADERS

pytestmark = pytest.mark.django_db


def seconds(n):
    return timedelta(seconds=n)


@pytest.fixture
def scheduled(monkeypatch):
    """Record delayed end tasks instead of running them."""
    calls = []
    monkeypatch.setattr(
        tasks.end_session_if_gone, "apply_async", lambda args, countdown: calls.append(args[0])
    )
    return calls


def test_ready_twice_makes_one_session(make_channel):
    channel, _ = make_channel()
    first, first_is_new = lifecycle.stream_ready(channel, "conn-1")
    again, again_is_new = lifecycle.stream_ready(channel, "conn-1")
    assert (first_is_new, again_is_new) == (True, False)
    assert first.pk == again.pk
    assert StreamSession.objects.count() == 1


def test_not_ready_twice_keeps_the_first_time_and_schedules_once(
    make_channel, scheduled, django_capture_on_commit_callbacks
):
    channel, _ = make_channel()
    session, _ = lifecycle.stream_ready(channel, "conn-1")
    start = timezone.now()
    with django_capture_on_commit_callbacks(execute=True):
        lifecycle.stream_not_ready("conn-1", start)
        lifecycle.stream_not_ready("conn-1", start + seconds(5))
    session.refresh_from_db()
    assert session.status == "LIVE"
    assert session.disconnected_at == start
    assert scheduled == [session.pk]


def test_reconnect_within_grace_resumes_the_same_session(make_channel):
    channel, _ = make_channel()
    start = timezone.now()
    session, _ = lifecycle.stream_ready(channel, "conn-1", start)
    lifecycle.stream_not_ready("conn-1", start + seconds(10))
    resumed, is_new = lifecycle.stream_ready(channel, "conn-2", start + seconds(39))
    assert (resumed.pk, is_new) == (session.pk, False)
    assert resumed.disconnected_at is None
    assert resumed.started_at == start
    # The end task scheduled by the drop must now do nothing.
    assert not lifecycle.end_if_grace_elapsed(session.pk, start + seconds(100))


def test_session_ends_only_after_the_grace_period(make_channel):
    channel, _ = make_channel()
    start = timezone.now()
    session, _ = lifecycle.stream_ready(channel, "conn-1", start)
    lifecycle.stream_not_ready("conn-1", start + seconds(10))

    assert not lifecycle.end_if_grace_elapsed(session.pk, start + seconds(39))
    assert lifecycle.end_if_grace_elapsed(session.pk, start + seconds(40))
    assert not lifecycle.end_if_grace_elapsed(session.pk, start + seconds(41))
    session.refresh_from_db()
    assert session.status == "ENDED"
    assert session.ended_at == start + seconds(10)


@pytest.mark.parametrize("end_task_ran", [True, False])
def test_reconnect_after_grace_starts_a_new_session(make_channel, end_task_ran):
    channel, _ = make_channel()
    start = timezone.now()
    old, _ = lifecycle.stream_ready(channel, "conn-1", start)
    lifecycle.stream_not_ready("conn-1", start)
    if end_task_ran:
        lifecycle.end_if_grace_elapsed(old.pk, start + seconds(30))
    new, is_new = lifecycle.stream_ready(channel, "conn-2", start + seconds(31))
    assert is_new and new.pk != old.pk
    old.refresh_from_db()
    assert old.status == "ENDED"


def test_not_ready_from_a_replaced_publisher_is_ignored(make_channel):
    channel, _ = make_channel()
    lifecycle.stream_ready(channel, "conn-1")
    session, _ = lifecycle.stream_ready(channel, "conn-2")
    assert lifecycle.stream_not_ready("conn-1") is None
    assert lifecycle.stream_not_ready("") is None
    session.refresh_from_db()
    assert session.disconnected_at is None


def test_hook_endpoints(client, make_channel):
    channel, key = make_channel()

    def hook(name, body):
        return client.post(
            f"/internal/media/{name}", body, content_type="application/json", headers=SECRET_HEADERS
        )

    body = {"path": f"ingest/{key}", "source_id": "conn-1"}
    for _ in range(2):
        response = hook("ready", body)
        assert response.status_code == 200
        assert response.json() == {"relay_path": "live/alice"}
    for _ in range(2):
        assert hook("not-ready", body).status_code == 200
    assert StreamSession.objects.get().disconnected_at is not None
    assert hook("ready", {"path": "ingest/sk_unknown", "source_id": "x"}).status_code == 404
