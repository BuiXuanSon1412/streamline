import threading

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from streamline.channels import follows
from streamline.channels.models import Channel, Follow

pytestmark = pytest.mark.django_db


@pytest.fixture
def viewer(django_user_model):
    return django_user_model.objects.create_user(username="viewer", password="pw-for-tests-123")


def test_follow_twice_and_unfollow_twice(client_for, make_channel, viewer):
    channel, _ = make_channel()
    client = client_for(viewer)
    url = "/api/v1/channels/alice/follow"

    assert client.get(url).json() == {"following": False, "follower_count": 0}
    for _ in range(2):
        assert client.post(url).json() == {"following": True, "follower_count": 1}
    assert Follow.objects.count() == 1
    assert client.get("/api/v1/channels/alice").json()["follower_count"] == 1
    for _ in range(2):
        assert client.delete(url).json() == {"following": False, "follower_count": 0}


@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_follow_needs_a_login(api, make_channel, method):
    make_channel()
    assert getattr(api, method)("/api/v1/channels/alice/follow").status_code == 401


def test_no_following_yourself(client_for, make_channel):
    channel, _ = make_channel()
    assert client_for(channel.owner).post("/api/v1/channels/alice/follow").status_code == 400


def test_deleting_a_user_corrects_the_count(make_channel, viewer):
    channel, _ = make_channel()
    follows.follow(viewer, channel)
    viewer.delete()
    channel.refresh_from_db()
    assert channel.follower_count == 0


def _concurrently(count, action):
    """Run `action` in threads, each with its own database connection."""
    barrier = threading.Barrier(count)
    errors = []

    def work(number):
        try:
            barrier.wait(timeout=10)
            action(number)
        except Exception as error:  # noqa: BLE001 - reported by the assertion below
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=work, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []


@pytest.mark.django_db(transaction=True)
def test_concurrent_follow_and_unfollow_keep_the_count_exact(make_channel):
    channel, _ = make_channel()
    users = [
        get_user_model().objects.create_user(username=f"fan{n}", password="pw-for-tests-123")
        for n in range(8)
    ]

    def count():
        return Channel.objects.get(pk=channel.pk).follower_count

    _concurrently(8, lambda n: follows.follow(users[0], channel))  # one user, double clicks
    assert (Follow.objects.count(), count()) == (1, 1)
    _concurrently(8, lambda n: follows.follow(users[n], channel))
    assert (Follow.objects.count(), count()) == (8, 8)
    _concurrently(8, lambda n: follows.unfollow(users[0], channel))
    assert (Follow.objects.count(), count()) == (7, 7)


def test_a_drifted_count_does_not_block_account_deletion(make_channel, viewer):
    channel, _ = make_channel()
    Follow.objects.create(user=viewer, channel=channel)  # bypasses the counter
    viewer.delete()
    channel.refresh_from_db()
    assert (Follow.objects.count(), channel.follower_count) == (0, 0)
