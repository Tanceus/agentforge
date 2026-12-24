"""Controls that stop a public deployment from running up an LLM bill."""

import json

import httpx
import pytest
from sqlalchemy import select

from app.config import get_settings, validate_runtime_settings
from app.integrations.llm import LLMDecision, OpenAICompatibleLLM
from app.models import Agent, Task
from app.seed import seed
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def token(client):
    return register(client)["access_token"]


@pytest.fixture
def allowed(settings, monkeypatch):
    monkeypatch.setattr(settings, "llm_openai_enabled", True)
    monkeypatch.setattr(settings, "llm_allowed_models", "small-model, other-model")
    monkeypatch.setattr(settings, "llm_model", "small-model")


def _send(client, token, agent_id, key, **extra):
    return client.post(
        f"/api/v1/agents/{agent_id}/tasks",
        json={"input": {"text": "hello"}, "idempotency_key": key, **extra},
        headers=auth_header(token),
    )


def _create(client, token, **fields):
    body = {"name": "A", "system_prompt": "x", "tools": ["branch"], **fields}
    return client.post("/api/v1/agents", json=body, headers=auth_header(token))


def test_openai_is_off_by_default(client, token):
    refused = _create(client, token, provider="openai")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "llm_not_allowed"


def test_only_listed_models_can_be_chosen(client, token, allowed):
    assert _create(client, token, provider="openai", model="big-model").status_code == 403
    agent = _create(client, token, provider="openai", model="other-model")
    assert agent.status_code == 201
    path = f"/api/v1/agents/{agent.json()['id']}"
    assert client.patch(path, json={"model": "big-model"}, headers=auth_header(token)).status_code == 403
    assert client.patch(path, json={"name": "Renamed"}, headers=auth_header(token)).status_code == 200
    # No model means the server's own model, which is on the list.
    assert _create(client, token, provider="openai").status_code == 201


def test_unlisted_model_is_refused_when_openai_is_the_server_default(client, token, allowed, settings, monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    assert _create(client, token, model="big-model").status_code == 403


@pytest.mark.parametrize("enabled, model", [(False, "small-model"), (True, "big-model")])
def test_worker_checks_again_for_agents_saved_earlier(
    client, db, token, allowed, settings, monkeypatch, enabled, model
):
    calls = []
    monkeypatch.setattr(OpenAICompatibleLLM, "complete", lambda *_a, **_k: calls.append(1) or LLMDecision(content="x"))
    agent = db.scalar(select(Agent).where(Agent.id == create_agent(client, token)["id"]))
    agent.provider, agent.model = "openai", model
    db.commit()
    monkeypatch.setattr(settings, "llm_openai_enabled", enabled)
    task_id = _send(client, token, agent.id, "saved-earlier").json()["id"]
    process_available()
    assert client.get(f"/api/v1/tasks/{task_id}", headers=auth_header(token)).json()["status"] == "failed"
    assert calls == []


def test_each_call_limits_its_output(settings, monkeypatch):
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_max_tokens", 321)
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "done"}}]})

    llm = OpenAICompatibleLLM(client=httpx.Client(transport=httpx.MockTransport(handler)))
    llm.complete([], ["branch"], attempt=1, raw_input={}, model="small-model")
    assert sent[0]["max_tokens"] == 321


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"llm_provider": "openai"}, "LLM_OPENAI_ENABLED"),
        ({"llm_openai_enabled": True, "llm_model": "big-model"}, "LLM_ALLOWED_MODELS"),
    ],
)
def test_contradictory_settings_stop_startup(settings, monkeypatch, changes, message):
    monkeypatch.setattr(settings, "llm_allowed_models", "small-model")
    for name, value in changes.items():
        monkeypatch.setattr(settings, name, value)
    with pytest.raises(RuntimeError, match=message):
        validate_runtime_settings(settings)


