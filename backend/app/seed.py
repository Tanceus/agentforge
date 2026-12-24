import logging

from sqlalchemy import select, update

from app.config import get_settings
from app.database import SessionLocal
from app.models import Agent, Task, User
from app.security.passwords import hash_password, verify_password
from app.services.activity import record_activity

logger = logging.getLogger(__name__)

DEMO_AGENT_NAME = "Support Triage"
DEMO_IDEMPOTENCY_KEY = "seed-demo-urgent-login"
DEMO_INPUT = {"text": "Urgent: customer cannot log in to the billing portal"}


def _ensure_user(db, email: str, password: str, full_name: str, role: str) -> User:
    user = db.scalar(select(User).where(User.email == email.lower()))
    if user:
        return user
    user = User(
        email=email.lower(),
        password_hash=hash_password(password),
        full_name=full_name,
        role=role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _ensure_production_demo(db) -> User:
    settings = get_settings()
    email = settings.demo_user_email.lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is not None and not user.is_demo:
        raise RuntimeError("DEMO_USER_EMAIL already belongs to a registered account")
    if user is None:
        user = User(email=email, full_name="Demo Operator", role="user", is_demo=True)
        db.add(user)
    user.is_active = True
    if user.password_hash is None or not verify_password(settings.demo_user_password, user.password_hash):
        user.password_hash = hash_password(settings.demo_user_password)
    # Only the configured account may be active, for example after DEMO_USER_EMAIL changes.
    db.execute(update(User).where(User.is_demo, User.email != email).values(is_active=False))
    db.commit()
    return user


def seed() -> None:
    settings = get_settings()
    production = settings.environment == "production"
    if not production and not settings.seed_demo:
        return
    db = SessionLocal()
    try:
        if production and not settings.demo_mode:
            # The password is public, so an earlier demo account must stop working.
            db.execute(update(User).where(User.is_demo).values(is_active=False))
            db.commit()
            logger.info("demo account is off")
            return
        if production:
            demo = _ensure_production_demo(db)
        else:
            demo = _ensure_user(
                db,
                settings.demo_user_email,
                settings.demo_user_password,
                "Demo Operator",
                "user",
            )
            _ensure_user(
                db,
                settings.admin_user_email,
                settings.admin_user_password,
                "Platform Admin",
                "admin",
            )
        agent = db.scalar(
            select(Agent).where(
                Agent.owner_id == demo.id, Agent.name == DEMO_AGENT_NAME, Agent.status != "archived"
            )
        )
        if agent is None:
            agent = Agent(
                owner_id=demo.id,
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
            db.add(agent)
            db.commit()
            db.refresh(agent)
            record_activity(db, demo.id, "agent.created", "Seeded the Support Triage demo agent", agent_id=agent.id)

        existing = db.scalar(
            select(Task).where(Task.owner_id == demo.id, Task.idempotency_key == DEMO_IDEMPOTENCY_KEY)
        )
        if existing is None:
            from app.services.orchestrator import create_task
            from app.workers.runner import process_available

            create_task(
                db,
                agent,
                demo.id,
                DEMO_INPUT,
                DEMO_IDEMPOTENCY_KEY,
                "Urgent billing login",
            )
            if not production:
                process_available()
            logger.info("seeded demo user, agent, and first execution")
        else:
            logger.info("demo data already present")
    finally:
        db.close()


if __name__ == "__main__":
    from app.logging_config import configure_logging

    configure_logging(get_settings().log_level)
    seed()
