from datetime import timedelta

import pytest
from django.db import DatabaseError
from django.utils import timezone

from streamline.channels import follows
from streamline.media import lifecycle
from streamline.notifications import tasks
from streamline.notifications.models import Notification

pytestmark = pytest.mark.django_db


@pytest.fixture
def followed(make_channel, django_user_model):
    """A channel with five followers."""
    channel, _ = make_channel(title="Alice live")
    users = []
    for number in range(5):
        user = django_user_model.objects.create_user(username=f"fan{number}", password="x" * 12)
        follows.follow(user, channel)
        users.append(user)
    return channel, users


def rows():
    return sorted(Notification.objects.values_list("user_id", "session_id", "type"))


def start(channel, **kwargs):
    session, _ = lifecycle.stream_ready(channel, "conn-1", **kwargs)
    return session


def test_going_live_notifies_each_follower_once(
    followed, monkeypatch, django_capture_on_commit_callbacks
):
    channel, users = followed
    monkeypatch.setattr(tasks, "CHUNK_SIZE", 2)  # five followers: three chunks
    with django_capture_on_commit_callbacks(execute=True):
        session = start(channel)
    assert rows() == [(user.pk, session.pk, "live") for user in users]


def test_running_the_fan_out_twice_changes_nothing(followed, monkeypatch):
    channel, _ = followed
    monkeypatch.setattr(tasks, "CHUNK_SIZE", 2)
    session = start(channel)
    tasks.fan_out_live(session.pk)
    first = list(Notification.objects.order_by("pk").values())
    tasks.fan_out_live(session.pk)
    assert list(Notification.objects.order_by("pk").values()) == first
    assert len(first) == 5


def test_fan_out_completes_after_a_crash_in_the_middle(followed, monkeypatch):
    channel, users = followed
    monkeypatch.setattr(tasks, "CHUNK_SIZE", 2)
    session = start(channel)
    real_delay = tasks.notify_chunk.delay
    delivered = []

    def crash_on_second_chunk(*args):
        if delivered:
            raise DatabaseError("worker died")
        delivered.append(args)
        real_delay(*args)

    monkeypatch.setattr(tasks.notify_chunk, "delay", crash_on_second_chunk)
    with pytest.raises(Exception, match="worker died"):
        tasks.fan_out_live(session.pk)
    assert Notification.objects.count() == 2

    monkeypatch.setattr(tasks.notify_chunk, "delay", real_delay)
    tasks.fan_out_live(session.pk)  # redelivery
    assert rows() == [(user.pk, session.pk, "live") for user in users]


def test_a_resumed_session_sends_nothing(followed, monkeypatch, django_capture_on_commit_callbacks):
    channel, _ = followed
    sent = []
    monkeypatch.setattr(tasks.fan_out_live, "delay", sent.append)
    begin = timezone.now()
    with django_capture_on_commit_callbacks(execute=True):
        session = start(channel, now=begin)
        lifecycle.stream_ready(channel, "conn-1", begin)  # repeated hook
        lifecycle.stream_not_ready("conn-1", begin + timedelta(seconds=5))
        lifecycle.stream_ready(channel, "conn-2", begin + timedelta(seconds=10))  # resumed
    assert sent == [session.pk]


def test_people_who_follow_after_the_start_are_not_notified(followed, django_user_model):
    channel, users = followed
    session = start(channel)
    late = django_user_model.objects.create_user(username="late", password="x" * 12)
    follows.follow(late, channel)
    tasks.fan_out_live(session.pk)
    assert Notification.objects.count() == len(users)


def test_list_and_mark_read(client_for, followed, django_assert_max_num_queries):
    channel, users = followed
    for _ in range(2):
        session = start(channel)
        tasks.fan_out_live(session.pk)
        session.status, session.ended_at = "ENDED", timezone.now() - timedelta(minutes=5)
        session.save()
    client = client_for(users[0])

    with django_assert_max_num_queries(2):
        data = client.get("/api/v1/notifications").json()
    assert data["unread"] == 2
    newest, oldest = data["results"]
    assert newest["id"] > oldest["id"]
    assert (newest["channel"], newest["channel_title"]) == ("alice", "Alice live")

    other = Notification.objects.filter(user=users[1]).first()
    response = client.post("/api/v1/notifications/read", {"ids": [oldest["id"], other.pk]}, "json")
    assert response.json() == {"unread": 1}
    other.refresh_from_db()
    assert other.read_at is None
    assert client.post("/api/v1/notifications/read", {}, "json").json() == {"unread": 0}


@pytest.mark.parametrize(
    ("method", "url"),
    [("get", "/api/v1/notifications"), ("post", "/api/v1/notifications/read")],
)
def test_notifications_need_a_login(api, db, method, url):
    assert getattr(api, method)(url).status_code == 401
