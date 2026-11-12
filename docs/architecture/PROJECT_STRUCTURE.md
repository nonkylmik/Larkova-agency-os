# Project Structure

> Status: M1. "Reserved" means the location and responsibility are defined but no code exists yet.

```
larkova-agency-os/
├── apps/
│   ├── api/                      FastAPI backend (Python, uv)
│   │   ├── app/
│   │   │   ├── main.py           Application factory (uvicorn app.main:create_app --factory)
│   │   │   ├── cli.py            Operator commands: bootstrap-owner, issue-setup-link
│   │   │   ├── openapi.py        Exports the API contract to docs/api/openapi.json
│   │   │   ├── api/              Router aggregation and version prefix (/api/v1)
│   │   │   ├── core/             Config, logging, errors, middleware, Origin check, identity
│   │   │   ├── database/         Base, models registry, sessions, transaction-local context,
│   │   │   │                     role bootstrap, security self-check
│   │   │   ├── modules/          Domain modules (see below)
│   │   │   ├── ai/               AI layer (reserved until M2)
│   │   │   └── workers/          Background worker (reserved until M2a)
│   │   ├── migrations/           Alembic environment and revisions
│   │   ├── tests/                unit/ (no infrastructure) and integration/ (real PG + Redis)
│   │   ├── alembic.ini
│   │   ├── Dockerfile            Targets: dev, production
│   │   └── pyproject.toml / uv.lock
│   └── web/                      React dashboard (TypeScript, Vite)
│       ├── src/
│       │   ├── app/              App root, router/routes, navigation config, query client, runtime config
│       │   ├── components/       Shared components; ui/ holds shadcn/ui-style primitives
│       │   ├── layouts/          AppLayout, Sidebar, Topbar
│       │   ├── pages/            Route-level pages (dashboard/ holds dashboard-only parts)
│       │   ├── hooks/            TanStack Query hooks (server state)
│       │   ├── services/         Typed API client and endpoint functions
│       │   ├── generated/        API types generated from docs/api/openapi.json (never edited)
│       │   ├── types/            Aliases over the generated contract
│       │   └── lib/              Utilities (cn) — shadcn/ui convention
│       ├── tests/                Vitest + Testing Library
│       ├── public/               Static assets (favicon)
│       ├── Dockerfile            Target: dev
│       └── package.json / package-lock.json
├── agents/                       AI employee definitions by department (reserved, M2c+)
├── packages/                     Shared packages (reserved; see each README)
├── infrastructure/               docker/redis/ (Redis ACL start-up, in use); deployment, monitoring, ops (reserved, M7)
├── secrets/                      Local secret files (git-ignored except README.md)
├── docs/                         Architecture, ADRs, roadmap, API, security, business, agents
├── scripts/check.sh              Runs all CI checks locally
├── .github/                      CI workflow, Dependabot
├── docker-compose.yml            Local stack: postgres, redis, migrate, api, web
├── .env.example                  Documented configuration (copy to .env)
├── .gitleaks.toml                Secret-scan configuration
├── AGENTS.md / CLAUDE.md         Rules for AI agents and contributors
└── README.md
```

## Backend modules (`apps/api/app/modules`)

| Module | Responsibility | Status |
| --- | --- | --- |
| `system` | Health, readiness, system info | **Implemented (M0)** |
| `auth` | Users, organizations, memberships, sessions, setup links, permissions, members API | **Implemented (M1)** |
| `clients` | Clients, access grants, brand profiles, the client authorization gate | **Implemented (M1)** |
| `audit` | Append-only audit log writer and read API | **Implemented (M1)** |
| `tasks` | Durable tasks, task events, queueing | Reserved (M2a) |
| `workforce` | Agent instances per client, status, history | Reserved (M2c/M3) |
| `approvals` | Human approval checkpoints and workflows | Reserved (M2c/M5) |
| `creatives` | Creative assets and versions | Reserved (M4) |
| `campaigns` | Campaign planning and lifecycle | Reserved (M5) |
| `analytics` | Performance, usage and cost reporting | Reserved (M5) |
| `integrations` | External platform connections (only module calling platform SDKs) | Reserved (M5) |
| `sales` | Agency lead generation and pipeline | Reserved (M6) |

Each module grows into `router.py`, `schemas.py`, `service.py`, `repository.py` and
`models.py` as needed (see SYSTEM_ARCHITECTURE §2). Reserved modules contain only an
`__init__.py` docstring describing their responsibility.

## AI layer (`apps/api/app/ai`)

`providers`, `registry`, `runtime`, `orchestrator`, `memory`, `tools`, `evaluation`.
All reserved; responsibilities in SYSTEM_ARCHITECTURE §6.

## Deviations from the M0 brief

| Brief | Implemented | Reason |
| --- | --- | --- |
| Module list under `app/modules` | Added `system` module | Health, readiness and system info needed a home; it is not a business domain. |
| — | Added `app/api/` and `app/core/redis.py` | Router aggregation and versioning; Redis client factory (cross-cutting). |
| `apps/web/src/stores/` (Zustand) | Not created; Zustand not installed | No shared client state exists yet (server state lives in TanStack Query; the mobile drawer state is local). Adding it now would be an unnecessary dependency. Introduce it when a real need appears. |
| — | Added `apps/web/src/lib/` | shadcn/ui convention for the `cn()` helper (`@/lib/utils`). |
| shadcn/ui | Components hand-written in shadcn style with `components.json` | Avoids running the interactive CLI; the `shadcn` CLI can add further components later. |
| `infrastructure/docker`, `deployment`, `monitoring`, `scripts` | Only `infrastructure/README.md` | Git does not track empty directories; nothing belongs there yet. Dockerfiles live next to each app (`apps/*/Dockerfile`), which keeps the build context and `.dockerignore` simple. |
| `packages/*` | README only in each | No second consumer exists yet; see each README for when it gets populated. |
| Python 3.12+ | Python 3.13 in Docker, CI and `.python-version`; `requires-python >=3.12` | Current stable; 3.12 remains supported. |
| — | uv as Python package manager | Fast, lockfile-based, reproducible installs. |
| SQLAlchemy driver | asyncpg (single driver for app and Alembic) | psycopg's async mode does not work on Windows' default event loop; asyncpg works on all platforms. |
| TypeScript | Pinned to exactly 5.9.3 | The newest version every tool officially supports: `openapi-typescript` 7.x declares a `^5` peer range and `typescript-eslint` supports < 6.1. Pinning removed the earlier npm `overrides` workaround. Revisit when `openapi-typescript` ships TypeScript 6/7 support (owner decision, 2026-11-11). |
| `audit` module | New module (not in the M0 list) | Audit is cross-cutting and owned by neither auth nor clients. |
| Members API | Lives in `modules/auth/members.py` | Membership is part of the identity model (ADR-003). |
| Generated types location | `apps/web/src/generated/` | ADR-007 (single consumer; avoids workspaces). |
| `pytest-asyncio` | Dev dependency | Async database tests without hand-written event-loop plumbing. |
| Integration test database | Always `<POSTGRES_DB>_test` | Tests truncate tables; development data must never be touched. |
| `alembic.ini` | No `timezone` setting | Windows lacks the IANA timezone database; it only affected comment dates. |
| — | `httpx2` instead of `httpx` as test client | Starlette 1.10 deprecates `httpx` for its TestClient. |
