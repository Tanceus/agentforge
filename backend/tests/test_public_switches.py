"""Settings that close parts of the app on a public server."""

from app.config import get_settings
from tests.conftest import auth_header, register

NEW_USER = {"email": "new@example.com", "password": "password123", "full_name": "New"}


def test_registration_can_be_turned_off(client, monkeypatch):
    register(client)
    monkeypatch.setattr(get_settings(), "registration_enabled", False)
    refused = client.post("/api/v1/auth/register", json=NEW_USER)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "registration_closed"
    # The answer must not reveal which addresses have an account.
    known = client.post("/api/v1/auth/register", json={**NEW_USER, "email": "ada@example.com"})
    assert known.json() == refused.json()
    login = {"email": "ada@example.com", "password": "password123"}
    assert client.post("/api/v1/auth/login", json=login).status_code == 200
