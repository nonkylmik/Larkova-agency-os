"""ADR-004 security acceptance tests: login, cookies, CSRF, rotation, invalidation, expiry."""

import hashlib

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.main import create_app
from app.modules.auth import service as auth_service
from tests.integration.conftest import ORIGIN
from tests.integration.factories import (
    DEFAULT_PASSWORD,
    create_organization,
    create_user,
    csrf_headers,
    execute,
    fetch,
    login,
)

OWNER = "owner@example.com"


@pytest.fixture
async def owner(admin_db: AsyncEngine):  # type: ignore[no-untyped-def]
    org = await create_organization(admin_db)
    return await create_user(admin_db, OWNER, organization_id=org, role="owner")


def use_token(client: TestClient, token: str) -> None:
    """Replace the cookie jar with exactly this session token."""
    client.cookies.clear()
    client.cookies.set("larkova_session", token)


def _client(app: FastAPI, **kwargs: object) -> TestClient:
    return TestClient(app, headers={"Origin": ORIGIN}, **kwargs)  # type: ignore[arg-type]


# --- Login ----------------------------------------------------------------------


def test_login_returns_session_and_permissions(live_client: TestClient, owner) -> None:  # type: ignore[no-untyped-def]
    response = login(live_client, OWNER)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["email"] == OWNER
    assert body["role"] == "owner"
    assert "clients:create" in body["permissions"]
    assert len(body["csrf_token"]) >= 40
    assert live_client.get("/api/v1/auth/session").status_code == 200


def test_secure_cookie_attributes(live_settings: Settings, owner) -> None:  # type: ignore[no-untyped-def]
    secure = live_settings.model_copy(
        update={"session_cookie_secure": True, "app_allowed_origins": ["https://app.example.com"]}
    )
    with TestClient(
        create_app(secure),
        base_url="https://testserver",
        headers={"Origin": "https://app.example.com"},
    ) as client:
        response = login(client, OWNER)

    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-larkova_session=")
    attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "secure", "samesite=strict", "path=/"} <= attributes
    assert not any(a.startswith(("domain", "max-age", "expires")) for a in attributes)


async def test_session_token_is_stored_only_as_hash(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, OWNER)
    token = live_client.cookies["larkova_session"]

    rows = await fetch(admin_db, "SELECT token_hash FROM user_sessions")

    assert [row["token_hash"] for row in rows] == [hashlib.sha256(token.encode()).hexdigest()]
    assert all(token not in str(row) for row in rows)


async def test_login_failures_are_indistinguishable(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    await create_user(
        admin_db,
        "disabled@example.com",
        organization_id=owner.organization_id,
        role="member",
        status="disabled",
    )

    responses = [
        login(live_client, "nobody@example.com"),
        login(live_client, OWNER, "test-only-wrong-password-not-a-secret"),
        login(live_client, "disabled@example.com"),
    ]

    assert {r.status_code for r in responses} == {401}
    bodies = [{k: v for k, v in r.json()["error"].items() if k != "request_id"} for r in responses]
    assert bodies[0] == bodies[1] == bodies[2]
    assert "set-cookie" not in {h.lower() for r in responses for h in r.headers}


def test_unknown_email_still_verifies_a_hash(
    live_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str | None] = []
    original = auth_service.verify_password

    async def spy(password_hash: str | None, password: str) -> bool:
        calls.append(password_hash)
        return await original(password_hash, password)

    monkeypatch.setattr(auth_service, "verify_password", spy)
    login(live_client, "nobody@example.com")

    assert calls == [None]  # verify_password(None, ...) runs the dummy-hash comparison


async def test_member_without_organization_gets_no_permissions(
    live_client: TestClient, admin_db: AsyncEngine
) -> None:
    await create_user(admin_db, "loner@example.com", organization_id=None, role=None)

    body = login(live_client, "loner@example.com").json()

    assert body["organization"] is None
    assert body["permissions"] == []


async def test_passwords_are_argon2id_and_upgraded_on_login(
    live_client: TestClient, admin_db: AsyncEngine
) -> None:
    weak = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(DEFAULT_PASSWORD)
    user = await create_user(admin_db, "legacy@example.com", role=None, password_hash=weak)

    assert login(live_client, user.email).status_code == 200

    [row] = await fetch(admin_db, "SELECT password_hash FROM users WHERE id = :id", id=user.user_id)
    stored = str(row["password_hash"])
    assert stored.startswith("$argon2id$")
    assert "m=65536,t=3,p=4" in stored


# --- CSRF and Origin --------------------------------------------------------------


def test_state_change_requires_csrf_token(live_client: TestClient, owner) -> None:  # type: ignore[no-untyped-def]
    session = login(live_client, OWNER)

    missing = live_client.post("/api/v1/auth/logout")
    wrong = live_client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "x" * 43})
    ok = live_client.post("/api/v1/auth/logout", headers=csrf_headers(session))

    assert missing.status_code == wrong.status_code == 403
    assert missing.json()["error"]["code"] == "csrf_failed"
    assert ok.status_code == 204


