"""Declarative base shared by all ORM models.

The naming convention gives every constraint and index a deterministic name,
which keeps Alembic autogenerate output stable and migrations reversible.
"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# Domain models are imported here as they are introduced, so that Alembic's
# autogenerate sees the complete metadata. M0 intentionally has no models.
