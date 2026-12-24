"""ADR-005 audit acceptance: every listed event is recorded, readable only in-org, no secrets."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app import cli
from app.core.config import Settings
from tests.integration.factories import (
    DEFAULT_PASSWORD,
    create_client,
    create_organization,
    create_user,
    fetch,
    login,
)

NEW_PASSWORD = "test-only-rotated-password-not-a-secret"


def _as(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set("larkova_session", token)


async def test_full_flow_records_every_m1_event_without_secrets(
    live_settings: Settings, live_client: TestClient, admin_db: AsyncEngine
) -> None:
    link = await cli.bootstrap_owner(live_settings, "Larkova", "boss@example.com", "Boss")
    setup_token = link.split("#token=")[1]
    c = live_client

    owner = c.post("/api/v1/auth/setup", json={"token": setup_token, "password": DEFAULT_PASSWORD})
    csrf = {"X-CSRF-Token": owner.json()["csrf_token"]}
    org_id = owner.json()["organization"]["id"]

    login(c, "nobody@example.com")  # auth.login failure
    member = c.post(
        "/api/v1/members",
        headers=csrf,
        json={"email": "staff@example.com", "display_name": "Staff"},
    ).json()
    client_id = c.post("/api/v1/clients", headers=csrf, json={"name": "Acme"}).json()["id"]
    c.patch(f"/api/v1/clients/{client_id}", headers=csrf, json={"name": "Acme Corp"})
    c.put(f"/api/v1/clients/{client_id}/brand-profile", headers=csrf, json={"positioning": "Bold"})
    c.put(
        f"/api/v1/clients/{client_id}/access/{member['user_id']}",
        headers=csrf,
        json={"role": "client_viewer"},
    )
    c.delete(f"/api/v1/clients/{client_id}/access/{member['user_id']}", headers=csrf)
    c.patch(f"/api/v1/members/{member['user_id']}", headers=csrf, json={"role": "admin"})
    c.post(f"/api/v1/members/{member['user_id']}/disable", headers=csrf)
    c.post(f"/api/v1/members/{member['user_id']}/enable", headers=csrf)
    c.post(f"/api/v1/members/{member['user_id']}/setup-link", headers=csrf)
    c.post(f"/api/v1/clients/{client_id}/archive", headers=csrf)
    changed = c.post(
        "/api/v1/auth/password",
        headers=csrf,
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )
    csrf = {"X-CSRF-Token": changed.json()["csrf_token"]}
    c.post("/api/v1/auth/logout-all", headers=csrf)
    session = login(c, "boss@example.com", NEW_PASSWORD)
    c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": session.json()["csrf_token"]})

    rows = await fetch(
        admin_db,
        "SELECT action, outcome, organization_id, request_id, "
        "metadata::text AS metadata FROM audit_logs",
    )
    actions = {(r["action"], r["outcome"]) for r in rows}
    expected = {
        ("org.bootstrap", "success"),
        ("auth.setup", "success"),
        ("auth.login", "failure"),
        ("auth.login", "success"),
        ("auth.logout", "success"),
        ("auth.password_change", "success"),
        ("session.revoked", "success"),
        ("user.create", "success"),
        ("user.disable", "success"),
        ("user.enable", "success"),
        ("auth.setup_link_issued", "success"),
        ("membership.role_change", "success"),
        ("client.create", "success"),
        ("client.update", "success"),
        ("client.archive", "success"),
        ("brand_profile.update", "success"),
        ("client_access.grant", "success"),
        ("client_access.revoke", "success"),
        ("client.access", "success"),
    }
    assert expected <= actions, sorted(expected - actions)
    assert all(r["request_id"] for r in rows if r["action"] != "org.bootstrap")
    assert all(
        str(r["organization_id"]) == org_id
        for r in rows
        if r["action"] not in ("auth.login",) or r["outcome"] == "success"
    )

    every_value = str(await fetch(admin_db, "SELECT * FROM audit_logs"))
    for secret in (
        DEFAULT_PASSWORD,
        NEW_PASSWORD,
        setup_token,
        csrf["X-CSRF-Token"],
        "nobody@example.com",
    ):
        assert secret not in every_value


async def test_audit_log_is_readable_only_with_permission_and_only_in_org(
    live_client: TestClient, admin_db: AsyncEngine
) -> None:
    org_a = await create_organization(admin_db, "Alpha")
    org_b = await create_organization(admin_db, "Beta")
    await create_user(admin_db, "owner-a@example.com", organization_id=org_a, role="owner")
    await create_user(admin_db, "member-a@example.com", organization_id=org_a, role="member")
    await create_user(admin_db, "owner-b@example.com", organization_id=org_b, role="owner")
    await create_client(admin_db, org_b, "Secret Client")

    login(live_client, "owner-b@example.com")
    b_id = live_client.get("/api/v1/clients").json()[0]["id"]
    live_client.get(f"/api/v1/clients/{b_id}")  # audit row in org B

    login(live_client, "member-a@example.com")
    assert live_client.get("/api/v1/audit-logs").status_code == 403

    login(live_client, "owner-a@example.com")
    entries = live_client.get("/api/v1/audit-logs?limit=200").json()
    assert entries and all(e["client_id"] != b_id for e in entries)
    assert {e["actor_id"] for e in entries} <= {
        str(r["id"])
        for r in await fetch(
            admin_db,
            "SELECT u.id FROM users u JOIN "
            "organization_memberships m ON m.user_id = u.id "
            "WHERE m.organization_id = :o",
            o=org_a,
        )
    }


@pytest.mark.parametrize("bad_key", ["password", "token", "email"])
def test_unlisted_audit_metadata_is_rejected(bad_key: str) -> None:
    from app.modules.audit.service import AuditEvent, RequestMeta, _build

    with pytest.raises(ValueError, match="not allowed"):
        _build(
            AuditEvent(
                action="auth.login",
                outcome="failure",
                actor_kind="unauthenticated",
                metadata={bad_key: "x"},
            ),
            RequestMeta(),
        )