def test_state_change_rejects_foreign_or_missing_origin(live_app: FastAPI, owner) -> None:  # type: ignore[no-untyped-def]
    with TestClient(live_app) as client:  # no default Origin header
        foreign = client.post(
            "/api/v1/auth/login",
            json={"email": OWNER, "password": DEFAULT_PASSWORD},
            headers={"Origin": "https://evil.example"},
        )
        missing = client.post(
            "/api/v1/auth/login", json={"email": OWNER, "password": DEFAULT_PASSWORD}
        )
        via_referer = client.post(
            "/api/v1/auth/login",
            json={"email": OWNER, "password": DEFAULT_PASSWORD},
            headers={"Referer": f"{ORIGIN}/login"},
        )
        not_json = client.post(
            "/api/v1/auth/login",
            content=f"email={OWNER}",
            headers={"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"},
        )

    assert (foreign.status_code, foreign.json()["error"]["code"]) == (403, "origin_rejected")
    assert (missing.status_code, missing.json()["error"]["code"]) == (403, "origin_required")
    assert via_referer.status_code == 200
    assert not_json.status_code == 415


# --- Fixation, rotation, invalidation ---------------------------------------------------


def test_login_revokes_presented_session(live_app: FastAPI, owner) -> None:  # type: ignore[no-untyped-def]
    with _client(live_app) as client:
        login(client, OWNER)
        first = client.cookies["larkova_session"]
        login(client, OWNER)  # presents the first cookie
        second = client.cookies["larkova_session"]

        assert first != second
        use_token(client, first)
        assert client.get("/api/v1/auth/session").status_code == 401


