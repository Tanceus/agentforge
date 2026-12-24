"""A repeated store_record call must not save a second record, but two real calls must save two."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.database import SessionLocal
from app.integrations.llm import LLMDecision, MockLLM, TransientLLMError
from app.integrations.tools import StoreArgs, ToolContext, run_store
from app.models import StoredRecord, Task
from app.services.orchestrator import recover_expired_leases
from app.timeutils import utcnow
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register


@pytest.fixture
def start_task(client):
    token = register(client)["access_token"]
    agent = create_agent(client, token, max_retries=2)

    def start(key="store-retry-01"):
        return client.post(
            f"/api/v1/agents/{agent['id']}/tasks",
            json={"input": {"text": "Urgent: billing portal"}, "idempotency_key": key},
            headers=auth_header(token),
        ).json()

    def get(path):
        return client.get(f"/api/v1/{path}", headers=auth_header(token)).json()

    start.get = get
    return start


def _fail_once_after(monkeypatch, stores, error, complete=MockLLM.complete):
    """Raise ``error`` the first time the model is called after ``stores`` saved records."""
    failures = []

    def fail_once(self, messages, *args, **kwargs):
        saved = sum(m["role"] == "tool" and "record_id" in m["content"] for m in messages)
        if saved == stores and not failures:
            failures.append(error)
            raise error
        return complete(self, messages, *args, **kwargs)

    monkeypatch.setattr(MockLLM, "complete", fail_once)
    return failures


def test_retry_after_store_record_keeps_one_record(start_task, monkeypatch):
    failures = _fail_once_after(monkeypatch, 1, TransientLLMError("LLM request timed out"))
    task_id = start_task()["id"]
    process_available()

    task = start_task.get(f"tasks/{task_id}")
    assert len(failures) == 1
    assert (task["status"], task["attempt"]) == ("completed", 1)
    assert start_task.get(f"records?task_id={task_id}")["total"] == 1


def test_worker_crash_after_store_record_keeps_one_record(start_task, monkeypatch):
    # KeyboardInterrupt skips every "except Exception", so the task stays "running" as after a crash.
    _fail_once_after(monkeypatch, 1, KeyboardInterrupt())
    task_id = start_task()["id"]
    with pytest.raises(KeyboardInterrupt):
        process_available()
    with SessionLocal() as db:
        db.execute(update(Task).values(lease_expires_at=utcnow() - timedelta(seconds=1)))
        db.commit()
    assert recover_expired_leases() == 1
    process_available()

    assert start_task.get(f"tasks/{task_id}")["status"] == "completed"
    assert start_task.get(f"records?task_id={task_id}")["total"] == 1


@pytest.mark.parametrize("second", ["same data", "other data"])
@pytest.mark.parametrize("fail_after", [None, 1, 2])
def test_two_calls_in_one_task_keep_two_records(start_task, monkeypatch, second, fail_after):
    def store_twice(self, messages, *_args, **_kwargs):
        done = sum(m["role"] == "tool" for m in messages)
        if done == 2:
            return LLMDecision(content="Stored both.")
        text = "same data" if done == 0 else second
        return LLMDecision(
            tool_name="store_record",
            arguments={"collection": "notes", "data": {"text": text}},
            tool_call_id=f"call_{done}",
        )

    _fail_once_after(monkeypatch, fail_after, TransientLLMError("LLM request timed out"), store_twice)
    task_id = start_task()["id"]
    process_available()

    assert start_task.get(f"tasks/{task_id}")["status"] == "completed"
    records = start_task.get(f"records?task_id={task_id}")
    assert sorted(item["data"]["text"] for item in records["items"]) == sorted(["same data", second])


def test_concurrent_workers_save_one_record(start_task, monkeypatch):
    task = start_task()
    args = StoreArgs(collection="notes", data={"text": "hello"})

    def context(db):
        return ToolContext(db=db, owner_id=task["owner_id"], agent_id=task["agent_id"], task_id=task["id"])

    with SessionLocal() as slow, SessionLocal() as fast:
        real_add = slow.add
        other = {}

        def add_after_other_worker(record):
            # The other worker saves the same call after this one has checked and before it writes.
            other.update(run_store(args, context(fast)))
            real_add(record)

        monkeypatch.setattr(slow, "add", add_after_other_worker)
        output = run_store(args, context(slow))
        total = slow.scalar(select(func.count()).select_from(StoredRecord))
    assert total == 1
    assert output["record_id"] == other["record_id"]
