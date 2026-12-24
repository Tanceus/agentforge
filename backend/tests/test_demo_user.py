"""The production demo account is shared by strangers, so it must be opt-in and restricted."""

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.config import get_settings, validate_runtime_settings
from app.models import Agent, Task, User
from app.seed import seed
from app.workers.runner import process_available
from tests.conftest import auth_header, register

EMAIL = "demo@example.com"
PASSWORD = "a-shared-demo-password"


@pytest.fixture
def production(monkeypatch):
    settings = get_settings()
    values = {
        "environment": "production",
        "jwt_secret": "k" * 40,
        "seed_demo": False,
        "demo_mode": True,
        "demo_user_email": EMAIL,
        "demo_user_password": PASSWORD,
    }
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value)
    return settings


@pytest.fixture
def demo(client, production):
    seed()
    return _login(client).json()["access_token"]


def _login(client, password=PASSWORD):
    return client.post("/api/v1/auth/login", json={"email": EMAIL, "password": password})


def test_production_has_no_demo_user_unless_asked(db, production, monkeypatch):
    monkeypatch.setattr(production, "demo_mode", False)
    monkeypatch.setattr(production, "seed_demo", True)
    seed()
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_demo_mode_creates_the_demo_user_and_no_admin(client, db, demo):
    seed()
    users = db.scalars(select(User)).all()
    assert [(user.email, user.role, user.is_demo) for user in users] == [(EMAIL, "user", True)]
    assert client.get("/api/v1/auth/me", headers=auth_header(demo)).json()["is_demo"] is True
    assert client.get("/api/v1/admin/overview", headers=auth_header(demo)).status_code == 403
    process_available()
    assert [task.status for task in db.scalars(select(Task))] == ["completed"]


@pytest.mark.parametrize("password", ["", "short", "DemoPass123!"])
def test_demo_mode_needs_its_own_password(production, monkeypatch, password):
    monkeypatch.setattr(production, "database_url", "postgresql+psycopg://a:long-random@postgres/a")
    validate_runtime_settings(production)
    monkeypatch.setattr(production, "demo_user_password", password)
    with pytest.raises(RuntimeError, match="DEMO_USER_PASSWORD"):
        validate_runtime_settings(production)


def test_demo_user_cannot_change_its_password_or_profile(client, demo):
    changed = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "another-password"},
        headers=auth_header(demo),
    )
    renamed = client.patch("/api/v1/auth/me", json={"full_name": "Changed"}, headers=auth_header(demo))
    assert (changed.status_code, renamed.status_code) == (403, 403)
    assert _login(client).json()["user"]["full_name"] == "Demo Operator"


def test_demo_agents_use_only_the_mock_provider(client, demo, production, monkeypatch):
    monkeypatch.setattr(production, "llm_provider", "openai")
    headers = auth_header(demo)
    body = {"name": "A", "system_prompt": "x", "tools": ["branch"]}
    assert client.post("/api/v1/agents", json={**body, "provider": "openai"}, headers=headers).status_code == 403
    # Leaving the provider out must not fall through to the server default.
    created = client.post("/api/v1/agents", json=body, headers=headers).json()
    assert created["provider"] == "mock"
    path = f"/api/v1/agents/{created['id']}"
    assert client.patch(path, json={"provider": "openai"}, headers=headers).status_code == 403
    assert client.patch(path, json={"provider": None}, headers=headers).json()["provider"] == "mock"


def test_worker_refuses_another_provider_for_a_demo_agent(client, db, demo, monkeypatch):
    def unexpected(*_args, **_kwargs):
        raise AssertionError("the real provider was called")

    monkeypatch.setattr("app.integrations.llm.OpenAICompatibleLLM.complete", unexpected)
    process_available()
    agent = db.scalar(select(Agent))
    agent.provider = "openai"
    db.commit()
    sent = client.post(f"/api/v1/agents/{agent.id}/tasks", json={"input": {"text": "hi"}}, headers=auth_header(demo))
    process_available()
    task = client.get(f"/api/v1/tasks/{sent.json()['id']}", headers=auth_header(demo)).json()
    assert task["status"] == "failed"
    assert "mock provider" in task["error"]


