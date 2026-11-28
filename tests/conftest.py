import base64

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APIClient

from streamline.channels.models import Channel

RELAY = {"user": "relay", "password": "test-relay-password"}
SECRET_HEADERS = {"X-Internal-Secret": "test-internal-secret"}


def basic_auth(user: str, password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


@pytest.fixture(autouse=True)
def _clear_throttle_counters():
    cache.clear()


@pytest.fixture
def api():
    return APIClient()


@pytest.fixture
def make_channel(db):
    def make(slug: str = "alice", **fields) -> tuple[Channel, str]:
        owner = get_user_model().objects.create_user(username=slug, password="pw-for-tests-123")
        channel = Channel(owner=owner, slug=slug, **fields)
        key = channel.set_new_stream_key()
        channel.save()
        return channel, key

    return make


@pytest.fixture
def client_for():
    def make(user) -> APIClient:
        client = APIClient()
        client.force_authenticate(user)
        return client

    return make
