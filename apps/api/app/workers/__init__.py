"""Background worker (separate process, same codebase): Dramatiq on Redis (ADR-008).

Status: Stage 1c provides the broker factory (``app.workers.broker``) and the worker's
database runtime (``app.workers.database``, ``app.workers.runtime``), exercised only by
test-only actors. No worker process, entrypoint, production actors or task execution exist
yet.
"""
