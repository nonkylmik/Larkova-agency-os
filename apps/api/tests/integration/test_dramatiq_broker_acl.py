"""Integration tests: the real Dramatiq 2.2.1 lifecycle under the `broker` ACL user (C2).

Runs against the live ACL Redis (``infrastructure/docker/redis``) with the broker built by
``app.workers.broker.create_task_broker``. A successful lifecycle is itself key evidence:
the ACL refuses any key outside ``larkova-tasks`` / ``larkova-tasks:*``, so every key
Dramatiq touched matched those patterns.

All actors here are test-only harness actors (S1-D4), declared with an explicit broker and
a fresh queue per test; nothing is registered with Dramatiq's global broker. Completion is
observed through in-memory markers, never ``broker.join()``: its queue-size helper needs
HLEN/SCARD, which `broker` is deliberately not granted. Clean-up uses ``broker.flush()``
(Redis DEL), the only reason DEL is granted today besides planned Stage 5 clean-up.
"""

import threading
import time
import uuid
from collections.abc import Callable, Iterator

import dramatiq
import dramatiq.broker
import pytest
from dramatiq import Worker
from dramatiq.brokers.redis import RedisBroker
from redis import Redis
from redis.exceptions import NoPermissionError, ResponseError

from app.core.config import Settings
from app.workers.broker import TASK_BROKER_NAMESPACE, create_task_broker

_WAIT_SECONDS = 10.0


def _wait_for(condition: Callable[[], bool], timeout: float = _WAIT_SECONDS) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


@pytest.fixture
def broker_settings(live_settings: Settings) -> Settings:
    if live_settings.task_broker_password_file is None:
        pytest.fail("integration tests need TASK_BROKER_PASSWORD_FILE (see secrets/README.md)")
    return live_settings


@pytest.fixture
def queue() -> str:
    return f"c2-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def broker(broker_settings: Settings, queue: str) -> Iterator[RedisBroker]:
    global_before = dramatiq.broker.global_broker
    task_broker = create_task_broker(broker_settings)
    assert task_broker.client.execute_command("ACL", "WHOAMI") == b"broker"
    try:
        yield task_broker
    finally:
        task_broker.flush(queue)  # test clean-up: DEL of this test's queue keys only
        task_broker.close()
        task_broker.client.close()
        assert dramatiq.broker.global_broker is global_before, "a global broker was created"


def _msgs_key(queue: str, suffix: str = "") -> str:
    return f"{TASK_BROKER_NAMESPACE}:{queue}{suffix}.msgs"


def _start_worker(broker: RedisBroker) -> Worker:
    worker = Worker(broker, worker_threads=1, worker_timeout=50)
    worker.start()
    return worker


# --- Positive lifecycle ------------------------------------------------------------------


def test_enqueue_fetch_process_and_ack(broker: RedisBroker, queue: str) -> None:
    done: list[int] = []

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-ok")
    def ok(n: int) -> None:
        done.append(n)

    messages = [ok.send(n) for n in range(3)]
    for message in messages:  # enqueued and waiting
        assert broker.client.hexists(_msgs_key(queue), message.options["redis_message_id"])

    worker = _start_worker(broker)
    try:
        assert _wait_for(lambda: sorted(done) == [0, 1, 2]), done
        # Acknowledged: the message bodies are removed once processed.
        assert _wait_for(
            lambda: (
                not any(
                    broker.client.hexists(_msgs_key(queue), m.options["redis_message_id"])
                    for m in messages
                )
            )
        )
    finally:
        worker.stop()


def test_failure_is_nacked_into_the_dead_letter_queue_without_retries(
    broker: RedisBroker, queue: str
) -> None:
    attempts: list[int] = []

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-boom")
    def boom() -> None:
        attempts.append(1)
        raise RuntimeError("expected test failure")

    message = boom.send()
    message_id = message.options["redis_message_id"]
    worker = _start_worker(broker)
    try:
        assert _wait_for(lambda: broker.client.hexists(_msgs_key(queue, ".XQ"), message_id))
        assert not broker.client.hexists(_msgs_key(queue), message_id)
        time.sleep(0.3)
        assert attempts == [1], "Dramatiq must not retry (max_retries=0; D3)"
    finally:
        worker.stop()


