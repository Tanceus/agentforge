import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import Base, reset_db_state


@pytest.fixture
def engine(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'migrate.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    reset_db_state()
    engine = create_engine(url)
    yield engine
    engine.dispose()


def _insert(engine, record_id, call_key=None):
    column, value = (", call_key", ", :key") if call_key else ("", "")
    with engine.begin() as connection:
        connection.execute(
            text(
                f"INSERT INTO stored_records (id, owner_id, task_id, collection, data, created_at{column})"
                f" VALUES (:id, 'owner', 'task', 'demo', '{{}}', '2026-12-24'{value})"
            ),
            {"id": record_id, "key": call_key} if call_key else {"id": record_id},
        )


def _count(engine):
    with engine.connect() as connection:
        return connection.scalar(text("SELECT count(*) FROM stored_records"))


def test_alembic_upgrade_matches_the_models(engine):
    command.upgrade(Config("alembic.ini"), "head")
    tables = set(inspect(engine).get_table_names())
    assert {"users", "agents", "tasks", "task_steps", "activity", "stored_records", "dead_letters"} <= tables
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_record_call_key_migration_keeps_existing_duplicates(engine):
    config = Config("alembic.ini")
    command.upgrade(config, "0001_initial")
    _insert(engine, "old-1")
    _insert(engine, "old-2")

    command.upgrade(config, "head")
    assert _count(engine) == 2
    _insert(engine, "new-1", "key")
    with pytest.raises(IntegrityError):
        _insert(engine, "new-2", "key")

    command.downgrade(config, "0001_initial")
    assert _count(engine) == 3
