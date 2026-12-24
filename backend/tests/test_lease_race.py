"""A worker can finish or renew its lease while recovery is looking at the task."""

from datetime import timedelta

import pytest
from sqlalchemy import update

import app.services.orchestrator as orchestrator
from app.models import Task
from app.timeutils import utcnow
from tests.conftest import auth_header, create_agent, register


def _write(db, task_id, **values):
    db.execute(update(Task).where(Task.id == task_id).values(**values))
    db.commit()


@pytest.mark.parametrize("cancel_requested", [False, True])
@pytest.mark.parametrize("worker_result", ["completed", "running"])
def test_recovery_keeps_what_the_worker_just_saved(client, db, monkeypatch, worker_result, cancel_requested):
    token = register(client)["access_token"]
    agent = create_agent(client, token)
    task_id = client.post(
        f"/api/v1/agents/{agent['id']}/tasks",
        json={"input": {"text": "Urgent: slow worker"}, "idempotency_key": "lease-race-001"},
        headers=auth_header(token),
    ).json()["id"]
    _write(
        db,
        task_id,
        status="running",
        worker_id="worker-1",
        lease_expires_at=utcnow() - timedelta(seconds=1),
        cancel_requested=cancel_requested,
    )

    # as_utc runs after recovery has read the row and before it writes the row.
    real_as_utc = orchestrator.as_utc

    def worker_saves_first(value):
        lease = utcnow() + timedelta(minutes=1) if worker_result == "running" else None
        _write(db, task_id, status=worker_result, lease_expires_at=lease)
        return real_as_utc(value)

    monkeypatch.setattr(orchestrator, "as_utc", worker_saves_first)
    recovered = orchestrator.recover_expired_leases()

    db.expire_all()
    task = db.get(Task, task_id)
    assert task.status == worker_result
    assert task.worker_id == "worker-1"
    assert recovered == 0


def test_expired_task_with_cancel_request_is_cancelled(client, db):
    token = register(client)["access_token"]
    agent = create_agent(client, token)
    task_id = client.post(
        f"/api/v1/agents/{agent['id']}/tasks",
        json={"input": {"text": "Urgent: crashed worker"}, "idempotency_key": "lease-cancel-01"},
        headers=auth_header(token),
    ).json()["id"]
    _write(
        db,
        task_id,
        status="running",
        worker_id="worker-1",
        lease_expires_at=utcnow() - timedelta(seconds=1),
        cancel_requested=True,
    )
    orchestrator.recover_expired_leases()
    detail = client.get(f"/api/v1/tasks/{task_id}", headers=auth_header(token)).json()
    assert detail["status"] == "cancelled"
    assert detail["finished_at"] is not None
    activity = client.get("/api/v1/activity", headers=auth_header(token)).json()["items"]
    assert "task.cancelled" in [item["event_type"] for item in activity]
