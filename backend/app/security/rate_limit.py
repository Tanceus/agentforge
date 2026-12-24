import time

from redis.exceptions import RedisError

from app.config import get_settings
from app.constants import rate_key
from app.errors import AppError
from app.redis_client import get_redis

DAY_SECONDS = 86_400


def enforce_rate_limit(identity: str, scope: str, limit: int) -> None:
    if limit <= 0:
        return
    window = int(time.time()) // 60
    key = rate_key(scope, identity, window)
    try:
        client = get_redis()
        count = int(client.incr(key))
        if count == 1:
            client.expire(key, 70)
    except RedisError as exc:
        raise AppError("dependency_unavailable", "Rate limiter is unavailable", 503) from exc
    if count > limit:
        raise AppError(
            "rate_limited",
            "Too many requests",
            429,
            details={"retry_after_seconds": 60},
        )


def _count_today(client, identity: str, seconds_left: int) -> int:
    key = rate_key("daily-tasks", identity, int(time.time()) // DAY_SECONDS)
    count = int(client.incr(key))
    if count == 1:
        client.expire(key, seconds_left + 60)
    return count


def enforce_daily_task_cap(user_id: str, demo_visitor: str | None = None) -> None:
    """Count one task for the demo visitor, the user, and the whole server. Days are in UTC."""
    settings = get_settings()
    seconds_left = DAY_SECONDS - int(time.time()) % DAY_SECONDS
    visitor_cap = settings.demo_daily_tasks_per_visitor if demo_visitor else 0
    caps = (
        (demo_visitor, visitor_cap, "Your daily demo limit is used up"),
        (user_id, settings.daily_tasks_per_user, "Your daily task limit is used up"),
        ("everyone", settings.daily_tasks_total, "This server's daily task limit is used up"),
    )
    for identity, cap, message in caps:
        if cap <= 0:
            continue
        try:
            count = _count_today(get_redis(), identity, seconds_left)
        except RedisError as exc:
            raise AppError("dependency_unavailable", "Rate limiter is unavailable", 503) from exc
        if count > cap:
            # The narrowest cap comes first, so refused requests never count towards a shared one.
            raise AppError("daily_limit", message, 429, details={"retry_after_seconds": seconds_left})


def client_ip(request) -> str:  # type: ignore[no-untyped-def]
    settings = get_settings()
    if settings.trust_proxy:
        # The proxy appends the address it saw. Earlier entries come from the client and can be forged.
        forwarded = request.headers.getlist("x-forwarded-for")
        if forwarded:
            return forwarded[-1].split(",")[-1].strip() or "unknown"
    if request.client and request.client.host:
        return request.client.host
    return "unknown"
