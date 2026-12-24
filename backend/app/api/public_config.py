from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_settings

router = APIRouter(tags=["config"])


class PublicConfig(BaseModel):
    """What the dashboard may offer. Anyone can read this, so never add a secret."""

    demo: bool
    registration: bool
    http_tool: bool


@router.get("/config", response_model=PublicConfig)
def public_config() -> PublicConfig:
    settings = get_settings()
    return PublicConfig(
        demo=settings.demo_login_enabled,
        registration=settings.registration_enabled,
        http_tool=settings.http_tool_enabled,
    )
