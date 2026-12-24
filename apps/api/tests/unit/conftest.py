"""Unit tests are hermetic: no process environment leaks into Settings.

CI jobs and containers export database and session variables; without this, a unit test
asserting e.g. "the migrator password is required" would silently read the real one.
"""

import os

import pytest

_PREFIXES = (
    "POSTGRES_",
    "REDIS_",
    "TASK_",
    "WORKER_",
    "APP_",
    "SESSION_",
    "LOGIN_",
    "LOG_",
    "CORS_",
    "READINESS_",
)


@pytest.fixture(autouse=True)
def _hermetic_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith(_PREFIXES):
            monkeypatch.delenv(name, raising=False)