def test_daily_cap_per_user(client, token, settings, monkeypatch):
    monkeypatch.setattr(settings, "daily_tasks_per_user", 2)
    agent = create_agent(client, token)["id"]
    assert [_send(client, token, agent, f"daily-{n:04d}").status_code for n in range(2)] == [201, 201]
    # Repeating a request creates nothing, so it does not count.
    assert _send(client, token, agent, "daily-0001").status_code == 200
    refused = _send(client, token, agent, "daily-0002")
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "daily_limit"
    assert 0 < int(refused.headers["retry-after"]) <= 86_400

    other = register(client, email="other@example.com")["access_token"]
    assert _send(client, other, create_agent(client, other)["id"], "daily-0000").status_code == 201


def test_daily_cap_for_everyone(client, token, settings, monkeypatch):
    monkeypatch.setattr(settings, "daily_tasks_total", 2)
    agent = create_agent(client, token)["id"]
    assert [_send(client, token, agent, f"total-{n:04d}").status_code for n in range(3)] == [201, 201, 429]
    other = register(client, email="other@example.com")["access_token"]
    assert _send(client, other, create_agent(client, other)["id"], "total-0000").status_code == 429


def test_manual_retry_counts_towards_the_daily_cap(client, db, token, settings, monkeypatch):
    monkeypatch.setattr(settings, "daily_tasks_per_user", 1)
    agent = create_agent(client, token, max_retries=0)["id"]
    failing = _send(client, token, agent, "retry-0001", input={"text": "x", "simulate_transient_failures": 5})
    process_available()
    path = f"/api/v1/tasks/{failing.json()['id']}"
    assert client.get(path, headers=auth_header(token)).json()["status"] == "failed"
    assert client.post(f"{path}/retry", headers=auth_header(token)).status_code == 429
    assert client.get(path, headers=auth_header(token)).json()["status"] == "failed"


@pytest.fixture
def demo_token(client, settings, monkeypatch):
    for name, value in {
        "environment": "production",
        "demo_mode": True,
        "demo_user_password": "a-shared-demo-password",
        "trust_proxy": True,
        "demo_daily_tasks_per_visitor": 2,
    }.items():
        monkeypatch.setattr(settings, name, value)
    seed()
    login = {"email": "demo@example.com", "password": "a-shared-demo-password"}
    return client.post("/api/v1/auth/login", json=login).json()["access_token"]


def _visitor_sends(client, token, address, count):
    headers = {**auth_header(token), "X-Forwarded-For": address}
    agent = client.get("/api/v1/agents", headers=headers).json()["items"][0]["id"]
    sent = [
        client.post(f"/api/v1/agents/{agent}/tasks", json={"input": {"text": "hello"}}, headers=headers)
        for _ in range(count)
    ]
    return [response.status_code for response in sent], sent[-1]


def test_one_demo_visitor_cannot_use_up_the_shared_cap(client, demo_token, settings, monkeypatch):
    # The seeded task counts once, so three more tasks fit under the shared cap.
    monkeypatch.setattr(settings, "daily_tasks_per_user", 4)
    statuses, refused = _visitor_sends(client, demo_token, "203.0.113.7", 8)
    assert statuses == [201, 201] + [429] * 6
    assert refused.json()["error"]["code"] == "daily_limit"
    assert int(refused.headers["retry-after"]) > 0
    # The refused requests did not count, so a second visitor still gets the last place.
    assert _visitor_sends(client, demo_token, "203.0.113.8", 2)[0] == [201, 429]


def test_demo_visitor_cannot_retry_past_the_cap(client, db, demo_token):
    _visitor_sends(client, demo_token, "203.0.113.7", 2)
    task = db.scalar(select(Task).where(Task.title == "hello"))
    task.status = "failed"
    db.commit()
    headers = {**auth_header(demo_token), "X-Forwarded-For": "203.0.113.7"}
    assert client.post(f"/api/v1/tasks/{task.id}/retry", headers=headers).status_code == 429


def test_visitor_cap_is_only_for_the_demo_account(client, demo_token):
    token = register(client, email="other@example.com")["access_token"]
    agent = create_agent(client, token)["id"]
    assert [_send(client, token, agent, f"normal-{n:03d}").status_code for n in range(3)] == [201, 201, 201]
