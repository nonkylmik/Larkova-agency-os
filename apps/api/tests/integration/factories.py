"""Seed data for integration tests, written as the bootstrap admin (bypasses RLS)."""

import uuid
from dataclasses import dataclass

from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.modules.auth.crypto import hash_password
from app.modules.auth.models import Organization, OrganizationMembership, User
from app.modules.clients.models import BrandProfile, Client, ClientAccessGrant

DEFAULT_PASSWORD = "test-only-correct-horse-not-a-secret"


_DEFAULT_HASH: list[str] = []


async def _default_hash() -> str:
    """Hash the shared test password once per run (Argon2id is deliberately slow)."""
    if not _DEFAULT_HASH:
        _DEFAULT_HASH.append(await hash_password(DEFAULT_PASSWORD))
    return _DEFAULT_HASH[0]


@dataclass
class Seeded:
    organization_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    password: str = DEFAULT_PASSWORD


async def create_organization(admin: AsyncEngine, name: str = "Larkova") -> uuid.UUID:
    org_id = uuid.uuid4()
    async with AsyncSession(admin) as db, db.begin():
        db.add(Organization(id=org_id, name=name, slug=f"{name.lower()}-{org_id.hex[:6]}"))
    return org_id


async def create_user(
    admin: AsyncEngine,
    email: str,
    *,
    organization_id: uuid.UUID | None = None,
    role: str | None = "owner",
    password: str | None = DEFAULT_PASSWORD,
    status: str = "active",
    password_hash: str | None = None,
) -> Seeded:
    user_id = uuid.uuid4()
    if password_hash is None and password == DEFAULT_PASSWORD:
        password_hash = await _default_hash()
    hashed = password_hash or (await hash_password(password) if password else None)
    async with AsyncSession(admin) as db, db.begin():
        db.add(
            User(
                id=user_id,
                email=email.lower(),
                display_name=email.split("@")[0],
                password_hash=hashed,
                status=status,
            )
        )
        await db.flush()
        if organization_id is not None and role is not None:
            db.add(
                OrganizationMembership(organization_id=organization_id, user_id=user_id, role=role)
            )
    return Seeded(organization_id or uuid.uuid4(), user_id, email.lower(), password or "")


async def create_client(
    admin: AsyncEngine, organization_id: uuid.UUID, name: str, *, with_profile: bool = True
) -> uuid.UUID:
    client_id = uuid.uuid4()
    async with AsyncSession(admin) as db, db.begin():
        db.add(
            Client(
                id=client_id,
                organization_id=organization_id,
                name=name,
                slug=f"{name.lower().replace(' ', '-')}-{client_id.hex[:6]}",
            )
        )
        await db.flush()
        if with_profile:
            db.add(
                BrandProfile(
                    organization_id=organization_id,
                    client_id=client_id,
                    positioning=f"{name} positioning",
                )
            )
    return client_id


async def grant(
    admin: AsyncEngine,
    organization_id: uuid.UUID,
    client_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str = "client_viewer",
) -> None:
    async with AsyncSession(admin) as db, db.begin():
        db.add(
            ClientAccessGrant(
                organization_id=organization_id, client_id=client_id, user_id=user_id, role=role
            )
        )


async def execute(admin: AsyncEngine, sql: str, **params: object) -> None:
    async with admin.begin() as conn:
        await conn.execute(text(sql), params)


async def fetch(admin: AsyncEngine, sql: str, **params: object) -> list[dict[str, object]]:
    async with admin.connect() as conn:
        return [dict(row._mapping) for row in (await conn.execute(text(sql), params))]


def login(client: TestClient, email: str, password: str = DEFAULT_PASSWORD) -> Response:
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def csrf_headers(login_response: Response) -> dict[str, str]:
    return {"X-CSRF-Token": login_response.json()["csrf_token"]}
