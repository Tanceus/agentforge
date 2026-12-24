"""The demo account's starting data, and its scheduled reset."""

import logging
from datetime import timedelta

from redis.exceptions import RedisError
from sqlalchemy import delete, func, select, update

from app.config import get_settings
from app.constants import TERMINAL_TASK_STATUSES, dashboard_cache_key
from app.database import SessionLocal
from app.models import Activity, Agent, DeadLetter, StoredRecord, Task, TaskStep, User
from app.models.entities import new_id
from app.redis_client import get_redis
from app.timeutils import utcnow

logger = logging.getLogger(__name__)

DEMO_AGENT_NAME = "Support Triage"
DEMO_IDEMPOTENCY_KEY = "seed-demo-urgent-login"
DEMO_INPUT = {"text": "Urgent: customer cannot log in to the billing portal"}
DEMO_TITLE = "Urgent billing login"


def build_demo_agent(owner_id: str) -> Agent:
    return Agent(
        id=new_id(),
        owner_id=owner_id,
        name=DEMO_AGENT_NAME,
        description="Classifies a support message, branches on urgency, and stores the triage record.",
        system_prompt=(
            "You triage customer support messages. Classify urgency, branch priority versus standard, "
            "and store the resulting record. Do not invent tools."
        ),
        provider="mock",
        model="mock-triage-v1",
        tools=["text_transform", "branch", "store_record"],
        status="active",
        max_retries=2,
        timeout_seconds=60,
    )


def build_demo_task(agent: Agent) -> Task:
    """A pending task. The worker picks up pending rows by itself."""
    return Task(
        agent_id=agent.id,
        owner_id=agent.owner_id,
        idempotency_key=DEMO_IDEMPOTENCY_KEY,
        title=DEMO_TITLE,
        input=DEMO_INPUT,
        input_text=DEMO_INPUT["text"],
        status="pending",
        max_retries=agent.max_retries,
    )


def reset_demo_if_due() -> bool:
    """Replace the demo account's data with the starting data. Returns whether it did.

    Everything happens in one transaction, so a crash leaves the old data and the old schedule.
    """
    hours = get_settings().demo_reset_hours
    if hours <= 0:
        return False
    now = utcnow()
    due = (
        User.is_demo,
        User.is_active,
        func.coalesce(User.demo_reset_at, User.created_at) <= now - timedelta(hours=hours),
    )
    db = SessionLocal()
    try:
        owner_id = db.scalar(select(User.id).where(*due))
        if owner_id is None:
            return False
        # This locks the account's row. A second worker waits here, then finds that nothing is due.
        claimed = db.execute(update(User).where(User.id == owner_id, *due).values(demo_reset_at=now))
        if claimed.rowcount != 1:
            db.rollback()
            return False
        # Locking the tasks stops a worker from starting one, or a visitor from retrying one, meanwhile.
        tasks = db.execute(select(Task.id, Task.status).where(Task.owner_id == owner_id).with_for_update()).all()
        if any(task.status not in TERMINAL_TASK_STATUSES for task in tasks):
            db.rollback()
            logger.info("demo reset is waiting for unfinished tasks")
            return False
        task_ids = [task.id for task in tasks]
        # Only what existed at the start: a visitor may add something while this runs.
        db.execute(delete(TaskStep).where(TaskStep.task_id.in_(task_ids)))
        db.execute(delete(DeadLetter).where(DeadLetter.task_id.in_(task_ids)))
        for model in (StoredRecord, Activity):
            db.execute(delete(model).where(model.owner_id == owner_id, model.created_at <= now))
        db.execute(delete(Task).where(Task.id.in_(task_ids)))
        db.execute(delete(Agent).where(Agent.owner_id == owner_id, Agent.created_at <= now))
        agent = build_demo_agent(owner_id)
        db.add(agent)
        db.flush()
        db.add(build_demo_task(agent))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    try:
        get_redis().delete(dashboard_cache_key(owner_id))
    except RedisError:
        logger.warning("could not clear the demo dashboard cache")
    logger.info("demo account reset, %s tasks removed", len(task_ids))
    return True