async def test_privilege_change_rotates_session(
    live_app: FastAPI,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    with _client(live_app) as client:
        before = login(client, OWNER).json()
        old_token = client.cookies["larkova_session"]
        await execute(
            admin_db,
            "UPDATE users SET security_stamp = security_stamp + 1 WHERE id = :id",
            id=owner.user_id,
        )

        rotated = client.get("/api/v1/auth/session")

        assert rotated.status_code == 200
        assert client.cookies["larkova_session"] != old_token
        assert rotated.headers["x-csrf-token"] != before["csrf_token"]
        assert rotated.json()["absolute_expires_at"] == before["absolute_expires_at"]
        use_token(client, old_token)
        assert client.get("/api/v1/auth/session").status_code == 401

    rows = await fetch(admin_db, "SELECT action FROM audit_logs WHERE action = 'session.rotated'")
    assert len(rows) == 1


def test_logout_invalidates_immediately(live_app: FastAPI, owner) -> None:  # type: ignore[no-untyped-def]
    with _client(live_app) as client:
        session = login(client, OWNER)
        token = client.cookies["larkova_session"]
        assert client.post("/api/v1/auth/logout", headers=csrf_headers(session)).status_code == 204
        use_token(client, token)
        assert client.get("/api/v1/auth/session").status_code == 401


def test_logout_all_revokes_every_session(live_settings: Settings, owner) -> None:  # type: ignore[no-untyped-def]
    # One app instance per device: TestClient lifespans must not share an app object.
    with _client(create_app(live_settings)) as laptop, _client(create_app(live_settings)) as phone:
        session = login(laptop, OWNER)
        login(phone, OWNER)

        assert (
            laptop.post("/api/v1/auth/logout-all", headers=csrf_headers(session)).status_code == 204
        )
        assert phone.get("/api/v1/auth/session").status_code == 401


async def test_password_change_revokes_other_sessions(
    live_settings: Settings,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    new_password = "test-only-new-password-not-a-secret"
    with _client(create_app(live_settings)) as laptop, _client(create_app(live_settings)) as phone:
        session = login(laptop, OWNER)
        login(phone, OWNER)

        wrong = laptop.post(
            "/api/v1/auth/password",
            json={"current_password": "nope", "new_password": new_password},
            headers=csrf_headers(session),
        )
        changed = laptop.post(
            "/api/v1/auth/password",
            json={"current_password": DEFAULT_PASSWORD, "new_password": new_password},
            headers=csrf_headers(session),
        )

        assert wrong.status_code == 400
        assert changed.status_code == 200
        assert changed.json()["absolute_expires_at"] == session.json()["absolute_expires_at"]
        assert laptop.get("/api/v1/auth/session").status_code == 200  # rotated cookie works
        assert phone.get("/api/v1/auth/session").status_code == 401
        assert login(phone, OWNER).status_code == 401
        assert login(phone, OWNER, new_password).status_code == 200


async def test_disabled_user_is_signed_out(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, OWNER)
    await execute(admin_db, "UPDATE users SET status = 'disabled' WHERE id = :id", id=owner.user_id)

    assert live_client.get("/api/v1/auth/session").status_code == 401
    rows = await fetch(admin_db, "SELECT revoked_reason FROM user_sessions")
    assert rows == [{"revoked_reason": "user_disabled"}]


# --- Expiry -------------------------------------------------------------------------


@pytest.mark.parametrize("column", ["idle_expires_at", "absolute_expires_at"])
async def test_expired_sessions_are_rejected(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,
    column: str,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, OWNER)
    await execute(admin_db, f"UPDATE user_sessions SET {column} = now() - interval '1 second'")  # noqa: S608

    assert live_client.get("/api/v1/auth/session").status_code == 401


async def test_activity_extends_idle_but_never_absolute_expiry(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, OWNER)
    [before] = await fetch(
        admin_db, "SELECT idle_expires_at, absolute_expires_at FROM user_sessions"
    )
    await execute(
        admin_db,
        "UPDATE user_sessions SET last_seen_at = now() - interval '5 minutes', "
        "idle_expires_at = now() + interval '25 minutes'",
    )

    live_client.get("/api/v1/auth/session")

    [after] = await fetch(
        admin_db, "SELECT idle_expires_at, absolute_expires_at FROM user_sessions"
    )
    assert after["absolute_expires_at"] == before["absolute_expires_at"]
    assert after["idle_expires_at"] > before["idle_expires_at"]  # type: ignore[operator]


async def test_idle_extension_is_capped_by_absolute_expiry(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, OWNER)
    await execute(
        admin_db,
        "UPDATE user_sessions SET last_seen_at = now() - interval '5 minutes', "
        "absolute_expires_at = now() + interval '3 minutes'",
    )

    live_client.get("/api/v1/auth/session")

    [row] = await fetch(
        admin_db, "SELECT idle_expires_at <= absolute_expires_at AS capped FROM user_sessions"
    )
    assert row["capped"] is True


# --- Brute force --------------------------------------------------------------------


async def test_account_lockout_after_repeated_failures(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    for _ in range(5):
        login(live_client, OWNER, "test-only-wrong-password-not-a-secret")

    blocked = login(live_client, OWNER)  # correct password, but locked

    assert blocked.status_code == 401
    rows = await fetch(
        admin_db,
        "SELECT metadata->>'reason' AS reason FROM audit_logs "
        "WHERE action = 'auth.login' AND outcome = 'denied'",
    )
    assert rows == [{"reason": "rate_limited"}]


def test_ip_lockout_across_accounts(live_client: TestClient, owner) -> None:  # type: ignore[no-untyped-def]
    for i in range(20):
        login(live_client, f"probe{i}@example.com", "test-only-wrong-password-not-a-secret")

    assert login(live_client, OWNER).status_code == 401


def test_login_fails_closed_when_redis_is_down(live_settings: Settings, owner) -> None:  # type: ignore[no-untyped-def]
    broken = live_settings.model_copy(
        update={"redis_url": SecretStr("redis://127.0.0.1:1/0"), "readiness_timeout_seconds": 0.5}
    )
    with TestClient(create_app(broken), headers={"Origin": ORIGIN}) as client:
        response = login(client, OWNER)

    assert response.status_code == 503
    assert "set-cookie" not in response.headers


# --- Audit of authentication ---------------------------------------------------------


async def test_authentication_events_are_audited_without_secrets(
    live_client: TestClient,
    owner,
    admin_db: AsyncEngine,  # type: ignore[no-untyped-def]
) -> None:
    login(live_client, "nobody@example.com")
    session = login(live_client, OWNER)
    live_client.post("/api/v1/auth/logout", headers=csrf_headers(session))

    rows = await fetch(
        admin_db,
        "SELECT action, outcome, actor_kind, organization_id, request_id, "
        "metadata::text AS metadata FROM audit_logs ORDER BY occurred_at",
    )

    assert [(r["action"], r["outcome"], r["actor_kind"]) for r in rows] == [
        ("auth.login", "failure", "unauthenticated"),
        ("auth.login", "success", "user"),
        ("auth.logout", "success", "user"),
    ]
    assert all(r["request_id"] for r in rows)
    assert rows[1]["organization_id"] == owner.organization_id
    dump = str(rows)
    for secret in (DEFAULT_PASSWORD, "nobody@example.com", session.json()["csrf_token"]):
        assert secret not in dump


async def test_rotation_survives_a_failing_request(
    live_client: TestClient,
    owner,  # type: ignore[no-untyped-def]
    admin_db: AsyncEngine,
) -> None:
    """Rotation revokes the old session, so the new cookie must arrive even on 4xx responses."""
    login(live_client, OWNER)
    old_token = live_client.cookies["larkova_session"]
    await execute(
        admin_db,
        "UPDATE users SET security_stamp = security_stamp + 1 WHERE id = :id",
        id=owner.user_id,
    )

    failing = live_client.get(f"/api/v1/clients/{owner.user_id}")  # no such client -> 404

    assert failing.status_code == 404
    assert "larkova_session=" in failing.headers["set-cookie"]
    assert failing.headers["x-csrf-token"]
    assert live_client.cookies["larkova_session"] != old_token
    assert live_client.get("/api/v1/auth/session").status_code == 200
