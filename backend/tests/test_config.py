import pytest
from pydantic import ValidationError

from app.config import Settings, validate_runtime_settings


@pytest.mark.parametrize("value", ["prod", "staging", ""])
def test_unknown_environment_is_rejected(value):
    with pytest.raises(ValidationError):
        Settings(environment=value)


@pytest.mark.parametrize("value", ["production", "Production", " PRODUCTION "])
def test_production_checks_ignore_case_and_spaces(value):
    settings = Settings(environment=value, jwt_secret="change-me")
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_runtime_settings(settings)
