"""Request and response schemas for authentication."""

import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

from app.modules.auth.crypto import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH

# Upper bound on submitted passwords at login, so oversized input cannot be used to
# make hashing expensive. New passwords are bounded by the password policy.
_SUBMITTED_PASSWORD_MAX = 1024


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=_SUBMITTED_PASSWORD_MAX)


class SetupRequest(BaseModel):
    token: str = Field(min_length=20, max_length=128)
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)
    display_name: str | None = Field(default=None, min_length=1, max_length=200)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=_SUBMITTED_PASSWORD_MAX)
    new_password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)


class SessionUser(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str


class SessionOrganization(BaseModel):
    id: uuid.UUID
    name: str
    slug: str


class SessionResponse(BaseModel):
    user: SessionUser
    organization: SessionOrganization | None
    role: str | None
    permissions: list[str]
    csrf_token: str
    idle_expires_at: datetime
    absolute_expires_at: datetime
