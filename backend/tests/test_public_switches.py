"""Settings that close parts of the app on a public server."""

from app.config import get_settings
from app.integrations.llm import LLMDecision, MockLLM
from app.workers.runner import process_available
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


def test_http_tool_can_be_turned_off(client, monkeypatch):
    headers = auth_header(register(client)["access_token"])
    body = {"name": "A", "system_prompt": "x", "tools": ["http_request", "branch"]}
    earlier = client.post("/api/v1/agents", json=body, headers=headers).json()
    path = f"/api/v1/agents/{earlier['id']}"
    client.post(f"{path}/start", headers=headers)
    monkeypatch.setattr(get_settings(), "http_tool_enabled", False)

    refused = client.post("/api/v1/agents", json=body, headers=headers)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "tool_disabled"
    assert client.patch(path, json={"tools": ["http_request"]}, headers=headers).status_code == 403
    assert client.patch(path, json={"name": "Renamed"}, headers=headers).status_code == 200

    # An agent saved earlier still lists the tool, so the worker must refuse it too.
    def unexpected(*_args, **_kwargs):
        raise AssertionError("a request was sent")

    monkeypatch.setattr("app.integrations.tools.safe_fetch", unexpected)

    def choose_http(*_args, **_kwargs):
        return LLMDecision(tool_name="http_request", arguments={"method": "GET", "url": "https://example.com"})

    monkeypatch.setattr(MockLLM, "complete", choose_http)
    sent = client.post(f"{path}/tasks", json={"input": {"text": "x"}}, headers=headers).json()
    process_available()
    task = client.get(f"/api/v1/tasks/{sent['id']}", headers=headers).json()
    assert task["status"] == "failed"
    assert "not allowed" in task["error"]


def test_dashboard_can_read_what_is_turned_off(client, monkeypatch):
    path = "/api/v1/config"
    assert client.get(path).json() == {"demo": False, "registration": True, "http_tool": True}
    monkeypatch.setattr(get_settings(), "registration_enabled", False)
    assert client.get(path).json() == {"demo": False, "registration": False, "http_tool": True}
    monkeypatch.setattr(get_settings(), "http_tool_enabled", False)
    assert client.get(path).json() == {"demo": False, "registration": False, "http_tool": False}
