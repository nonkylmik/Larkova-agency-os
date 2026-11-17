import os
import platform
import re
import sys
import sysconfig
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

TEST_DB_PASSWORD = "unit-test-password-not-a-secret"

# --- Runtime evidence (P1/P2) -------------------------------------------------------------
# Recorded from the pytest process itself, so it describes the interpreter that actually runs
# the tests (not a separate shell command). With LARKOVA_EXPECTED_PYTHON set (CI sets it from
# its matrix), the session stops before any test runs unless the runtime matches exactly.

EXPECTED_PYTHON_ENV = "LARKOVA_EXPECTED_PYTHON"
PROJECT_ROOT = Path(__file__).resolve().parent.parent  # apps/api (/app in the container)
_EXACT_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _read_pyvenv_cfg(prefix: str) -> dict[str, str] | None:
    path = Path(prefix) / "pyvenv.cfg"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    values: dict[str, str] = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    return values


def runtime_facts() -> dict[str, Any]:
    """Facts about the interpreter running this process."""
    gil_check = getattr(sys, "_is_gil_enabled", None)
    return {
        "implementation": platform.python_implementation(),
        "version_info": tuple(sys.version_info[:3]),
        "version": " ".join(sys.version.split()),
        "executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "py_gil_disabled": sysconfig.get_config_var("Py_GIL_DISABLED"),
        "gil_enabled": gil_check() if gil_check is not None else None,
        "pyvenv_cfg": _read_pyvenv_cfg(sys.prefix),
    }


def runtime_header(facts: Mapping[str, Any]) -> str:
    gil = facts["gil_enabled"]
    if gil is None and tuple(facts["version_info"]) < (3, 13):
        gil = "n/a (<3.13)"
    cfg = facts["pyvenv_cfg"] or {}
    return (
        f"runtime: {facts['implementation']} {facts['version']} | "
        f"executable={facts['executable']} | prefix={facts['prefix']} | "
        f"base_prefix={facts['base_prefix']} | Py_GIL_DISABLED={facts['py_gil_disabled']} | "
        f"gil_enabled={gil} | pyvenv.cfg home={cfg.get('home')} "
        f"version_info={cfg.get('version_info', cfg.get('version'))}"
    )


def runtime_problems(
    expected: str,
    facts: Mapping[str, Any],
    *,
    project_root: Path,
    uv_project_environment: str | None,
) -> list[str]:
    """Every reason the runtime does not match ``expected``; empty means it matches."""
    match = _EXACT_VERSION.match(expected)
    if match is None:
        return [f"{EXPECTED_PYTHON_ENV}={expected!r} is not an exact X.Y.Z version"]
    want = tuple(int(part) for part in match.groups())
    problems: list[str] = []

    if facts["implementation"] != "CPython":
        problems.append(f"implementation is {facts['implementation']}, not CPython")
    if tuple(facts["version_info"]) != want:
        found = ".".join(map(str, facts["version_info"]))
        problems.append(f"version is {found}, expected {expected}")
    if facts["py_gil_disabled"] not in (0, None):
        problems.append(f"Py_GIL_DISABLED is {facts['py_gil_disabled']!r} (free-threaded build)")
    if tuple(facts["version_info"]) >= (3, 13) and facts["gil_enabled"] is not True:
        problems.append(f"sys._is_gil_enabled() is {facts['gil_enabled']!r}, not True")

    prefix = Path(facts["prefix"]).resolve()
    if prefix == Path(facts["base_prefix"]).resolve():
        problems.append(f"not running in a virtual environment (sys.prefix={facts['prefix']})")
    venv = (
        Path(uv_project_environment) if uv_project_environment else project_root / ".venv"
    ).resolve()
    if prefix != venv:
        problems.append(f"sys.prefix is {prefix}, not the uv project environment {venv}")

    cfg = facts["pyvenv_cfg"]
    if cfg is None:
        problems.append("pyvenv.cfg not found in sys.prefix")
    else:
        recorded = cfg.get("version_info", cfg.get("version", ""))
        if tuple(recorded.split(".")[:3]) != tuple(str(part) for part in want):
            problems.append(f"pyvenv.cfg records version {recorded!r}, expected {expected}")
    return problems


def check_expected_runtime(
    environ: Mapping[str, str], facts: Mapping[str, Any], *, project_root: Path
) -> None:
    """Raise ``pytest.UsageError`` if an expected runtime is set and not matched."""
    expected = environ.get(EXPECTED_PYTHON_ENV)
    if not expected:
        return
    problems = runtime_problems(
        expected,
        facts,
        project_root=project_root,
        uv_project_environment=environ.get("UV_PROJECT_ENVIRONMENT"),
    )
    if problems:
        raise pytest.UsageError("unexpected Python runtime: " + "; ".join(problems))


def pytest_report_header() -> str:
    return runtime_header(runtime_facts())


def pytest_sessionstart(session: pytest.Session) -> None:
    check_expected_runtime(os.environ, runtime_facts(), project_root=PROJECT_ROOT)


# --- Fixtures -----------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    """Settings for unit tests. Nothing is read from the environment or `.env`."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="test",
        postgres_app_password=TEST_DB_PASSWORD,
        postgres_host="db.internal.example",
        redis_url="redis://cache.internal.example:6379/0",
        readiness_timeout_seconds=0.5,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
