"""ADR-005 acceptance tests: role matrix, privilege escalation, owner rule, grants, audit."""

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.integration.factories import (
    create_client,
    create_organization,
    create_user,
    execute,
    fetch,
    grant,
    login,
)


@dataclass
class Actor:
    user_id: uuid.UUID
    token: str
    csrf: str


@dataclass
class Agency:
    org: uuid.UUID
    c1: uuid.UUID
    c2: uuid.UUID
    other_client: uuid.UUID
    actors: dict[str, Actor]


class Session:
    """Act as a given user on one TestClient (one app instance, swapped cookie jars)."""

    def __init__(self, client: TestClient, agency: Agency) -> None:
        self.client = client
        self.agency = agency

    def __call__(self, who: str, method: str, path: str, **kwargs: object):  # type: ignore[no-untyped-def]
        actor = self.agency.actors[who]
        self.client.cookies.clear()
        self.client.cookies.set("larkova_session", actor.token)
        headers = {"X-CSRF-Token": actor.csrf} if method != "GET" else {}
        response = self.client.request(method, path, headers=headers, **kwargs)  # type: ignore[arg-type]
        if "x-csrf-token" in response.headers:  # rotated after a privilege change
            actor.csrf = response.headers["x-csrf-token"]
        if "larkova_session" in response.cookies:
            actor.token = response.cookies["larkova_session"]
        return response

    def path(self, template: str) -> str:
        a = self.agency
        return template.format(
            c1=a.c1,
            c2=a.c2,
            other=a.other_client,
            **{f"{k}_id": v.user_id for k, v in a.actors.items()},
        )


@pytest.fixture
async def agency(admin_db: AsyncEngine, live_client: TestClient) -> Agency:
    org = await create_organization(admin_db, "Larkova")
    other_org = await create_organization(admin_db, "Rival")
    users = {
        "owner": await create_user(
            admin_db, "owner@example.com", organization_id=org, role="owner"
        ),
        "owner2": await create_user(
            admin_db, "owner2@example.com", organization_id=org, role="owner"
        ),
        "admin": await create_user(
            admin_db, "admin@example.com", organization_id=org, role="admin"
        ),
        "member": await create_user(
            admin_db, "member@example.com", organization_id=org, role="member"
        ),
        "editor": await create_user(
            admin_db, "editor@example.com", organization_id=org, role="member"
        ),
        "viewer": await create_user(
            admin_db, "viewer@example.com", organization_id=org, role="member"
        ),
        "manager": await create_user(
            admin_db, "manager@example.com", organization_id=org, role="member"
        ),
        "rival": await create_user(
            admin_db, "rival@example.com", organization_id=other_org, role="owner"
        ),
    }
    c1 = await create_client(admin_db, org, "Acme")
    c2 = await create_client(admin_db, org, "Globex")
    other_client = await create_client(admin_db, other_org, "Initech")
    await grant(admin_db, org, c1, users["editor"].user_id, "client_editor")
    await grant(admin_db, org, c1, users["viewer"].user_id, "client_viewer")
    await grant(admin_db, org, c1, users["manager"].user_id, "client_manager")

    actors = {}
    for name, seeded in users.items():
        live_client.cookies.clear()
        response = login(live_client, seeded.email)
        assert response.status_code == 200, response.text
        actors[name] = Actor(
            seeded.user_id, live_client.cookies["larkova_session"], response.json()["csrf_token"]
        )
    return Agency(org, c1, c2, other_client, actors)


@pytest.fixture
def act(live_client: TestClient, agency: Agency) -> Session:
    return Session(live_client, agency)


BRAND = {"positioning": "Premium", "audiences": ["CMOs"]}

