import pytest

from streamline.core import views
from streamline.core.redis import get_redis
from streamline.core.tasks import BEAT_KEY, beat_heartbeat


def test_healthz_needs_no_dependencies(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_readyz_checks_database_and_redis(client):
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}


@pytest.mark.parametrize("broken", ["_check_database", "_check_redis"])
@pytest.mark.django_db
def test_readyz_reports_a_failing_dependency(client, monkeypatch, broken):
    def fail():
        raise ConnectionError("down")

    monkeypatch.setattr(views, broken, fail)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert sorted(response.json()["checks"].values()) == ["error", "ok"]


def test_beat_heartbeat_sets_an_expiring_key():
    get_redis().delete(BEAT_KEY)
    beat_heartbeat()
    assert 0 < get_redis().ttl(BEAT_KEY) <= 45
