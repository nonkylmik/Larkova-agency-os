"""Task broker construction (ADR-008: Dramatiq 2.2.1 on Redis).

``create_task_broker`` is the only way Larkova creates a Dramatiq broker. It:

- authenticates as the ``broker`` Redis ACL user, with the password read from its secret
  file only at this point (S1-D3, S1-D11); the API never calls it (S1-D9);
- uses the namespace ``larkova-tasks`` (S1-D1), the only one the ACL allows;
- disables Dramatiq's probabilistic maintenance (``maintenance_chance=0``, S1-D13), whose
  dead-worker scan uses ``KEYS``; recovery belongs to PostgreSQL (ADR-009);
- declares its middleware explicitly (``task_broker_middleware``): ``Retries(max_retries=0)``,
  because retries are owned by the database (D3); ``TimeLimit``, a best-effort backstop
  (Stage 1d, C1: it interrupts the worker thread but cannot guarantee that async work
  stops, so correctness never depends on it, ADR-009 §7); and ``AsyncIO``, which runs
  async actors on one event-loop thread per worker process (Stage 1c). Shutdown handling
  is added with the Stage 1 commit that proves it (C3);
- refuses any message encoder other than JSON (never pickle);
- never calls ``dramatiq.get_broker`` or ``dramatiq.set_broker``: Dramatiq's implicit global
  broker would be an unauthenticated connection with defaults.

Status: Stage 1d. No production actors, worker process or task execution exist yet.
"""

import dramatiq
from dramatiq.brokers.redis import RedisBroker
from dramatiq.encoder import JSONEncoder
from dramatiq.middleware import AsyncIO, Middleware, Retries, TimeLimit
from redis import Redis

from app.core.config import DEFAULT_TASK_HARD_TIME_LIMIT_SECONDS, Settings

TASK_BROKER_NAMESPACE = "larkova-tasks"
# Bounded network waits; every broker operation is a single short Lua script call.
_SOCKET_TIMEOUT_SECONDS = 5.0
# How often TimeLimit's watchdog checks deadlines (Dramatiq's default).
_TIME_LIMIT_INTERVAL_MS = 1000


class UnsafeEncoderError(RuntimeError):
    """Dramatiq's global message encoder is not the JSON encoder."""


def task_broker_middleware(
    hard_time_limit_ms: int = DEFAULT_TASK_HARD_TIME_LIMIT_SECONDS * 1000,
) -> list[Middleware]:
    """The middleware stack of every Larkova broker, in order. Fresh instances per call.

    ``hard_time_limit_ms`` is Dramatiq's ``TimeLimit`` in milliseconds
    (``Settings.task_hard_time_limit_ms``). Its watchdog thread starts only on
    ``after_process_boot``, which Dramatiq's process launcher emits.

    Tests build a ``StubBroker`` from the same list, so both brokers behave alike (C5).
    The worker's database middleware is inserted after ``AsyncIO`` by
    ``app.workers.runtime.install_worker_database``.
    """
    if isinstance(hard_time_limit_ms, bool) or hard_time_limit_ms <= 0:
        raise ValueError("hard_time_limit_ms must be a positive number of milliseconds")
    return [
        Retries(max_retries=0),
        TimeLimit(time_limit=hard_time_limit_ms, interval=_TIME_LIMIT_INTERVAL_MS),
        AsyncIO(),
    ]


def create_task_broker(settings: Settings) -> RedisBroker:
    """Create the task broker. Reads the broker password file; fails closed."""
    if type(dramatiq.get_encoder()) is not JSONEncoder:
        raise UnsafeEncoderError("Task messages must use Dramatiq's JSON encoder")
    username, password = settings.task_broker_credentials()
    client = Redis(
        host=settings.task_broker_host,
        port=settings.task_broker_port,
        db=settings.task_broker_db,
        username=username,
        password=password.get_secret_value(),
        socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=_SOCKET_TIMEOUT_SECONDS,
        # No CLIENT SETINFO and no PING health checks: `broker` is granted neither.
        driver_info=None,
        health_check_interval=0,
    )
    return RedisBroker(
        client=client,
        namespace=TASK_BROKER_NAMESPACE,
        maintenance_chance=0,
        middleware=task_broker_middleware(settings.task_hard_time_limit_ms),
    )