def test_delayed_delivery(broker: RedisBroker, queue: str) -> None:
    done: list[float] = []

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-later")
    def later() -> None:
        done.append(time.monotonic())

    sent_at = time.monotonic()
    message = later.send_with_options(delay=600)
    # Held in the delay queue first.
    assert broker.client.hexists(_msgs_key(queue, ".DQ"), message.options["redis_message_id"])
    worker = _start_worker(broker)
    try:
        assert _wait_for(lambda: len(done) == 1), done
        assert done[0] - sent_at >= 0.55
    finally:
        worker.stop()


def test_prefetched_messages_are_requeued_when_the_worker_stops(
    broker: RedisBroker, queue: str
) -> None:
    started: list[int] = []
    release = threading.Event()

    @dramatiq.actor(broker=broker, queue_name=queue, actor_name=f"{queue}-slow")
    def slow(n: int) -> None:
        started.append(n)
        release.wait(5)

    messages = [slow.send(n) for n in range(4)]
    worker = _start_worker(broker)
    assert _wait_for(lambda: started == [0])
    time.sleep(0.5)  # let the consumer prefetch the next message
    threading.Timer(0.5, release.set).start()
    worker.stop(timeout=10_000)
    assert started == [0]

    # Every unprocessed message is back in the queue's message hash (requeue: SREM, HEXISTS,
    # RPUSH) and a new worker processes all of them.
    remaining = [m.options["redis_message_id"] for m in messages[1:]]
    assert all(broker.client.hexists(_msgs_key(queue), mid) for mid in remaining)
    worker = _start_worker(broker)
    try:
        assert _wait_for(lambda: sorted(started) == [0, 1, 2, 3]), started
    finally:
        worker.stop()


# --- Negative: the ACL bounds what Dramatiq can do --------------------------------------


def _client(settings: Settings, username: str, password: str, db: int) -> Redis:
    return Redis(
        host=settings.task_broker_host,
        port=settings.task_broker_port,
        db=db,
        username=username,
        password=password,
        driver_info=None,
        socket_timeout=5,
    )


def _message(queue: str) -> dramatiq.Message:  # type: ignore[type-arg]
    return dramatiq.Message(queue_name=queue, actor_name="x", args=(), kwargs={}, options={})


def test_other_namespaces_are_refused(broker_settings: Settings, queue: str) -> None:
    username, password = broker_settings.task_broker_credentials()
    client = _client(broker_settings, username, password.get_secret_value(), 1)
    try:
        for namespace in ("larkova", "dramatiq", "larkova-tasksx"):
            foreign = RedisBroker(client=client, namespace=namespace, maintenance_chance=0)
            with pytest.raises(NoPermissionError):
                foreign.enqueue(_message(queue))
    finally:
        client.close()


def test_maintenance_cannot_run_even_if_enabled(broker_settings: Settings, queue: str) -> None:
    """S1-D13: maintenance (KEYS-based dead-worker scan) is refused by the ACL itself."""
    username, password = broker_settings.task_broker_credentials()
    client = _client(broker_settings, username, password.get_secret_value(), 1)
    try:
        always = RedisBroker(
            client=client, namespace=TASK_BROKER_NAMESPACE, maintenance_chance=1_000_000
        )
        with pytest.raises(ResponseError, match=r"(?i)no permissions.*zrangebyscore"):
            always.enqueue(_message(queue))
    finally:
        client.close()


def test_ratelimit_user_cannot_run_the_broker(broker_settings: Settings, queue: str) -> None:
    credentials = broker_settings.redis_credentials()
    assert credentials is not None
    for db in (0, 1):  # db 1: SELECT refused; db 0: EVALSHA refused
        client = _client(broker_settings, credentials[0], credentials[1].get_secret_value(), db)
        try:
            impostor = RedisBroker(
                client=client, namespace=TASK_BROKER_NAMESPACE, maintenance_chance=0
            )
            with pytest.raises(NoPermissionError):
                impostor.enqueue(_message(queue))
        finally:
            client.close()


def test_queue_size_helper_is_not_granted(broker: RedisBroker, queue: str) -> None:
    """join()/qsize need HLEN/SCARD, which C2 showed the runtime never uses."""
    with pytest.raises(ResponseError, match=r"(?i)no permissions.*'(hlen|scard)'"):
        broker.join(queue, timeout=1000)