def test_other_users_keep_full_control(client, demo):
    token = register(client)["access_token"]
    renamed = client.patch("/api/v1/auth/me", json={"full_name": "New Name"}, headers=auth_header(token))
    assert renamed.json()["full_name"] == "New Name"


def test_turning_demo_mode_off_disables_the_account(client, demo, production, monkeypatch):
    monkeypatch.setattr(production, "demo_mode", False)
    seed()
    assert _login(client).status_code == 401
    assert client.get("/api/v1/auth/me", headers=auth_header(demo)).status_code == 401
    monkeypatch.setattr(production, "demo_mode", True)
    seed()
    assert _login(client).status_code == 200


def test_changing_the_configured_password_updates_the_account(client, demo, production, monkeypatch):
    monkeypatch.setattr(production, "demo_user_password", "a-new-shared-password")
    seed()
    assert _login(client).status_code == 401
    assert _login(client, "a-new-shared-password").status_code == 200


def test_demo_mode_does_not_take_over_a_real_account(client, production):
    register(client, email=EMAIL)
    with pytest.raises(RuntimeError, match="DEMO_USER_EMAIL"):
        seed()


def test_restart_restores_an_archived_demo_agent(client, demo):
    listed = client.get("/api/v1/agents", headers=auth_header(demo)).json()["items"]
    client.delete(f"/api/v1/agents/{listed[0]['id']}", headers=auth_header(demo))
    seed()
    restored = client.get("/api/v1/agents", headers=auth_header(demo)).json()["items"]
    assert [(agent["name"], agent["status"]) for agent in restored] == [("Support Triage", "active")]


def test_visitors_sharing_the_demo_account_have_separate_limits(client, demo, production, monkeypatch):
    # Limits reset every clock minute, so stop the clock.
    monkeypatch.setattr("app.security.rate_limit.time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    monkeypatch.setattr(production, "trust_proxy", True)
    monkeypatch.setattr(production, "rate_limit_per_minute", 2)
    monkeypatch.setattr(production, "login_rate_limit_per_minute", 2)

    def visit(address):
        headers = {**auth_header(demo), "X-Forwarded-For": address}
        return client.get("/api/v1/agents", headers=headers).status_code

    def login(address):
        body = {"email": EMAIL, "password": PASSWORD}
        return client.post("/api/v1/auth/login", json=body, headers={"X-Forwarded-For": address}).status_code

    for attempt in (visit, login):
        assert [attempt("203.0.113.7") for _ in range(3)] == [200, 200, 429]
        assert attempt("203.0.113.8") == 200


def _try_demo(client):
    return client.post("/api/v1/auth/demo")


def test_visitor_can_try_the_demo_without_a_password(client, demo):
    config = client.get("/api/v1/config")
    assert config.json()["demo"] is True
    session = _try_demo(client)
    assert session.status_code == 200
    assert session.json()["user"]["email"] == EMAIL
    assert client.get("/api/v1/auth/me", headers=auth_header(session.json()["access_token"])).status_code == 200
    assert PASSWORD not in config.text + session.text


@pytest.mark.parametrize("setting, value", [("demo_mode", False), ("environment", "development")])
def test_demo_sign_in_is_off_without_demo_mode_in_production(client, demo, production, monkeypatch, setting, value):
    # The account still exists and is active, so only the setting protects it.
    monkeypatch.setattr(production, setting, value)
    assert client.get("/api/v1/config").json()["demo"] is False
    refused = _try_demo(client)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "demo_off"


def test_demo_sign_in_only_ever_opens_the_demo_account(client, production):
    # Someone registered the configured address, so it is not a demo account.
    register(client, email=EMAIL)
    assert _try_demo(client).status_code == 403


def test_demo_sign_in_is_rate_limited_per_visitor(client, demo, production, monkeypatch):
    monkeypatch.setattr("app.security.rate_limit.time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    monkeypatch.setattr(production, "trust_proxy", True)
    monkeypatch.setattr(production, "login_rate_limit_per_minute", 2)

    def visit(address):
        return client.post("/api/v1/auth/demo", headers={"X-Forwarded-For": address}).status_code

    assert [visit("203.0.113.7") for _ in range(3)] == [200, 200, 429]
    assert visit("203.0.113.8") == 200
