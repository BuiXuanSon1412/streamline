"""The reconciler against fake Control API responses."""

from datetime import timedelta

import pytest
from django.utils import timezone

from streamline.channels.models import StreamSession
from streamline.media import control, lifecycle, reconciler

pytestmark = pytest.mark.django_db


def path(name, source_id="conn-1", available=True):
    return {"name": name, "available": available, "source": {"type": "rtmpConn", "id": source_id}}


def run(paths, now=None):
    kicked = []
    reconciler.reconcile(list_paths=lambda: paths, kick=kicked.append, now=now)
    return kicked


def test_repairs_a_missed_ready(make_channel):
    channel, key = make_channel()
    run([path(f"ingest/{key}"), path("live/alice")])
    run([path(f"ingest/{key}")])
    session = StreamSession.objects.get()
    assert (session.channel, session.status, session.source_id) == (channel, "LIVE", "conn-1")


def test_repairs_a_missed_not_ready_after_the_grace_period(make_channel):
    channel, _ = make_channel()
    start = timezone.now()
    session, _ = lifecycle.stream_ready(channel, "conn-1", start)

    run([], now=start + timedelta(seconds=15))
    session.refresh_from_db()
    assert session.status == "LIVE" and session.disconnected_at is not None

    run([], now=start + timedelta(seconds=30))
    session.refresh_from_db()
    assert session.status == "LIVE"

    run([], now=start + timedelta(seconds=45))
    session.refresh_from_db()
    assert session.status == "ENDED"


def test_a_missed_reconnect_resumes_the_session(make_channel):
    channel, key = make_channel()
    session, _ = lifecycle.stream_ready(channel, "conn-1")
    lifecycle.stream_not_ready("conn-1")
    run([path(f"ingest/{key}", source_id="conn-2")])
    session.refresh_from_db()
    assert (session.disconnected_at, session.source_id) == (None, "conn-2")


def test_unavailable_paths_do_not_count(make_channel):
    _, key = make_channel()
    run([path(f"ingest/{key}", available=False)])
    assert not StreamSession.objects.exists()


def test_publisher_with_a_revoked_key_is_disconnected(db):
    assert run([path("ingest/sk_revoked", source_id="conn-9")]) == ["conn-9"]


def test_changes_nothing_when_the_media_server_is_unreachable(make_channel):
    channel, _ = make_channel()
    session, _ = lifecycle.stream_ready(channel, "conn-1")

    def unreachable():
        raise ConnectionError("down")

    reconciler.reconcile(list_paths=unreachable)
    session.refresh_from_db()
    assert session.disconnected_at is None


def test_control_client_reads_every_page(monkeypatch):
    pages = {
        0: b'{"pageCount": 2, "items": [{"name": "a"}]}',
        1: b'{"pageCount": 2, "items": [{"name": "b"}]}',
    }
    monkeypatch.setattr(control, "_request", lambda url: pages[int(url.rsplit("=", 1)[1])])
    assert [item["name"] for item in control.list_paths()] == ["a", "b"]
