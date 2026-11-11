"""ADR-005 deny-by-default: every route requires authentication unless explicitly public."""

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts

from app.modules.auth.dependencies import get_auth

PUBLIC_ROUTES = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/health/ready"),
    ("GET", "/api/v1/system/info"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/setup"),
}


def _requires_auth(dependant: Dependant) -> bool:
    return dependant.call is get_auth or any(_requires_auth(d) for d in dependant.dependencies)


def _routes(app: FastAPI) -> list[tuple[str, str, Dependant]]:
    """Every (method, full path, dependant) of the API.

    FastAPI 0.16x keeps included routers nested, so ``app.routes`` alone would miss
    them; ``iter_route_contexts`` resolves the effective routes with full prefixes.
    """
    found = [
        (method, context.path, context.route.dependant)
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute)
        for method in context.methods or ()
    ]
    # Guard against a vacuous pass if route discovery ever breaks again.
    assert len(found) >= 20, f"route discovery found only {len(found)} routes"
    return found


def test_every_non_public_route_requires_authentication(app: FastAPI) -> None:
    unprotected = [
        f"{method} {path}"
        for method, path, dependant in _routes(app)
        if (method, path) not in PUBLIC_ROUTES and not _requires_auth(dependant)
    ]
    assert unprotected == []


def test_public_allow_list_is_exact(app: FastAPI) -> None:
    """The allow-list must not drift: every entry exists and none of them needs auth."""
    existing = {(method, path) for method, path, _ in _routes(app)}
    assert existing >= PUBLIC_ROUTES
    for method, path, dependant in _routes(app):
        if (method, path) in PUBLIC_ROUTES:
            assert not _requires_auth(dependant), f"{method} {path}"


def test_every_client_scoped_route_goes_through_a_client_gate(app: FastAPI) -> None:
    """Routes with {client_id} must use client_context or client_access_management."""

    def gate_names(dependant: Dependant) -> set[str]:
        names = {getattr(dependant.call, "__name__", "")}
        for sub in dependant.dependencies:
            names |= gate_names(sub)
        return names

    ungated = [
        f"{method} {path}"
        for method, path, dependant in _routes(app)
        if "{client_id}" in path
        and not any(name.startswith("client_") for name in gate_names(dependant))
    ]
    assert ungated == []


def test_every_route_declares_a_response_model_or_no_content(app: FastAPI) -> None:
    """ADR-007: no undocumented response shapes in the contract."""
    missing = [
        f"{context.path} {sorted(context.methods or ())}"
        for context in iter_route_contexts(app.routes)
        if isinstance(context.route, APIRoute)
        and context.route.response_model is None
        and context.route.status_code != 204
    ]
    assert missing == []


def test_operation_ids_are_unique_and_stable(app: FastAPI) -> None:
    operation_ids = [
        operation["operationId"]
        for path in app.openapi()["paths"].values()
        for operation in path.values()
    ]
    assert len(operation_ids) == len(set(operation_ids))
    assert "auth_login" in operation_ids and "clients_list_clients" in operation_ids


def test_openapi_contract_is_up_to_date() -> None:
    from app.openapi import DEFAULT_OUTPUT, render

    if DEFAULT_OUTPUT is None or not DEFAULT_OUTPUT.parent.parent.is_dir():
        # Running outside the repository layout (e.g. a container that mounts only apps/api).
        # CI runs `python -m app.openapi --check` as a dedicated step.
        pytest.skip("repository docs/ directory not available")
    assert DEFAULT_OUTPUT.exists(), "run `python -m app.openapi`"
    assert DEFAULT_OUTPUT.read_text(encoding="utf-8") == render(), "run `python -m app.openapi`"
