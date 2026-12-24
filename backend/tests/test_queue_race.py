"""A worker can pop a task before the API has saved it as queued."""

import app.services.orchestrator as orchestrator
from app.database import SessionLocal
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register


def _create_task_with_fast_worker(client, monkeypatch, worker):
    """Run ``worker(task_id)`` right after the Redis push, before the API's next write."""
    token = register(client)["access_token"]
    agent = create_agent(client, token)
    real_enqueue = orchestrator.enqueue_now

    def enqueue_then_work(task_id):
        real_enqueue(task_id)
        monkeypatch.setattr(orchestrator, "enqueue_now", real_enqueue)
        worker(task_id)

    monkeypatch.setattr(orchestrator, "enqueue_now", enqueue_then_work)
    response = client.post(
        f"/api/v1/agents/{agent['id']}/tasks",
        json={"input": {"text": "Urgent: portal outage"}, "idempotency_key": "queue-race-001"},
        headers=auth_header(token),
    )
    assert response.status_code == 201, response.text
    return token, response.json()


def test_completed_task_is_not_requeued_by_the_api(client, monkeypatch):
    token, task = _create_task_with_fast_worker(client, monkeypatch, lambda _task_id: process_available())
    orchestrator.reconcile_queued_tasks()
    process_available()
    records = client.get("/api/v1/records", params={"task_id": task["id"]}, headers=auth_header(token)).json()
    assert records["total"] == 1
    assert task["status"] == "completed"


def test_claimed_task_keeps_its_running_status(client, monkeypatch):
    def claim(task_id):
        orchestrator.pop_task()
        with SessionLocal() as db:
            assert orchestrator.claim_task(db, task_id) is not None

    _token, task = _create_task_with_fast_worker(client, monkeypatch, claim)
    assert task["status"] == "running"
