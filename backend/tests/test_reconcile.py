"""Workers repeatedly look for waiting tasks that Redis has lost. A long queue must not make that slow."""

import pytest
from sqlalchemy import event

import app.services.orchestrator as orchestrator
from app.constants import QUEUE_KEY, queue_marker
from app.database import get_engine
from app.workers.runner import process_available
from tests.conftest import auth_header, create_agent, register


@pytest.fixture
def waiting(client):
    """Five tasks waiting in PostgreSQL and in the Redis queue."""
    token = register(client)["access_token"]
    agent = create_agent(client, token)["id"]
    path = f"/api/v1/agents/{agent}/tasks"
    return [client.post(path, json={"input": {"text": "x"}}, headers=auth_header(token)).json()["id"] for _ in range(5)]


def _expire_markers(redis_client, tasks):
    # A marker lives for 30 seconds. Tasks in a long queue wait longer than that.
    redis_client.delete(*[queue_marker(task) for task in tasks])


def test_a_long_wait_does_not_add_copies_to_the_queue(redis_client, waiting):
    _expire_markers(redis_client, waiting)
    orchestrator.reconcile_queued_tasks()
    assert sorted(redis_client.lrange(QUEUE_KEY, 0, -1)) == sorted(waiting)


def test_tasks_lost_by_redis_are_queued_again(redis_client, waiting):
    redis_client.flushdb()
    assert orchestrator.reconcile_queued_tasks() == 5
    assert sorted(redis_client.lrange(QUEUE_KEY, 0, -1)) == sorted(waiting)
    assert process_available() == 5


def test_only_the_missing_tasks_are_queued_again(redis_client, waiting):
    redis_client.lrem(QUEUE_KEY, 0, waiting[2])
    _expire_markers(redis_client, waiting)
    assert orchestrator.reconcile_queued_tasks() == 1
    assert sorted(redis_client.lrange(QUEUE_KEY, 0, -1)) == sorted(waiting)


def test_the_check_does_not_load_task_contents(redis_client, waiting):
    statements = []
    event.listen(get_engine(), "before_cursor_execute", lambda *args: statements.append(args[2]))
    orchestrator.reconcile_queued_tasks()
    assert statements and not any("tasks.input" in statement for statement in statements)


def test_workers_share_one_check_every_few_seconds(redis_client, waiting):
    assert orchestrator.reconcile_if_due() == 0  # Nothing is missing yet.
    redis_client.delete(QUEUE_KEY)
    _expire_markers(redis_client, waiting)
    assert orchestrator.reconcile_if_due() == 0  # Another check ran a moment ago.
    assert 0 < redis_client.ttl(orchestrator.RECONCILE_KEY) <= orchestrator.RECONCILE_SECONDS
    redis_client.flushdb()  # A Redis restart also loses the timer, so the next loop repairs the queue at once.
    assert orchestrator.reconcile_if_due() == 5
