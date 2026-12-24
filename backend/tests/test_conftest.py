import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_conftest_registers_every_table_by_itself():
    """A fresh interpreter is needed: other test modules import the models and hide the bug."""
    code = "import tests.conftest; from app.database import Base; print(','.join(sorted(Base.metadata.tables)))"
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().split(",") == [
        "activity",
        "agents",
        "dead_letters",
        "stored_records",
        "task_steps",
        "tasks",
        "users",
    ]
