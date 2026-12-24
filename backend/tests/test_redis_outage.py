"""A Redis outage is temporary, so auth routes must not report it as a bug or a bad token."""

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from tests.conftest import register


@pytest.mark.parametrize("route", ["refresh", "logout"])
def test_auth_route_returns_503_and_token_survives(client, redis_client, monkeypatch, route):
    body = {"refresh_token": register(client)["refresh_token"]}

    def down(*_args, **_kwargs):
        raise RedisConnectionError("redis down")

    with monkeypatch.context() as outage:
        outage.setattr(redis_client, "execute_command", down)
        failed = client.post(f"/api/v1/auth/{route}", json=body)
    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "dependency_unavailable"
    assert client.post("/api/v1/auth/refresh", json=body).status_code == 200
