"""Unit tests: execution identity rules (ADR-003) and Origin validation (ADR-004)."""

import asyncio
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.identity import ExecutionContext, MissingExecutionContextError, Principal
from app.core.origin import _origin_of
from app.database.context import describe, run_in_context
from app.modules.auth.permissions import (
    ASSIGNABLE_ORG_ROLES,
    CLIENT_ROLE_PERMISSIONS,
    ORG_ROLE_PERMISSIONS,
    Permission,
)

USER = uuid.uuid4()
ORG = uuid.uuid4()


def test_principal_requires_explicit_id() -> None:
    with pytest.raises(MissingExecutionContextError):
        Principal(kind="system", id="", organization_id=None)


def test_agent_principal_must_act_on_behalf_of_a_user() -> None:
    with pytest.raises(MissingExecutionContextError):
        Principal(kind="agent", id="run-1", organization_id=ORG)


def test_user_principal_cannot_claim_delegation() -> None:
    with pytest.raises(ValueError):
        Principal(kind="user", id=str(USER), organization_id=ORG, on_behalf_of_user_id=uuid.uuid4())


def test_acting_user_is_the_delegator_for_system_principals() -> None:
    assert Principal.user(USER, ORG).acting_user_id == USER
    assert Principal.system("job", ORG).acting_user_id is None
    assert Principal.system("job", ORG, on_behalf_of_user_id=USER).acting_user_id == USER


def test_missing_context_maps_to_empty_database_settings() -> None:
    assert describe(None) == {
        "organization_id": "",
        "client_id": "",
        "principal_kind": "",
        "acting_user_id": "",
    }
    context = ExecutionContext(Principal.user(USER, ORG)).with_client(uuid.UUID(int=7))
    assert describe(context)["client_id"] == str(uuid.UUID(int=7))


def test_run_in_context_rejects_missing_principal_before_any_sql() -> None:
    """ADR-006 test #18: no session is even opened without an explicit context."""

    def factory_that_must_not_be_called() -> None:
        raise AssertionError("a database session was opened without a context")

    async def work(_session: object) -> None:
        raise AssertionError("work ran without a context")

    with pytest.raises(MissingExecutionContextError):
        asyncio.run(run_in_context(factory_that_must_not_be_called, None, work))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:5173/login?x=1", "http://127.0.0.1:5173"),
        ("HTTPS://App.Example.com/path", "https://app.example.com"),
        ("not a url", None),
        ("/relative", None),
    ],
)
def test_origin_extraction(url: str, expected: str | None) -> None:
    assert _origin_of(url) == expected


def test_unsafe_requests_need_an_allowed_origin(app: FastAPI) -> None:
    client = TestClient(app)  # no lifespan needed: rejected before routing
    allowed = {"Origin": "http://127.0.0.1:5173"}

    assert client.post("/api/v1/health").json()["error"]["code"] == "origin_required"
    assert client.post("/api/v1/health", headers={"Origin": "null"}).status_code == 403
    assert (
        client.post("/api/v1/health", headers={"Origin": "https://evil.example"}).status_code == 403
    )
    assert client.post("/api/v1/health", headers=allowed).status_code == 405  # passed the check
    assert client.get("/api/v1/health").status_code == 200  # safe methods unaffected


def test_role_policy_invariants() -> None:
    """Privilege escalation guard rails encoded in the policy itself."""
    assert (
        ORG_ROLE_PERMISSIONS["member"]
        < ORG_ROLE_PERMISSIONS["admin"]
        < ORG_ROLE_PERMISSIONS["owner"]
    )
    assert Permission.OWNERS_MANAGE not in ORG_ROLE_PERMISSIONS["admin"]
    assert "owner" not in ASSIGNABLE_ORG_ROLES["admin"]
    assert ASSIGNABLE_ORG_ROLES["member"] == frozenset()
    viewer, editor, manager = (
        CLIENT_ROLE_PERMISSIONS[r] for r in ("client_viewer", "client_editor", "client_manager")
    )
    assert viewer < editor < manager
