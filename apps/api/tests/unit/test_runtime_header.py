"""The runtime evidence hook in tests/conftest.py (P1/P2).

The checks are pure functions over a facts mapping, so every failure case is exercised
without needing a different interpreter. The last tests run them against the real one.
"""

import sys
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import (
    check_expected_runtime,
    runtime_facts,
    runtime_header,
    runtime_problems,
)

ROOT = Path("/work/apps/api")
VENV = ROOT / ".venv"


def _facts(**overrides: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "implementation": "CPython",
        "version_info": (3, 13, 15),
        "version": "3.13.15 (main) [GCC]",
        "executable": str(VENV / "bin" / "python"),
        "prefix": str(VENV),
        "base_prefix": "/uv/python/cpython-3.13.15-linux-x86_64-gnu",
        "py_gil_disabled": 0,
        "gil_enabled": True,
        "pyvenv_cfg": {
            "home": "/uv/python/cpython-3.13.15-linux-x86_64-gnu/bin",
            "version_info": "3.13.15",
        },
    }
    facts.update(overrides)
    return facts


def _problems(expected: str = "3.13.15", uv_env: str | None = None, **overrides: Any) -> list[str]:
    return runtime_problems(
        expected, _facts(**overrides), project_root=ROOT, uv_project_environment=uv_env
    )


def test_matching_runtime_has_no_problems() -> None:
    assert _problems() == []


def test_matching_runtime_in_named_uv_project_environment() -> None:
    assert _problems(uv_env="/opt/venv", prefix="/opt/venv") == []


@pytest.mark.parametrize("value", [1, "1", True])
def test_unsupported_py_gil_disabled_value_is_rejected(value: object) -> None:
    problems = _problems(py_gil_disabled=value)
    assert any("Py_GIL_DISABLED" in p for p in problems), problems


def test_py_gil_disabled_none_is_accepted() -> None:
    assert _problems(py_gil_disabled=None) == []


def test_pyvenv_cfg_version_mismatch_is_rejected() -> None:
    problems = _problems(pyvenv_cfg={"home": "/x", "version_info": "3.13.14"})
    assert problems == ["pyvenv.cfg records version '3.13.14', expected 3.13.15"]


def test_missing_pyvenv_cfg_is_rejected() -> None:
    assert _problems(pyvenv_cfg=None) == ["pyvenv.cfg not found in sys.prefix"]


def test_uv_project_environment_mismatch_is_rejected() -> None:
    problems = _problems(uv_env="/opt/venv")  # but sys.prefix is <root>/.venv
    assert len(problems) == 1
    assert "not the uv project environment" in problems[0]


def test_default_project_venv_mismatch_is_rejected() -> None:
    other = "/somewhere/else/.venv"
    problems = _problems(prefix=other, executable=f"{other}/bin/python")
    assert len(problems) == 1
    assert "not the uv project environment" in problems[0]


def test_not_a_virtual_environment_is_rejected() -> None:
    problems = _problems(base_prefix=str(VENV))
    assert any("not running in a virtual environment" in p for p in problems), problems


def test_wrong_version_is_rejected() -> None:
    assert _problems(expected="3.13.18") == [
        "version is 3.13.15, expected 3.13.18",
        "pyvenv.cfg records version '3.13.15', expected 3.13.18",
    ]


def test_other_implementation_is_rejected() -> None:
    assert _problems(implementation="PyPy") == ["implementation is PyPy, not CPython"]


@pytest.mark.parametrize("gil", [False, None])
def test_python_313_requires_an_enabled_gil(gil: object) -> None:
    problems = _problems(gil_enabled=gil)
    assert problems == [f"sys._is_gil_enabled() is {gil!r}, not True"]


def test_python_312_does_not_require_is_gil_enabled() -> None:
    problems = _problems(
        expected="3.12.14",
        version_info=(3, 12, 14),
        gil_enabled=None,  # the API does not exist before 3.13
        py_gil_disabled=None,
        pyvenv_cfg={"home": "/x", "version_info": "3.12.14"},
    )
    assert problems == []


@pytest.mark.parametrize("expected", ["3.13", "3.13.15t", "latest", " 3.13.15"])
def test_expected_version_must_be_exact(expected: str) -> None:
    assert _problems(expected=expected) == [
        f"LARKOVA_EXPECTED_PYTHON={expected!r} is not an exact X.Y.Z version"
    ]


def test_session_check_raises_usage_error_on_mismatch() -> None:
    with pytest.raises(pytest.UsageError, match="Py_GIL_DISABLED is 1"):
        check_expected_runtime(
            {"LARKOVA_EXPECTED_PYTHON": "3.13.15"},
            _facts(py_gil_disabled=1),
            project_root=ROOT,
        )


def test_session_check_uses_uv_project_environment_from_environ() -> None:
    with pytest.raises(pytest.UsageError, match="not the uv project environment"):
        check_expected_runtime(
            {"LARKOVA_EXPECTED_PYTHON": "3.13.15", "UV_PROJECT_ENVIRONMENT": "/opt/venv"},
            _facts(),
            project_root=ROOT,
        )


def test_session_check_is_a_no_op_without_expected_version() -> None:
    check_expected_runtime({}, _facts(implementation="PyPy"), project_root=ROOT)


def test_header_reports_every_field() -> None:
    header = runtime_header(_facts())
    for part in (
        "CPython 3.13.15",
        "executable=",
        "prefix=",
        "base_prefix=",
        "Py_GIL_DISABLED=0",
        "gil_enabled=True",
        "version_info=3.13.15",
    ):
        assert part in header


def test_header_marks_gil_check_not_applicable_before_313() -> None:
    header = runtime_header(_facts(version_info=(3, 12, 16), gil_enabled=None))
    assert "gil_enabled=n/a (<3.13)" in header


def test_real_interpreter_facts() -> None:
    facts = runtime_facts()
    assert facts["version_info"] == tuple(sys.version_info[:3])
    assert facts["executable"] == sys.executable
    assert facts["prefix"] == sys.prefix


def test_real_interpreter_matches_itself() -> None:
    """The running interpreter passes the check against its own version and environment."""
    facts = runtime_facts()
    expected = ".".join(map(str, sys.version_info[:3]))
    problems = runtime_problems(
        expected, facts, project_root=ROOT, uv_project_environment=sys.prefix
    )
    assert problems == []