# (actor, method, path template, json body, expected status)
# 404 = no authorization to access the client at all (existence never revealed).
# 403 = the client is accessible to the user, but not this operation.
MATRIX = [
    # Owner: implicit access to every client of the organization.
    ("owner", "GET", "/api/v1/clients/{c1}", None, 200),
    ("owner", "GET", "/api/v1/clients/{c2}", None, 200),
    ("owner", "PUT", "/api/v1/clients/{c2}/brand-profile", BRAND, 200),
    ("owner", "GET", "/api/v1/members", None, 200),
    # Admin: sees the directory and manages access, but has no client data without a grant.
    ("admin", "GET", "/api/v1/clients/{c1}", None, 403),
    ("admin", "GET", "/api/v1/clients/{c1}/brand-profile", None, 403),
    ("admin", "GET", "/api/v1/clients/{c1}/access", None, 200),
    ("admin", "POST", "/api/v1/clients", {"name": "Hooli"}, 201),
    ("admin", "POST", "/api/v1/clients/{c1}/archive", None, 403),
    # Member without grants: no authorization to access any client.
    ("member", "GET", "/api/v1/clients/{c1}", None, 404),
    ("member", "GET", "/api/v1/clients/{c1}/access", None, 404),
    ("member", "POST", "/api/v1/clients", {"name": "Hooli"}, 403),
    ("member", "POST", "/api/v1/members", {"email": "x@example.com", "display_name": "X"}, 403),
    ("member", "GET", "/api/v1/members", None, 200),
    # Editor on c1 only.
    ("editor", "GET", "/api/v1/clients/{c1}", None, 200),
    ("editor", "PUT", "/api/v1/clients/{c1}/brand-profile", BRAND, 200),
    ("editor", "PATCH", "/api/v1/clients/{c1}", {"name": "Renamed"}, 403),
    ("editor", "GET", "/api/v1/clients/{c1}/access", None, 403),
    ("editor", "GET", "/api/v1/clients/{c2}", None, 404),
    # Viewer on c1 only.
    ("viewer", "GET", "/api/v1/clients/{c1}/brand-profile", None, 200),
    ("viewer", "PUT", "/api/v1/clients/{c1}/brand-profile", BRAND, 403),
    ("viewer", "GET", "/api/v1/clients/{c1}/access", None, 403),
    # Client manager on c1: may view (not change) c1's access assignments.
    ("manager", "GET", "/api/v1/clients/{c1}/access", None, 200),
    ("manager", "PATCH", "/api/v1/clients/{c1}", {"name": "Acme Holdings"}, 200),
    ("manager", "PUT", "/api/v1/clients/{c1}/access/{member_id}", {"role": "client_viewer"}, 403),
    ("manager", "GET", "/api/v1/clients/{c2}/access", None, 404),
    # Another organization's owner.
    ("rival", "GET", "/api/v1/clients/{c1}", None, 404),
    ("rival", "GET", "/api/v1/clients/{c1}/access", None, 404),
    ("owner", "GET", "/api/v1/clients/{other}", None, 404),
]


@pytest.mark.parametrize(("who", "method", "template", "body", "expected"), MATRIX)
def test_role_matrix(
    act: Session, who: str, method: str, template: str, body, expected: int
) -> None:  # type: ignore[no-untyped-def]
    response = act(who, method, act.path(template), json=body)
    assert response.status_code == expected, response.text


def test_client_listing_respects_access(act: Session, agency: Agency) -> None:
    def listing(who: str) -> dict[str, tuple[str | None, str]]:
        return {
            c["name"]: (c["access_role"], c["access_basis"])
            for c in act(who, "GET", "/api/v1/clients").json()
        }

    assert listing("owner") == {
        "Acme": ("client_manager", "owner"),
        "Globex": ("client_manager", "owner"),
    }
    assert listing("admin") == {"Acme": (None, "directory"), "Globex": (None, "directory")}
    assert listing("editor") == {"Acme": ("client_editor", "grant")}
    assert listing("member") == {}
    assert listing("rival") == {"Initech": ("client_manager", "owner")}


