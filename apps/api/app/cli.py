"""Operator commands (ADR-004 bootstrap procedure).

    python -m app.cli bootstrap-owner --org-name "Larkova" --email owner@example.com
    python -m app.cli issue-setup-link --email owner@example.com

Setup links are printed to this terminal only. They are never logged.
"""

import argparse
import asyncio
import re
import sys
import uuid

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.identity import ExecutionContext, Principal
from app.database.context import run_in_context
from app.database.session import create_engine, create_session_factory
from app.modules.audit.service import AuditEvent, RequestMeta, record
from app.modules.auth.models import (
    Organization,
    OrganizationMembership,
    PlatformBootstrap,
    User,
)
from app.modules.auth.setup_links import issue_setup_link


class CommandError(Exception):
    pass


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise CommandError("Organization name must contain letters or digits")
    return slug[:100]


def _normalize_email(email: str) -> str:
    try:
        return validate_email(email, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise CommandError(f"Invalid email address: {exc}") from None


async def bootstrap_owner(settings: Settings, org_name: str, email: str, display_name: str) -> str:
    email = _normalize_email(email)
    organization_id = uuid.uuid4()
    context = ExecutionContext(Principal.system("cli.bootstrap-owner", organization_id))
    engine = create_engine(settings)

    async def work(db: AsyncSession) -> str:
        if await db.get(PlatformBootstrap, 1) is not None:
            raise CommandError("An organization owner has already been bootstrapped; refusing.")
        if await db.scalar(select(User.id).where(User.email == email)) is not None:
            raise CommandError("A user with this email already exists; refusing.")
        organization = Organization(id=organization_id, name=org_name, slug=_slugify(org_name))
        user = User(id=uuid.uuid4(), email=email, display_name=display_name)
        db.add_all([organization, user])
        await db.flush()
        db.add(
            OrganizationMembership(organization_id=organization.id, user_id=user.id, role="owner")
        )
        # Fixed primary key: a concurrent or repeated bootstrap fails on this insert.
        db.add(PlatformBootstrap(id=1, organization_id=organization.id, owner_user_id=user.id))
        await db.flush()
        link = await issue_setup_link(db, user.id, settings, created_by_user_id=None)
        await record(
            db,
            AuditEvent.for_context(context, "org.bootstrap", "success", target_id=str(user.id)),
            RequestMeta(),
        )
        return link

    try:
        return await run_in_context(create_session_factory(engine), context, work)
    except IntegrityError:
        raise CommandError(
            "An organization owner has already been bootstrapped; refusing."
        ) from None
    finally:
        await engine.dispose()


async def reissue_setup_link(settings: Settings, email: str) -> str:
    """Only for users who have never set a password (no account takeover via the CLI)."""
    email = _normalize_email(email)
    context = ExecutionContext(Principal.system("cli.issue-setup-link", None))
    engine = create_engine(settings)

    async def work(db: AsyncSession) -> str:
        user = await db.scalar(select(User).where(User.email == email))
        if user is None:
            raise CommandError("No user with this email.")
        if user.password_hash is not None:
            raise CommandError("This user has already set a password; refusing.")
        if user.status != "active":
            raise CommandError("This user is disabled; refusing.")
        link = await issue_setup_link(db, user.id, settings, created_by_user_id=None)
        await record(
            db,
            AuditEvent.for_context(
                context, "auth.setup_link_issued", "success", target_id=str(user.id)
            ),
            RequestMeta(),
        )
        return link

    try:
        return await run_in_context(create_session_factory(engine), context, work)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser(
        "bootstrap-owner", help="Create the organization and its first owner"
    )
    boot.add_argument("--org-name", required=True)
    boot.add_argument("--email", required=True)
    boot.add_argument("--display-name", default="Owner")
    reissue = commands.add_parser(
        "issue-setup-link", help="Reissue a setup link (never-activated users)"
    )
    reissue.add_argument("--email", required=True)
    args = parser.parse_args(argv)

    settings = get_settings()
    try:
        if args.command == "bootstrap-owner":
            link = asyncio.run(
                bootstrap_owner(settings, args.org_name, args.email, args.display_name)
            )
        else:
            link = asyncio.run(reissue_setup_link(settings, args.email))
    except CommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    # Printed to the operator's terminal only; deliberately not logged.
    print("One-time setup link (valid 24 hours, single use). Hand it over securely:")
    print(link)
    return 0


if __name__ == "__main__":
    sys.exit(main())
