"""ADR-006 #15: the security context is only ever set transaction-locally."""

import ast
import re
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2] / "app"

FORBIDDEN = [
    # set_config(name, value, false) -> session-level, survives into pooled reuse
    re.compile(r"set_config\([^)]*,\s*false\s*\)", re.IGNORECASE),
    # SET app.x / SET SESSION app.x (SET LOCAL is the only allowed form)
    re.compile(r"\bSET\s+(SESSION\s+)?app\.", re.IGNORECASE),
]


def _code_strings(source: str) -> list[str]:
    """Every string literal in the module except docstrings (which may describe the rule)."""
    tree = ast.parse(source)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _violations(source: str) -> list[str]:
    return [
        match.group(0)
        for literal in _code_strings(source)
        for pattern in FORBIDDEN
        for match in pattern.finditer(literal)
    ]


def test_no_session_level_security_context_in_application_code() -> None:
    offenders = [
        f"{path.relative_to(APP_DIR)}: {violation}"
        for path in APP_DIR.rglob("*.py")
        for violation in _violations(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_scanner_detects_violations() -> None:
    """The scanner itself must catch the forbidden forms (guards against a vacuous pass)."""
    bad = "x = \"SELECT set_config('app.client_id', :c, false)\"\ny = 'SET app.client_id = 1'\n"
    assert len(_violations(bad)) == 2
    documented = '"""Never use SET app.client_id or set_config(..., false)."""\n'
    assert _violations(documented) == []


def test_context_is_applied_transaction_locally() -> None:
    source = (APP_DIR / "database" / "context.py").read_text(encoding="utf-8")
    calls = re.findall(r"set_config\('app\.\w+', :\w+, (\w+)\)", source)
    assert calls and set(calls) == {"true"}
