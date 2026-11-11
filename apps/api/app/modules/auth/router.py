"""Authentication endpoints (ADR-004)."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.modules.auth import service
from app.modules.auth.dependencies import AuthContext, get_auth, get_auth_deps
from app.modules.auth.schemas import (
    LoginRequest,
    PasswordChangeRequest,
    SessionResponse,
    SetupRequest,
)
from app.modules.auth.service import AuthDeps, session_response
from app.modules.auth.sessions import clear_session_cookie

router = APIRouter(prefix="/auth", tags=["auth"])

Deps = Annotated[AuthDeps, Depends(get_auth_deps)]
Auth = Annotated[AuthContext, Depends(get_auth)]


@router.post("/login", response_model=SessionResponse, summary="Sign in with email and password")
async def login(body: LoginRequest, deps: Deps) -> SessionResponse:
    return await service.login(deps, body)


@router.post(
    "/setup", response_model=SessionResponse, summary="Set the initial password from a setup link"
)
async def setup(body: SetupRequest, deps: Deps) -> SessionResponse:
    return await service.complete_setup(deps, body)


@router.get("/session", response_model=SessionResponse, summary="Current session and permissions")
async def current_session(auth: Auth) -> SessionResponse:
    return session_response(auth.user, auth.organization, auth.membership, auth.session)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="End this session")
async def logout(auth: Auth, deps: Deps) -> None:
    await service.logout(deps, auth.context, auth.session)
    clear_session_cookie(deps.response, deps.settings)


@router.post(
    "/logout-all", status_code=status.HTTP_204_NO_CONTENT, summary="End all of your sessions"
)
async def logout_all(auth: Auth, deps: Deps) -> None:
    await service.logout_all(deps, auth.context, auth.user.id)
    clear_session_cookie(deps.response, deps.settings)


@router.post("/password", response_model=SessionResponse, summary="Change your password")
async def change_password(body: PasswordChangeRequest, auth: Auth, deps: Deps) -> SessionResponse:
    return await service.change_password(
        deps, auth.context, auth.user, auth.session, auth.membership, auth.organization, body
    )
