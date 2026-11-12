"""Redis client construction."""

from redis.asyncio import Redis

from app.core.config import Settings


def create_redis_client(settings: Settings) -> Redis:
    """Create a pooled async Redis client. No connection is opened until first use.

    When a Redis user is configured, the client authenticates as that user (ADR-008,
    D13) with the password read from its secret file. A missing or malformed secret
    file raises ``SecretFileError`` here, so the API fails closed at start-up.
    """
    credentials = settings.redis_credentials()
    username, password = (
        (credentials[0], credentials[1].get_secret_value()) if credentials else (None, None)
    )
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        username=username,
        password=password,
        socket_connect_timeout=settings.readiness_timeout_seconds,
        socket_timeout=settings.readiness_timeout_seconds,
        decode_responses=True,
        health_check_interval=30,
        # No CLIENT SETINFO on connect: the `ratelimit` ACL user is not granted it, and a
        # denied call on every connection would flood the Redis ACL log.
        driver_info=None,
    )
