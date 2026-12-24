"""Client API schemas."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ClientRole = Literal["client_manager", "client_editor", "client_viewer"]
ListItem = Field(max_length=500)


class ClientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[a-z0-9-]+$")


class ClientUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ClientSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    status: str
    # Your client role, or null when you only see the directory entry (no data access).
    access_role: str | None
    access_basis: Literal["grant", "owner", "directory"]


class ClientDetail(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    status: str
    created_at: datetime
    updated_at: datetime
    access_role: str
    permissions: list[str]


class AccessGrantRequest(BaseModel):
    role: ClientRole


class AccessEntry(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    role: str
    basis: Literal["grant", "owner"]


class BrandProfileBody(BaseModel):
    positioning: str = Field(default="", max_length=5000)
    voice_and_tone: str = Field(default="", max_length=5000)
    audiences: list[str] = Field(default_factory=list, max_length=50)
    value_propositions: list[str] = Field(default_factory=list, max_length=50)
    forbidden_claims: list[str] = Field(default_factory=list, max_length=50)


class BrandProfile(BrandProfileBody):
    client_id: uuid.UUID
    version: int
    updated_at: datetime | None
