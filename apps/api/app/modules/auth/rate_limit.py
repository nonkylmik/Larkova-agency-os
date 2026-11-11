"""Redis-backed brute-force protection for login and setup (ADR-004).

Fails closed: if Redis cannot be reached, the protected operation is refused.
"""

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import AppError


class RateLimiterUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"

    def __init__(self) -> None:
        super().__init__("Sign-in is temporarily unavailable. Try again shortly.")


class AttemptLimiter:
    def __init__(self, redis: Redis, settings: Settings, scope: str) -> None:
        self._redis = redis
        self._scope = scope
        self._window = settings.login_failure_window_minutes * 60
        self._max_account = settings.login_max_failures_per_account
        self._max_ip = settings.login_max_failures_per_ip

    def _keys(self, account_key: str | None, ip: str | None) -> list[tuple[str, int]]:
        keys: list[tuple[str, int]] = []
        if account_key:
            keys.append((f"larkova:{self._scope}:acct:{account_key}", self._max_account))
        if ip:
            keys.append((f"larkova:{self._scope}:ip:{ip}", self._max_ip))
        return keys

    async def is_blocked(self, account_key: str | None, ip: str | None) -> bool:
        keys = self._keys(account_key, ip)
        if not keys:
            return False
        try:
            counts = await self._redis.mget([key for key, _ in keys])
        except RedisError as exc:
            raise RateLimiterUnavailableError() from exc
        return any(
            count is not None and int(count) >= limit
            for count, (_, limit) in zip(counts, keys, strict=True)
        )

    async def record_failure(self, account_key: str | None, ip: str | None) -> None:
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                for key, _ in self._keys(account_key, ip):
                    pipe.incr(key)
                    pipe.expire(key, self._window, nx=True)
                await pipe.execute()
        except RedisError as exc:
            raise RateLimiterUnavailableError() from exc

    async def reset_account(self, account_key: str) -> None:
        try:
            await self._redis.delete(f"larkova:{self._scope}:acct:{account_key}")
        except RedisError as exc:
            raise RateLimiterUnavailableError() from exc
