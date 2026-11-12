"""Integration tests: Redis access-control users (ADR-008 D13, C2 for Stage 1a).

Runs against the real Redis started by ``infrastructure/docker/redis/start-redis.sh``
(Compose locally, the dedicated CI step in CI). Every negative test opens a fresh
connection and first confirms its identity with ``ACL WHOAMI``, so a denial is never
attributed to the wrong user.

These tests cover the ACL users themselves and the real M1 rate limiter. The Dramatiq
broker lifecycle under the ``broker`` user is proven when Dramatiq is added (C2, later
Stage 1 commit); here ``broker`` is exercised with its granted commands directly.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from redis.asyncio import Redis
from redis.exceptions import AuthenticationError, NoPermissionError, ResponseError

from app.core.config import Settings
from app.core.redis import create_redis_client
from app.core.secrets import read_secret_file
from app.modules.auth.rate_limit import AttemptLimiter

# apps/api/tests/integration/<file> on the host; /app/tests/integration/<file> in a container.
_PARENTS = Path(__file__).resolve().parents
_REPO_ROOT = _PARENTS[4] if len(_PARENTS) > 4 else None
_BROKER_DB = 1  # ADR-008: the broker uses a separate logical database (organization only).


def _broker_password_file() -> Path:
    """Test-only lookup of the broker password file (the API never receives it, S1-D9)."""
    configured = os.environ.get("LARKOVA_TEST_REDIS_BROKER_PASSWORD_FILE")
    if configured:
        candidates = [Path(configured)]
    else:
        candidates = [Path("/run/secrets/redis_broker_password")]
        if _REPO_ROOT is not None:
            candidates.append(_REPO_ROOT / "secrets" / "redis_broker_password")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    pytest.fail(
        "Redis broker password file not found; set LARKOVA_TEST_REDIS_BROKER_PASSWORD_FILE "
        "(see secrets/README.md)"
    )


ConnectFn = Callable[..., Redis]


@pytest.fixture
def connect(live_settings: Settings) -> ConnectFn:
    """Factory for fresh, single-purpose connections to the live Redis."""
    url = urlsplit(live_settings.redis_url.get_secret_value())

    def _connect(username: str | None = None, password: str | None = None, db: int = 0) -> Redis:
        return Redis(
            host=url.hostname or "127.0.0.1",
            port=url.port or 6379,
            db=db,
            username=username,
            password=password,
            decode_responses=True,
            driver_info=None,
            socket_timeout=5,
        )

    return _connect


@pytest.fixture
def ratelimit_password(live_settings: Settings) -> str:
    credentials = live_settings.redis_credentials()
    assert credentials is not None, "integration tests need REDIS_USERNAME and its password file"
    assert credentials[0] == "ratelimit"
    return credentials[1].get_secret_value()


@pytest.fixture
def broker_password() -> str:
    return read_secret_file(_broker_password_file(), "broker password").get_secret_value()


@asynccontextmanager
async def _as(client: Redis, expected_user: str) -> AsyncIterator[Redis]:
    try:
        assert await client.execute_command("ACL", "WHOAMI") == expected_user
        yield client
    finally:
        await client.aclose()


# --- Authentication -----------------------------------------------------------------------


async def _raw_reply(live_settings: Settings, *command: str) -> str:
    """Send one command on a fresh, unauthenticated socket and return the raw first reply line.

    Plain RESP on purpose: redis-py opens every connection with HELLO, which an
    unauthenticated server refuses before the command under test would be sent.
    """
    url = urlsplit(live_settings.redis_url.get_secret_value())
    reader, writer = await asyncio.open_connection(url.hostname or "127.0.0.1", url.port or 6379)
    try:
        payload = f"*{len(command)}\r\n" + "".join(
            f"${len(part.encode())}\r\n{part}\r\n" for part in command
        )
        writer.write(payload.encode())
        await writer.drain()
        return (await asyncio.wait_for(reader.readline(), timeout=5)).decode().rstrip("\r\n")
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize(
    "command",
    [("PING",), ("MGET", "larkova:x"), ("ACL", "WHOAMI"), ("HELLO", "3")],
    ids=lambda command: " ".join(command),
)
async def test_unauthenticated_connection_gets_noauth(
    live_settings: Settings, command: tuple[str, ...]
) -> None:
    reply = await _raw_reply(live_settings, *command)
    # HELLO without AUTH is refused with its own wording; everything else gets NOAUTH.
    assert reply.startswith("-NOAUTH") or (
        command[0] == "HELLO" and "must be called with the client already authenticated" in reply
    ), reply


@pytest.mark.parametrize(
    "command",
    [
        ("AUTH", "default", ""),
        ("AUTH", "default", "not-the-password-0123456789abcdef"),
        ("AUTH", "not-the-password-0123456789abcdef"),  # single-argument AUTH = default user
        ("HELLO", "3", "AUTH", "default", "not-the-password-0123456789abcdef"),
    ],
    ids=["empty", "wrong", "legacy-form", "hello-auth"],
)
async def test_default_user_is_disabled(live_settings: Settings, command: tuple[str, ...]) -> None:
    assert (await _raw_reply(live_settings, *command)).startswith("-WRONGPASS")


async def test_wrong_and_crossed_passwords_are_rejected(
    connect: ConnectFn, ratelimit_password: str, broker_password: str
) -> None:
    for username, password in (
        ("ratelimit", "wrong-password-0123456789abcdef0123"),
        ("ratelimit", broker_password),
        ("broker", ratelimit_password),
    ):
        client = connect(username, password)
        try:
            with pytest.raises(AuthenticationError):
                await client.ping()
        finally:
            await client.aclose()


# --- ratelimit: the real M1 rate limiter -------------------------------------------------


async def test_api_client_authenticates_as_ratelimit(live_settings: Settings) -> None:
    async with _as(create_redis_client(live_settings), "ratelimit") as client:
        assert await client.ping() is True


async def test_real_rate_limiter_works_as_ratelimit(live_settings: Settings) -> None:
    settings = live_settings.model_copy(
        update={"login_max_failures_per_account": 2, "login_max_failures_per_ip": 3}
    )
    async with _as(create_redis_client(settings), "ratelimit") as client:
        limiter = AttemptLimiter(client, settings, "acltest")
        account, ip = "acl-account", "198.51.100.7"
        try:
            assert not await limiter.is_blocked(account, ip)
            await limiter.record_failure(account, ip)
            assert not await limiter.is_blocked(account, ip)
            await limiter.record_failure(account, ip)
            assert await limiter.is_blocked(account, ip)  # account limit reached
            await limiter.reset_account(account)
            assert not await limiter.is_blocked(account, ip)
            await limiter.record_failure(None, ip)
            assert await limiter.is_blocked(None, ip)  # IP limit reached
        finally:
            await client.delete(f"larkova:acltest:acct:{account}", f"larkova:acltest:ip:{ip}")


@pytest.mark.parametrize(
    "key", ["larkova-tasks", "larkova-tasks:tasks", "larkova-tasksx", "other:key", "larkova"]
)
async def test_ratelimit_cannot_touch_keys_outside_its_namespace(
    connect: ConnectFn, ratelimit_password: str, key: str
) -> None:
    async with _as(connect("ratelimit", ratelimit_password), "ratelimit") as client:
        with pytest.raises(NoPermissionError):
            await client.incrby(key, 1)
        with pytest.raises(NoPermissionError):
            await client.mget([key])
        with pytest.raises(NoPermissionError):
            await client.delete(key)


async def test_debug_is_refused_for_both_users(
    connect: ConnectFn, ratelimit_password: str, broker_password: str
) -> None:
    """DEBUG is refused twice over: Redis 8 disables it server-wide (enable-debug-command
    no), which is checked before ACLs, and neither user is granted it (template test)."""
    for user, password, db in (
        ("ratelimit", ratelimit_password, 0),
        ("broker", broker_password, _BROKER_DB),
    ):
        async with _as(connect(user, password, db=db), user) as client:
            with pytest.raises(ResponseError, match=r"DEBUG command not allowed|no permissions"):
                await client.execute_command("DEBUG", "SLEEP", "0")


# Commands outside both users' sets. SHUTDOWN ABORT is harmless even if a misconfiguration
# ever permitted it; the ACL check happens before execution.
_DENIED_FOR_BOTH = [
    ("FLUSHALL",),
    ("FLUSHDB",),
    ("CONFIG", "GET", "*"),
    ("KEYS", "*"),
    ("SCAN", "0"),
    ("ACL", "LIST"),
    ("ACL", "GETUSER", "ratelimit"),
    ("ACL", "SETUSER", "intruder"),
    ("SHUTDOWN", "ABORT"),
    ("MONITOR",),
    ("INFO",),
    ("DBSIZE",),
    ("RANDOMKEY",),
    ("CLIENT", "LIST"),
    ("CLIENT", "SETINFO", "LIB-NAME", "x"),
    ("SUBSCRIBE", "larkova"),
    ("PSUBSCRIBE", "*"),
    ("PUBLISH", "larkova", "x"),
    ("EVAL", "return 1", "0"),
    ("FUNCTION", "LIST"),
    ("MODULE", "LIST"),
    ("SWAPDB", "0", "1"),
]


@pytest.mark.parametrize(
    "command",
    [
        *_DENIED_FOR_BOTH,
        ("GET", "larkova:x"),
        ("SET", "larkova:x", "1"),
        ("INCR", "larkova:x"),
        ("SELECT", "1"),
        ("EVALSHA", "0" * 40, "0"),
        ("SCRIPT", "LOAD", "return 1"),
        ("HSET", "larkova:x", "f", "v"),
    ],
    ids=lambda command: " ".join(command[:2]),
)
async def test_ratelimit_denied_commands(
    connect: ConnectFn, ratelimit_password: str, command: tuple[str, ...]
) -> None:
    async with _as(connect("ratelimit", ratelimit_password), "ratelimit") as client:
        with pytest.raises(NoPermissionError):
            await client.execute_command(*command)


# --- broker ------------------------------------------------------------------------------


async def test_broker_granted_commands_work_in_its_namespace(
    connect: ConnectFn, broker_password: str
) -> None:
    async with _as(connect("broker", broker_password, db=_BROKER_DB), "broker") as client:
        q, msgs, acks, beats = (
            "larkova-tasks:acltest",
            "larkova-tasks:acltest.msgs",
            "larkova-tasks:__acks__.acltest",
            "larkova-tasks:__heartbeats__acltest",
        )
        try:
            assert await client.zadd(beats, {"worker": 1}) == 1
            assert await client.hset(msgs, "m1", "data") == 1
            assert await client.rpush(q, "m1") == 1
            assert await client.lpop(q) == "m1"
            assert await client.sadd(acks, "m1") == 1
            assert await client.hmget(msgs, ["m1"]) == ["data"]
            assert await client.hget(msgs, "m1") == "data"
            assert await client.hexists(msgs, "m1") is True
            assert await client.hlen(msgs) == 1
            assert await client.scard(acks) == 1
            assert await client.srem(acks, "m1") == 1
            assert await client.hdel(msgs, "m1") == 1
            # Scripts: KEYS[1] is the bare namespace, as Dramatiq passes it.
            script = client.register_script(
                "redis.call('hset', KEYS[1] .. ':acltest.msgs', 'm2', 'x') "
                "return redis.call('hlen', KEYS[1] .. ':acltest.msgs')"
            )
            assert await script(keys=["larkova-tasks"]) == 1
        finally:
            await client.delete(q, msgs, acks, beats)


@pytest.mark.parametrize("key", ["larkova:login:ip:x", "larkova", "larkova-tasksx", "other:key"])
async def test_broker_cannot_touch_keys_outside_its_namespace(
    connect: ConnectFn, broker_password: str, key: str
) -> None:
    async with _as(connect("broker", broker_password, db=_BROKER_DB), "broker") as client:
        with pytest.raises(NoPermissionError):
            await client.hset(key, "f", "v")
        with pytest.raises(NoPermissionError):
            await client.delete(key)


async def test_broker_scripts_cannot_reach_other_keys(
    connect: ConnectFn, broker_password: str
) -> None:
    async with _as(connect("broker", broker_password, db=_BROKER_DB), "broker") as client:
        declared_foreign = client.register_script("return 1")
        with pytest.raises(NoPermissionError):
            await declared_foreign(keys=["larkova:login:ip:x"])
        undeclared_foreign = client.register_script(
            "return redis.call('del', 'larkova:login:ip:x')"
        )
        with pytest.raises(ResponseError, match=r"(?i)no permissions"):
            await undeclared_foreign(keys=["larkova-tasks"])


@pytest.mark.parametrize(
    "command",
    [
        *_DENIED_FOR_BOTH,
        ("PING",),
        ("GET", "larkova-tasks:x"),
        ("SET", "larkova-tasks:x", "1"),
        ("INCRBY", "larkova-tasks:x", "1"),
        ("EXPIRE", "larkova-tasks:x", "10"),
        ("MGET", "larkova-tasks:x"),
        # Used only by Dramatiq maintenance, which is disabled (S1-D13).
        ("ZRANGEBYSCORE", "larkova-tasks:__heartbeats__", "0", "1"),
        ("ZREM", "larkova-tasks:__heartbeats__", "w"),
        ("SMEMBERS", "larkova-tasks:x"),
        ("SCRIPT", "FLUSH"),
        ("MULTI",),
    ],
    ids=lambda command: " ".join(command[:2]),
)
async def test_broker_denied_commands(
    connect: ConnectFn, broker_password: str, command: tuple[str, ...]
) -> None:
    async with _as(connect("broker", broker_password, db=_BROKER_DB), "broker") as client:
        with pytest.raises(NoPermissionError):
            await client.execute_command(*command)
