"""Background worker (separate process, same codebase): Dramatiq on Redis (ADR-008).

Status: Stage 1b provides only the broker factory (``app.workers.broker``). No worker
process, entrypoint, production actors or task execution exist yet.
"""
