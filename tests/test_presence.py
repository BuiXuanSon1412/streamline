import pytest
from rest_framework_simplejwt.tokens import AccessToken

from streamline.channels.models import StreamSession
from streamline.core.redis import get_redis
from streamline.media import lifecycle
from streamline.presence import store
from streamline.presence.tasks import recompute_presence

pytestmark = pytest.mark.django_db

TAB = "browser-aaaaaaaaaaaa"


@pytest.fixture
def go_live(django_capture_on_commit_callbacks):
    def go(channel, source_id=None):
        with django_capture_on_commit_callbacks(execute=True):
            session, _ = lifecycle.stream_ready(channel, source_id or f"conn-{channel.pk}")
        return session

    return go


def beat(client, slug="alice", session_id=TAB):
    return client.post(f"/api/v1/channels/{slug}/heartbeat", {"session_id": session_id}, "json")


def test_viewers_expire_after_the_window():
    store.touch(1, "a:one", now=1000)
    store.touch(1, "a:two", now=1030)
    assert store.count(1, now=1044) == 2
    assert store.count(1, now=1045) == 1
    assert store.prune_and_count([1], now=1100) == {1: 0}


def test_several_tabs_of_one_browser_count_once(api, make_channel, go_live):
    go_live(make_channel()[0])
    assert beat(api).json() == {"viewers": 1}
    assert beat(api).json() == {"viewers": 1}
    assert beat(api, session_id="browser-bbbbbbbbbbbb").json() == {"viewers": 2}


def test_a_signed_in_user_counts_once_across_devices(client_for, make_channel, go_live):
    go_live(make_channel()[0])
    viewer = client_for(make_channel("bob")[0].owner)
    beat(viewer, session_id="laptop-aaaaaaaaaaa")
    assert beat(viewer, session_id="phone-bbbbbbbbbbbbb").json() == {"viewers": 1}


@pytest.mark.parametrize("signed_in", [False, True])
def test_a_heartbeat_does_not_touch_the_database(
    api, make_channel, go_live, django_assert_num_queries, signed_in
):
    channel, _ = make_channel()
    go_live(channel)
    if signed_in:  # A real token: forced authentication would hide the user lookup.
        token = AccessToken.for_user(channel.owner)
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    with django_assert_num_queries(0):
        assert beat(api).json() == {"viewers": 1}
    expected = f"u:{channel.owner_id}" if signed_in else f"a:{TAB}"
    assert get_redis().zrange(f"presence:{channel.pk}", 0, -1) == [expected]


def test_heartbeats_survive_redis_losing_the_live_list(api, make_channel, go_live):
    channel, _ = make_channel()
    go_live(channel)
    store.replace_live({})
    assert beat(api).json() == {"viewers": 1}
    recompute_presence()
    assert store.live_channel("alice") == channel.pk


def test_an_ended_stream_leaves_the_live_list_at_the_next_tick(api, make_channel, go_live):
    channel, _ = make_channel()
    session = go_live(channel)
    StreamSession.objects.filter(pk=session.pk).update(status=StreamSession.Status.ENDED)
    recompute_presence()
    assert store.live_channel("alice") is None
    assert beat(api).json() == {"viewers": 0}


def test_offline_channels_collect_no_viewers(api, make_channel):
    channel, _ = make_channel()
    assert beat(api).json() == {"viewers": 0}
    assert store.count(channel.pk) == 0


@pytest.mark.parametrize("body", [{}, {"session_id": "short"}, {"session_id": "x y" * 10}])
def test_anonymous_heartbeats_need_a_valid_session_id(api, make_channel, go_live, body):
    go_live(make_channel()[0])
    assert api.post("/api/v1/channels/alice/heartbeat", body, "json").status_code == 400


def test_heartbeat_for_an_unknown_channel(api, db):
    assert beat(api, "nobody").status_code == 404


def test_discovery_orders_by_viewers_and_filters_by_category(api, make_channel, go_live):
    streams = [("one", "Music", 1), ("two", "games", 3), ("three", "music", 2)]
    for slug, category, viewers in streams:
        channel, _ = make_channel(slug, category=category)
        go_live(channel)
        for number in range(viewers):
            store.touch(channel.pk, f"a:{number}")
    make_channel("offline", category="music")
    recompute_presence()

    def listed(query=""):
        return [(c["slug"], c["viewers"]) for c in api.get(f"/api/v1/streams{query}").json()]

    assert listed() == [("two", 3), ("three", 2), ("one", 1)]
    assert listed("?category=MUSIC") == [("three", 2), ("one", 1)]
    assert listed("?limit=1") == [("two", 3)]
    assert listed("?category=cooking") == []
    assert api.get("/api/v1/channels/two").json()["viewers"] == 3


def test_a_new_stream_is_listed_before_the_next_tick(api, make_channel, go_live):
    go_live(make_channel(category="music")[0])
    assert [c["slug"] for c in api.get("/api/v1/streams?category=music").json()] == ["alice"]


def test_ranking_follows_ended_sessions_and_category_changes(api, make_channel, go_live):
    channel, _ = make_channel(category="music")
    session = go_live(channel)
    recompute_presence()

    channel.category = "games"
    channel.save(update_fields=["category"])
    recompute_presence()
    assert store.top(10, "music") == []
    assert store.top(10, "games") == [(channel.pk, 0)]

    session.status = StreamSession.Status.ENDED
    session.save(update_fields=["status"])
    assert api.get("/api/v1/streams").json() == []  # before the tick: the database wins
    recompute_presence()
    assert store.top(10) == []


def test_peak_viewers_only_goes_up(make_channel, go_live):
    channel, _ = make_channel()
    session = go_live(channel)
    store.touch(channel.pk, "a:1", now=1000)
    store.touch(channel.pk, "a:2", now=1000)
    recompute_presence(now=1001)
    recompute_presence(now=2000)
    session.refresh_from_db()
    assert session.peak_viewers == 2


def test_discovery_does_not_query_per_channel(
    api, make_channel, go_live, django_assert_max_num_queries
):
    for number in range(5):
        go_live(make_channel(f"channel-{number}")[0])
    with django_assert_max_num_queries(1):
        assert len(api.get("/api/v1/streams").json()) == 5
