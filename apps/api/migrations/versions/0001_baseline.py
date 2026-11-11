"""Baseline revision.

Intentionally empty: M0 defines no domain tables. Applying this revision proves the
migration pipeline works end-to-end (Alembic creates and stamps `alembic_version`).
Domain tables arrive in later milestones, each in its own revision.

Revision ID: 0001
Revises:
Create Date: 2026-11-10
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
