from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_settings

router = APIRouter(tags=["config"])


class PublicConfig(BaseModel):
    """What the dashboard may offer. Anyone can read this, so never add a secret."""

    demo: bool


@router.get("/config", response_model=PublicConfig)
def public_config() -> PublicConfig:
    return PublicConfig(demo=get_settings().demo_login_enabled)
