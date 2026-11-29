"""The load test tooling: the seed, and the check that decides whether a run lost,
duplicated or reordered messages."""

from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db import connection
from django.db.models import Count
from django.utils import timezone

from streamline.channels.models import Channel, Follow, StreamSession
from streamline.chat import store
from streamline.chat.models import ChatMessage
from streamline.core.management.commands.bench import check_chat

pytestmark = pytest.mark.django_db

SMALL = {
    "users": 300,
    "channels": 60,
    "follows": 900,
    "messages": 500,
    "big_followers": 200,
    "hot_messages": 100,
    "live": 5,
}


def seed(**options) -> None:
    call_command("seed_scale", stdout=StringIO(), **(SMALL | options))


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setenv("SEED_ALLOWED", "1")


def schema() -> list:
    """Every index and constraint of the application's tables."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public'")
        indexes = cursor.fetchall()
        cursor.execute(
            "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE connamespace = 'public'::regnamespace"
        )
        return sorted(indexes) + sorted(cursor.fetchall())


def test_seed_loads_consistent_data(allowed):
    before = schema()
    seed()
    assert schema() == before  # Indexes dropped for the load are all back.
    assert get_user_model().objects.count() == 300
    assert Channel.objects.count() == 60
    assert Follow.objects.count() == 900
    assert ChatMessage.objects.count() == 500
    assert ChatMessage.objects.filter(channel__slug="load-1").count() == 100
    assert StreamSession.objects.filter(status="LIVE").count() == 5
    counted = {c.pk: c.n for c in Channel.objects.annotate(n=Count("follows"))}
    assert counted == dict(Channel.objects.values_list("pk", "follower_count"))
    assert counted[Channel.objects.get(slug="load-1").pk] == 200
    own = [f for f in Follow.objects.select_related("channel") if f.user_id == f.channel.owner_id]
    assert own == []
    # Ids can still be handed out after loading explicit ones.
    user = get_user_model().objects.create_user(username="after", password="x" * 12)
    assert user.pk > 300
    assert not get_user_model().objects.get(pk=1).has_usable_password()


def test_seed_is_refused_outside_the_load_test_stack(monkeypatch):
    monkeypatch.delenv("SEED_ALLOWED", raising=False)
    with pytest.raises(CommandError, match="load test stack"):
        seed()
    assert not get_user_model().objects.exists()


def test_seed_is_refused_when_there_is_data(allowed, make_channel):
    make_channel()
    with pytest.raises(CommandError, match="not empty"):
        seed()


@pytest.fixture
def run(make_channel):
    """Four stored messages of one load run."""
    channel, _ = make_channel("load-2")
    ids = [f"1000-{n}" for n in range(4)]
    for number, message_id in enumerate(ids):
        ChatMessage.objects.create(
            channel=channel,
            stream_id=store.sortable(message_id),
            user=channel.owner,
            text=f"run1 load-2.{number} 0 m",
            created_at=timezone.now(),
        )
    return channel, ids


def sample(ids: list[str]) -> str:
    return "SAMPLE load-2 " + " ".join(ids)


def problems(ids: list[str], sent: int = 4, rejected: int = 0) -> list[str]:
    lines = [f"SENT load-2 {sent}", f"REJECTED {rejected}", sample(ids)]
    return check_chat("run1", lines)["problems"]


def test_a_clean_run_passes(run):
    _, ids = run
    assert problems(ids) == []
    assert problems(ids[1:3]) == []  # Joined late and left early.
    assert problems(ids, sent=5, rejected=1) == []


@pytest.mark.parametrize(
    "seen",
    [
        lambda ids: [ids[0], ids[2], ids[3]],  # a hole
        lambda ids: [ids[0], ids[2], ids[1], ids[3]],  # another order
        lambda ids: [ids[0], ids[1], ids[1], ids[2]],  # a repeat
        lambda ids: [*ids, "2000-0"],  # never stored
        lambda ids: [],
    ],
)
def test_what_a_subscriber_saw_wrong_is_reported(run, seen):
    _, ids = run
    assert problems(seen(ids))


def test_lost_and_doubled_messages_are_reported(run):
    channel, ids = run
    assert problems(ids, sent=5)  # one accepted message is not stored
    ChatMessage.objects.create(
        channel=channel,
        stream_id=store.sortable("1000-9"),
        user=channel.owner,
        text="run1 load-2.0 0 m",
        created_at=timezone.now(),
    )
    assert "1 messages are stored twice" in problems(ids, sent=5)
