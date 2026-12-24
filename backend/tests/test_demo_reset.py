"""The shared demo account is cleared on a schedule, without touching anyone else."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.config import get_settings
from app.models import Activity, Agent, DeadLetter, StoredRecord, Task, TaskStep, User
from app.seed import seed
from app.services.demo import reset_demo_if_due
from app.services.orchestrator import reconcile_queued_tasks
from app.timeutils import utcnow
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register

OWNED = (Agent, Task, StoredRecord, Activity, DeadLetter)


@pytest.fixture
def settings(monkeypatch):
    settings = get_settings()
    for name, value in {
        "environment": "production",
        "demo_mode": True,
        "demo_user_password": "a-shared-demo-password",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return settings


@pytest.fixture
def demo(client, settings):
    """The seeded account after a visitor has used it. Returns the visitor's token."""
    seed()
    process_available()
    login = {"email": "demo@example.com", "password": "a-shared-demo-password"}
    token = client.post("/api/v1/auth/login", json=login).json()["access_token"]
    _use(client, token)
    return token


def _use(client, token):
    """Make a completed task with a record, and a failed task with a dead letter."""
    agent = create_agent(client, token, name="Mine", max_retries=0)
    _send(client, token, agent["id"], {"text": "hello"})
    process_available()
    agent = create_agent(client, token, name="Broken", tools=["branch"], max_retries=0)
    broken = _send(client, token, agent["id"], {"text": "x"})
    from app.database import SessionLocal
    from app.services.orchestrator import fail_task

    with SessionLocal() as db:
        fail_task(db, db.get(Task, broken["id"]), "broken", dead_letter=True)
    process_available()


def _send(client, token, agent_id, data):
    sent = client.post(f"/api/v1/agents/{agent_id}/tasks", json={"input": data}, headers=auth_header(token))
    assert sent.status_code == 201, sent.text
    return sent.json()


def _worker_round():
    # The worker loop queues pending rows before it takes the next task.
    reconcile_queued_tasks()
    process_available()


def _demo_id(db):
    return db.scalar(select(User.id).where(User.is_demo))


def _snapshot(db, owner_id):
    db.expire_all()
    rows = {model.__name__: sorted(db.scalars(select(model.id).where(model.owner_id == owner_id))) for model in OWNED}
    steps = select(TaskStep.id).join(Task, Task.id == TaskStep.task_id).where(Task.owner_id == owner_id)
    return {**rows, "TaskStep": sorted(db.scalars(steps))}


def _make_due(db):
    db.execute(update(User).values(demo_reset_at=utcnow() - timedelta(hours=7)))
    db.commit()


def test_reset_restores_the_seeded_agent_and_task(client, db, demo):
    before = _snapshot(db, _demo_id(db))
    assert all(before.values()), "the visitor must leave a row in every table"
    _make_due(db)
    assert reset_demo_if_due() is True
    _worker_round()

    headers = auth_header(demo)
    agents = client.get("/api/v1/agents", headers=headers).json()["items"]
    tasks = client.get("/api/v1/tasks", headers=headers).json()["items"]
    assert [(agent["name"], agent["status"]) for agent in agents] == [("Support Triage", "active")]
    assert [(task["title"], task["status"]) for task in tasks] == [("Urgent billing login", "completed")]
    assert client.get("/api/v1/records", headers=headers).json()["total"] == 1
    after = _snapshot(db, _demo_id(db))
    assert all(not set(before[name]) & set(after[name]) for name in before)
    assert after["DeadLetter"] == []


def test_reset_never_touches_other_users(client, db, demo):
    other = register(client, email="other@example.com")
    _use(client, other["access_token"])
    before = _snapshot(db, other["user"]["id"])
    assert all(before.values())
    _make_due(db)
    assert reset_demo_if_due() is True
    assert _snapshot(db, other["user"]["id"]) == before


def test_nothing_is_reset_without_a_demo_account(client, db):
    user = register(client)
    _use(client, user["access_token"])
    before = _snapshot(db, user["user"]["id"])
    _make_due(db)
    assert reset_demo_if_due() is False
    assert _snapshot(db, user["user"]["id"]) == before


@pytest.mark.parametrize("hours, age, expected", [(6, 5.9, False), (6, 6.1, True), (1, 1.1, True), (0, 1000, False)])
def test_reset_follows_the_schedule(db, demo, settings, monkeypatch, hours, age, expected):
    monkeypatch.setattr(settings, "demo_reset_hours", hours)
    db.execute(update(User).values(demo_reset_at=utcnow() - timedelta(hours=age)))
    db.commit()
    assert reset_demo_if_due() is expected
    # The next one waits for a full interval again.
    assert reset_demo_if_due() is False


def test_first_reset_is_one_interval_after_the_account_was_created(db, demo):
    assert reset_demo_if_due() is False
    db.execute(update(User).values(created_at=utcnow() - timedelta(hours=7)))
    db.commit()
    assert reset_demo_if_due() is True


@pytest.mark.parametrize("status", ["pending", "queued", "running"])
def test_reset_waits_for_unfinished_tasks(client, db, demo, status):
    _make_due(db)
    owner = _demo_id(db)
    task_id = db.scalar(select(Task.id).where(Task.owner_id == owner))
    db.execute(update(Task).where(Task.id == task_id).values(status=status))
    db.commit()
    before = _snapshot(db, owner)
    assert reset_demo_if_due() is False
    assert _snapshot(db, owner) == before

    db.execute(update(Task).where(Task.id == task_id).values(status="completed"))
    db.commit()
    assert reset_demo_if_due() is True


def test_reset_during_a_running_task_lets_it_finish(client, db, demo, monkeypatch):
    from app.integrations.llm import MockLLM

    results = []
    complete = MockLLM.complete

    def reset_meanwhile(self, *args, **kwargs):
        results.append(reset_demo_if_due())
        return complete(self, *args, **kwargs)

    agent = client.get("/api/v1/agents?q=Mine", headers=auth_header(demo)).json()["items"][0]
    task = _send(client, demo, agent["id"], {"text": "still working"})
    _make_due(db)
    monkeypatch.setattr(MockLLM, "complete", reset_meanwhile)
    process_available()
    assert len(results) > 1 and not any(results)
    finished = client.get(f"/api/v1/tasks/{task['id']}", headers=auth_header(demo)).json()
    assert finished["status"] == "completed"
    monkeypatch.undo()


def test_failed_reset_changes_nothing_and_is_tried_again(client, db, demo, monkeypatch):
    before = _snapshot(db, _demo_id(db))
    _make_due(db)

    def fail(*_args):
        raise RuntimeError("stopped halfway")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.demo.build_demo_task", fail)
        with pytest.raises(RuntimeError):
            reset_demo_if_due()
    assert _snapshot(db, _demo_id(db)) == before
    assert reset_demo_if_due() is True


def test_disabled_demo_account_is_left_alone(db, demo, settings, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", False)
    seed()
    _make_due(db)
    before = _snapshot(db, _demo_id(db))
    assert reset_demo_if_due() is False
    assert _snapshot(db, _demo_id(db)) == before


def test_restoring_the_seeded_task_ignores_the_daily_caps(client, db, demo, settings, monkeypatch):
    monkeypatch.setattr(settings, "daily_tasks_per_user", 1)
    monkeypatch.setattr(settings, "daily_tasks_total", 1)
    _make_due(db)
    assert reset_demo_if_due() is True
    _worker_round()
    tasks = client.get("/api/v1/tasks", headers=auth_header(demo)).json()["items"]
    assert [task["status"] for task in tasks] == ["completed"]