# --- Privilege escalation ------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "method", "template", "body", "expected"),
    [
        ("admin", "PATCH", "/api/v1/members/{member_id}", {"role": "owner"}, 403),
        ("admin", "PATCH", "/api/v1/members/{owner_id}", {"role": "member"}, 403),
        ("admin", "POST", "/api/v1/members/{owner_id}/disable", None, 403),
        (
            "admin",
            "POST",
            "/api/v1/members",
            {"email": "boss@example.com", "display_name": "B", "role": "owner"},
            403,
        ),
        ("member", "PATCH", "/api/v1/members/{viewer_id}", {"role": "admin"}, 403),
        ("owner", "PATCH", "/api/v1/members/{owner_id}", {"role": "member"}, 403),
        ("admin", "PATCH", "/api/v1/members/{admin_id}", {"role": "member"}, 403),
        ("admin", "PUT", "/api/v1/clients/{c1}/access/{admin_id}", {"role": "client_manager"}, 403),
        ("owner", "PUT", "/api/v1/clients/{c1}/access/{rival_id}", {"role": "client_viewer"}, 404),
        (
            "editor",
            "PUT",
            "/api/v1/clients/{c1}/access/{member_id}",
            {"role": "client_viewer"},
            403,
        ),
    ],
)
def test_privilege_escalation_is_blocked(  # type: ignore[no-untyped-def]
    act: Session, who: str, method: str, template: str, body, expected: int
) -> None:
    response = act(who, method, act.path(template), json=body)
    assert response.status_code == expected, response.text


# --- Owner rule ----------------------------------------------------------------------


async def test_demoted_owner_loses_client_access_on_next_request(act: Session) -> None:
    assert act("owner2", "GET", act.path("/api/v1/clients/{c1}")).status_code == 200

    demoted = act("owner", "PATCH", act.path("/api/v1/members/{owner2_id}"), json={"role": "admin"})

    assert demoted.status_code == 200
    # Now an admin: still sees the directory entry (403, not 404) but no client data.
    assert act("owner2", "GET", act.path("/api/v1/clients/{c1}")).status_code == 403
    assert act("owner2", "GET", act.path("/api/v1/clients/{c1}/brand-profile")).status_code == 403


# --- Grants -------------------------------------------------------------------------


async def test_grant_and_revoke_take_effect_immediately(
    act: Session, admin_db: AsyncEngine
) -> None:
    path = act.path("/api/v1/clients/{c2}")
    assert act("member", "GET", path).status_code == 404

    granted = act(
        "admin",
        "PUT",
        act.path("/api/v1/clients/{c2}/access/{member_id}"),
        json={"role": "client_viewer"},
    )
    assert granted.status_code == 200
    assert act("member", "GET", path).status_code == 200  # session rotated, access granted

    revoked = act("admin", "DELETE", act.path("/api/v1/clients/{c2}/access/{member_id}"))
    assert revoked.status_code == 204
    assert act("member", "GET", path).status_code == 404

    rows = await fetch(
        admin_db,
        "SELECT action FROM audit_logs WHERE action LIKE 'client_access.%' ORDER BY occurred_at",
    )
    assert [r["action"] for r in rows] == ["client_access.grant", "client_access.revoke"]


@pytest.mark.parametrize("who", ["owner", "admin", "manager"])
def test_access_listing_for_authorized_viewers(act: Session, who: str) -> None:
    """Owners, admins and client managers of THIS client see every assignment."""
    entries = act(who, "GET", act.path("/api/v1/clients/{c1}/access")).json()

    assert {(e["email"], e["role"], e["basis"]) for e in entries} == {
        ("owner@example.com", "client_manager", "owner"),
        ("owner2@example.com", "client_manager", "owner"),
        ("editor@example.com", "client_editor", "grant"),
        ("viewer@example.com", "client_viewer", "grant"),
        ("manager@example.com", "client_manager", "grant"),
    }


async def test_403_and_404_denials_are_both_audited(act: Session, admin_db: AsyncEngine) -> None:
    act("editor", "PATCH", act.path("/api/v1/clients/{c1}"), json={"name": "Nope"})  # 403
    act("editor", "GET", act.path("/api/v1/clients/{c2}"))  # 404

    rows = await fetch(
        admin_db,
        "SELECT outcome, access_basis FROM audit_logs "
        "WHERE action = 'client.access' AND outcome = 'denied' ORDER BY occurred_at",
    )
    assert rows == [
        {"outcome": "denied", "access_basis": "grant"},
        {"outcome": "denied", "access_basis": None},
    ]


