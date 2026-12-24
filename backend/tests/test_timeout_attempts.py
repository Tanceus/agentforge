"""A step that outlasts the lease must use up an attempt, or the task loops forever."""

from datetime import timedelta

import pytest
from sqlalchemy import update

from app.database import SessionLocal
from app.integrations.llm import MockLLM
from app.models import Task
from app.services.orchestrator import recover_expired_leases
from app.timeutils import utcnow
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register


def _expire_lease(**values):
    with SessionLocal() as db:
        db.execute(update(Task).values(lease_expires_at=utcnow() - timedelta(seconds=1), **values))
        db.commit()


@pytest.fixture
def queued(client):
    token = register(client)["access_token"]
    agent = create_agent(client, token, max_retries=1)
    task_id = client.post(
        f"/api/v1/agents/{agent['id']}/tasks",
        json={"input": {"text": "Urgent: slow step"}, "idempotency_key": "slow-step-0001"},
        headers=auth_header(token),
    ).json()["id"]

    def get(path):
        return client.get(f"/api/v1/{path}", headers=auth_header(token)).json()

    return task_id, get


def test_slow_step_is_retried_then_dead_lettered(queued, monkeypatch):
    task_id, get = queued
    real_complete = MockLLM.complete

    def slow_complete(self, *args, **kwargs):
        _expire_lease()  # same effect as a call that takes longer than the agent timeout
        return real_complete(self, *args, **kwargs)

    monkeypatch.setattr(MockLLM, "complete", slow_complete)
    for _ in range(4):
        process_available()
        recover_expired_leases()

    task = get(f"tasks/{task_id}")
    assert (task["status"], task["dead_letter"], task["attempt"]) == ("failed", True, 2)
    assert "timeout" in task["error"]
    assert get("dead-letters")["total"] == 1


def test_recovery_uses_an_attempt(queued):
    task_id, get = queued
    _expire_lease(status="running", worker_id="crashed")
    assert recover_expired_leases() == 1
    assert get(f"tasks/{task_id}")["attempt"] == 1


def test_recovery_dead_letters_when_attempts_run_out(queued):
    task_id, get = queued
    _expire_lease(status="running", worker_id="crashed", attempt=1)
    assert recover_expired_leases() == 0
    task = get(f"tasks/{task_id}")
    assert (task["status"], task["dead_letter"]) == ("failed", True)
    assert get("dead-letters")["total"] == 1
