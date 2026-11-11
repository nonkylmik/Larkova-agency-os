"""ADR-005 deny-by-default: every route requires authentication unless explicitly public."""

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