# --- Members --------------------------------------------------------------------------


async def test_create_member_returns_setup_link_once(act: Session, admin_db: AsyncEngine) -> None:
    created = act(
        "admin",
        "POST",
        "/api/v1/members",
        json={"email": "New@Example.com", "display_name": "New", "role": "member"},
    )

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["email"] == "new@example.com" and body["activated"] is False
    token = body["setup_link"].split("#token=")[1]
    listing = act("admin", "GET", "/api/v1/members").json()
    assert all("setup_link" not in m for m in listing)
    dump = str(await fetch(admin_db, "SELECT * FROM audit_logs")) + str(
        await fetch(admin_db, "SELECT token_hash FROM user_setup_tokens")
    )
    assert token not in dump

    duplicate = act(
        "admin", "POST", "/api/v1/members", json={"email": "new@example.com", "display_name": "Dup"}
    )
    assert duplicate.status_code == 409


def test_setup_link_reissue_is_not_a_password_reset(act: Session) -> None:
    response = act("owner", "POST", act.path("/api/v1/members/{member_id}/setup-link"))
    assert response.status_code == 409  # member already has a password


async def test_disabling_a_member_ends_their_sessions(act: Session, admin_db: AsyncEngine) -> None:
    assert act("admin", "POST", act.path("/api/v1/members/{viewer_id}/disable")).status_code == 204
    assert act("viewer", "GET", "/api/v1/auth/session").status_code == 401
    assert act("admin", "POST", act.path("/api/v1/members/{viewer_id}/enable")).status_code == 204


async def test_last_owner_cannot_be_removed(
    act: Session, admin_db: AsyncEngine, agency: Agency
) -> None:
    """Rule enforced in the API even though self-modification is already blocked."""
    await execute(
        admin_db,
        "UPDATE organization_memberships SET role = 'admin' WHERE user_id = :u",
        u=agency.actors["owner2"].user_id,
    )
    # Make 'owner' look like the only owner, then let owner2 (now admin, no owners:manage) try.
    response = act(
        "owner2", "PATCH", act.path("/api/v1/members/{owner_id}"), json={"role": "member"}
    )
    assert response.status_code == 403


# --- Audit of client access ------------------------------------------------------------


async def test_every_client_scoped_request_is_audited(
    act: Session, admin_db: AsyncEngine, agency: Agency
) -> None:
    act("editor", "GET", act.path("/api/v1/clients/{c1}"))
    act("editor", "GET", act.path("/api/v1/clients/{c2}"))
    act("owner", "GET", act.path("/api/v1/clients/{c2}/brand-profile"))

    rows = await fetch(
        admin_db,
        "SELECT actor_kind, actor_id, organization_id, client_id, resource, outcome, access_basis, "
        "metadata->>'method' AS method, request_id FROM audit_logs WHERE action = 'client.access' "
        "ORDER BY occurred_at",
    )
    assert [
        (r["actor_id"], r["client_id"], r["outcome"], r["access_basis"], r["resource"])
        for r in rows
    ] == [
        (
            str(agency.actors["editor"].user_id),
            agency.c1,
            "success",
            "grant",
            "/api/v1/clients/{client_id}",
        ),
        (
            str(agency.actors["editor"].user_id),
            agency.c2,
            "denied",
            None,
            "/api/v1/clients/{client_id}",
        ),
        (
            str(agency.actors["owner"].user_id),
            agency.c2,
            "success",
            "owner",
            "/api/v1/clients/{client_id}/brand-profile",
        ),
    ]
    assert all(
        r["actor_kind"] == "user"
        and r["organization_id"] == agency.org
        and r["method"] == "GET"
        and r["request_id"]
        for r in rows
    )
