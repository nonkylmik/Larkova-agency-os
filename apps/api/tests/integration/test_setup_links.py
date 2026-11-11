"""ADR-004 setup-link and owner-bootstrap acceptance tests."""

import asyncio
import hashlib
import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from app import cli
from app.core.config import Settings
from app.modules.auth import service as auth_service
from app.modules.auth.setup_links import consume_setup_token, issue_setup_link
from tests.integration.factories import create_organization, create_user, execute, fetch, login

NEW_PASSWORD = "test-only-chosen-password-not-a-secret"
OWNER = "founder@example.com"


def token_of(link: str) -> str:
    base, _, fragment = link.partition("#token=")
    assert base.endswith("/setup") and "?" not in base  # token only in the fragment
    return fragment


async def bootstrap(settings: Settings) -> str:
    return await cli.bootstrap_owner(settings, "Larkova", OWNER, "Founder")


def setup(client: TestClient, token: str, password: str = NEW_PASSWORD):  # type: ignore[no-untyped-def]
    return client.post("/api/v1/auth/setup", json={"token": token, "password": password})


# --- Bootstrap -------------------------------------------------------------------


async def test_bootstrap_creates_owner_and_hashed_link(
    live_settings: Settings, admin_db: AsyncEngine
) -> None:
    link = await bootstrap(live_settings)
    token = token_of(link)

    [row] = await fetch(
        admin_db,
        "SELECT u.email, u.password_hash, m.role, t.token_hash, "
        "t.expires_at - t.created_at AS lifetime FROM users u "
        "JOIN organization_memberships m ON m.user_id = u.id "
        "JOIN user_setup_tokens t ON t.user_id = u.id",
    )
    assert (row["email"], row["password_hash"], row["role"]) == (OWNER, None, "owner")
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert timedelta(hours=24) <= row["lifetime"] < timedelta(hours=24, seconds=5)  # type: ignore[operator]
    audit = await fetch(admin_db, "SELECT action, actor_kind, actor_id FROM audit_logs")
    assert audit == [
        {"action": "org.bootstrap", "actor_kind": "system", "actor_id": "cli.bootstrap-owner"}
    ]


async def test_bootstrap_refuses_when_an_owner_exists(live_settings: Settings) -> None:
    await bootstrap(live_settings)

    with pytest.raises(cli.CommandError, match="already been bootstrapped"):
        await cli.bootstrap_owner(live_settings, "Takeover", "attacker@example.com", "X")


async def test_cli_reissue_refuses_activated_accounts(
    live_settings: Settings, live_client: TestClient
) -> None:
    link = await bootstrap(live_settings)
    assert setup(live_client, token_of(link)).status_code == 200

    with pytest.raises(cli.CommandError, match="already set a password"):
        await cli.reissue_setup_link(live_settings, OWNER)


# --- Setup flow -------------------------------------------------------------------


async def test_setup_link_sets_password_and_signs_in(
    live_settings: Settings, live_client: TestClient, admin_db: AsyncEngine
) -> None:
    token = token_of(await bootstrap(live_settings))

    response = setup(live_client, token)

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "owner"
    assert live_client.get("/api/v1/auth/session").status_code == 200
    assert login(live_client, OWNER, NEW_PASSWORD).status_code == 200
    [row] = await fetch(admin_db, "SELECT security_stamp FROM users")
    assert row["security_stamp"] == 1


async def test_setup_link_is_single_use(live_settings: Settings, live_client: TestClient) -> None:
    token = token_of(await bootstrap(live_settings))

    assert setup(live_client, token).status_code == 200
    reused = setup(live_client, token, "test-only-another-password-not-a-secret")

    assert reused.status_code == 400
    assert reused.json()["error"]["code"] == "invalid_setup_link"


async def test_expired_link_is_rejected(
    live_settings: Settings, live_client: TestClient, admin_db: AsyncEngine
) -> None:
    token = token_of(await bootstrap(live_settings))
    await execute(admin_db, "UPDATE user_setup_tokens SET expires_at = now() - interval '1 second'")

    assert setup(live_client, token).status_code == 400


async def test_new_link_supersedes_old_one(
    live_settings: Settings, live_client: TestClient
) -> None:
    first = token_of(await bootstrap(live_settings))
    second = token_of(await cli.reissue_setup_link(live_settings, OWNER))

    assert setup(live_client, first).status_code == 400
    assert setup(live_client, second).status_code == 200


async def test_disabled_user_cannot_use_link(
    live_settings: Settings, live_client: TestClient, admin_db: AsyncEngine
) -> None:
    token = token_of(await bootstrap(live_settings))
    await execute(admin_db, "UPDATE users SET status = 'disabled'")

    assert setup(live_client, token).status_code == 400


async def test_password_policy_failure_leaves_token_usable(
    live_settings: Settings, live_client: TestClient
) -> None:
    token = token_of(await bootstrap(live_settings))

    rejected = setup(live_client, token, OWNER.upper())  # password equals the email address

    assert rejected.status_code == 422
    assert setup(live_client, token).status_code == 200


async def test_failure_after_consumption_rolls_back_everything(
    live_settings: Settings,
    live_client: TestClient,
    admin_db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Atomic setup: an error after the token was consumed must leave no partial state."""
    token = token_of(await bootstrap(live_settings))

    async def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("injected failure after token consumption")

    monkeypatch.setattr(auth_service, "create_session", explode)
    assert setup(live_client, token).status_code == 500
    [row] = await fetch(
        admin_db,
        "SELECT t.used_at, u.password_hash, u.security_stamp FROM user_setup_tokens t "
        "JOIN users u ON u.id = t.user_id",
    )
    assert row == {"used_at": None, "password_hash": None, "security_stamp": 0}

    monkeypatch.undo()
    assert setup(live_client, token).status_code == 200


async def test_concurrent_consumption_succeeds_at_most_once(
    live_settings: Settings, admin_db: AsyncEngine
) -> None:
    org = await create_organization(admin_db)
    user = await create_user(
        admin_db, "pending@example.com", organization_id=org, role="member", password=None
    )
    engine = create_async_engine(live_settings.database_url, pool_size=4)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db, db.begin():
            token = token_of(
                await issue_setup_link(db, user.user_id, live_settings, created_by_user_id=None)
            )

        async def attempt() -> bool:
            async with factory() as db, db.begin():
                consumed = await consume_setup_token(db, token)
                await asyncio.sleep(0.2)  # hold the row lock while the other attempt waits
                return consumed is not None

        results = await asyncio.gather(*(attempt() for _ in range(5)))
    finally:
        await engine.dispose()

    assert sorted(results) == [False, False, False, False, True]


async def test_setup_token_never_reaches_logs(
    live_settings: Settings,
    live_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    link = await bootstrap(live_settings)
    token = token_of(link)

    setup(live_client, token)  # success
    setup(live_client, token)  # reuse -> failure path

    output = capsys.readouterr()
    for text in (caplog.text, output.out, output.err):
        assert token not in text
        assert hashlib.sha256(token.encode()).hexdigest() not in text
