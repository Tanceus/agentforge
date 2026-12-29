from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "AgentForge"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://agentforge:agentforge@localhost:5432/agentforge"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    refresh_token_days: int = 7
    llm_provider: str = "mock"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0
    llm_openai_enabled: bool = False
    llm_allowed_models: str = "gpt-4o-mini"
    llm_max_tokens: int = Field(default=1000, ge=1)
    # For load and crash tests only: makes each mock model call take this long.
    mock_llm_delay_seconds: float = Field(default=0, ge=0, le=60)
    cors_origins: str = "http://localhost:5173,http://localhost:8080"
    rate_limit_per_minute: int = 120
    task_rate_limit_per_minute: int = 30
    login_rate_limit_per_minute: int = 20
    # Tasks per UTC day. 0 turns a cap off.
    daily_tasks_per_user: int = Field(default=100, ge=0)
    daily_tasks_total: int = Field(default=500, ge=0)
    retry_base_seconds: float = 1.0
    retry_max_seconds: float = 60.0
    seed_demo: bool = True
    demo_mode: bool = False
    demo_daily_tasks_per_visitor: int = Field(default=15, ge=0)
    demo_reset_hours: float = Field(default=6, ge=0)
    registration_enabled: bool = True
    demo_user_email: str = "demo@example.com"
    demo_user_password: str = "DemoPass123!"
    admin_user_email: str = "admin@example.com"
    admin_user_password: str = "AdminPass123!"
    trust_proxy: bool = False
    max_request_bytes: int = 1_000_000
    worker_metrics_port: int = 9100
    http_tool_enabled: bool = True
    http_tool_timeout_seconds: float = 10.0
    http_tool_max_bytes: int = 200_000
    max_agent_steps: int = 8
    dashboard_cache_seconds: int = 5
    worker_heartbeat_seconds: int = 15

    @field_validator("environment", mode="before")
    @classmethod
    def normalize_environment(cls, value: object) -> object:
        """Accept "Production" but not "prod": a typo must not skip the production checks."""
        return value.strip().lower() if isinstance(value, str) else value

    @property
    def demo_login_enabled(self) -> bool:
        """DEMO_MODE does nothing outside production."""
        return self.demo_mode and self.environment == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def llm_allowed_model_set(self) -> set[str]:
        return {model.strip() for model in self.llm_allowed_models.split(",") if model.strip()}

    @property
    def refresh_token_seconds(self) -> int:
        return self.refresh_token_days * 24 * 60 * 60


WEAK_SECRETS = {
    "change-me",
    "change-me-in-production",
    "dev-only-change-me-agentforge-secret",
}


def validate_runtime_settings(settings: Settings) -> None:
    if settings.llm_provider == "openai" and not settings.llm_openai_enabled:
        raise RuntimeError("LLM_PROVIDER=openai also needs LLM_OPENAI_ENABLED=true")
    if settings.llm_openai_enabled and settings.llm_model not in settings.llm_allowed_model_set:
        raise RuntimeError("LLM_MODEL must be listed in LLM_ALLOWED_MODELS")
    if settings.environment == "production":
        if settings.mock_llm_delay_seconds:
            raise RuntimeError("MOCK_LLM_DELAY_SECONDS is for tests and must not be set in production")
        if settings.jwt_secret in WEAK_SECRETS or len(settings.jwt_secret) < 32:
            raise RuntimeError("JWT_SECRET must be a unique value of at least 32 characters in production")
        if (make_url(settings.database_url).password or "") in {"", "agentforge"}:
            raise RuntimeError("DATABASE_URL must contain a database password that is not the default in production")
        if settings.demo_mode and (
            len(settings.demo_user_password) < 12 or settings.demo_user_password == "DemoPass123!"
        ):
            raise RuntimeError("DEMO_USER_PASSWORD must be your own value of at least 12 characters when DEMO_MODE is on")
        if settings.seed_demo and settings.demo_user_password == "DemoPass123!":
            raise RuntimeError("Refusing to seed default demo passwords when ENVIRONMENT=production")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    validate_runtime_settings(settings)
    return settings
