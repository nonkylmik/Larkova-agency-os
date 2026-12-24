# Larkova Agency OS

**Intelligence behind every campaign.**

Larkova is an AI-native advertising and marketing agency. **Larkova Agency OS** is the
proprietary platform it runs on: a multi-agent operating system in which specialised
AI employees (research, strategy, creative, content, advertising, analytics and sales)
do the agency's work under human supervision, across multiple clients, from one
central dashboard.

> **Current status: in active development.** Milestone M1 (authentication, RBAC and client
> management) was accepted on 2026-11-11, and work on M2a (the task system) is under way.
>
> **Implemented (M1):** sign-in with server-side sessions, one-time setup links, organization
> members and roles, clients with brand profiles and per-client access grants, an append-only
> audit log, and client data isolation enforced by PostgreSQL row-level security as well as the
> API. The dashboard has since been redesigned in black and orange.
>
> **In progress (M2a):** the worker foundation is in the codebase: restricted Redis users, the
> task broker, the worker runtime and task timeouts. The worker service and the task system
> itself are not finished.
>
> **Not available yet:** AI agents, campaigns and integrations. The dashboard labels every
> unbuilt area as a placeholder. See the [roadmap](docs/ROADMAP.md).

## Coming next

The next big update is in active development. None of this is available yet:

- **AI agents:** specialised agents working across clients, under human supervision.
- **Chats:** conversations built into the platform.
- **New plan system:** a new way to handle plans in Larkova.
- **UI fixes and more:** interface improvements across the dashboard.
- **A secret update to the core:** still under wraps. The ambition is to change a big part of how
  marketing is done with today's SaaS providers.

## Vision

- Run a full-service agency through AI employees that are permissioned, auditable and cost-tracked.
- Keep humans in control: every externally visible or spend-related action requires approval.
- Serve many clients with strict data isolation.
- Stay provider-agnostic across AI model vendors.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, TypeScript 5.9, Vite 8, Tailwind CSS 4, shadcn/ui pattern, React Router 8, TanStack Query 5, openapi-fetch + generated types, Vitest 5, ESLint 10 |
| Backend | Python 3.13 (≥ 3.12 supported), FastAPI, Pydantic v2, SQLAlchemy 2.1 (async, asyncpg), Alembic, Argon2id (argon2-cffi), Pytest, Ruff, uv |
| Data | PostgreSQL 18 with forced row-level security, Redis 8 (rate limiting) |
| Infrastructure | Docker, Docker Compose, GitHub Actions |

## Repository architecture

```
apps/
  api/          FastAPI backend (modular monolith) + Alembic migrations
  web/          React dashboard
agents/         Declarative AI employee definitions by department (from M2c)
packages/       Shared types, design system, integration contracts (planned)
infrastructure/ Deployment, monitoring and ops tooling (planned)
docs/           Architecture, ADRs, roadmap, API, security, business
scripts/        Developer scripts (check.sh)
.github/        CI workflow and Dependabot
```

Details: [docs/architecture/PROJECT_STRUCTURE.md](docs/architecture/PROJECT_STRUCTURE.md).

## Prerequisites

- **Docker Desktop** (Compose v2) for the full stack.
- For running things outside Docker:
  - **uv** ≥ 0.12 (installs and manages Python 3.13 for the backend)
  - **Node.js** ≥ 22.13 (24 recommended) and npm
- Git Bash or another POSIX shell for `scripts/check.sh` on Windows.

## Local setup

```bash
git clone <repository-url> larkova-agency-os
cd larkova-agency-os
cp .env.example .env
```

`.env` is git-ignored. The defaults are **development-only** values; see
[Environment configuration](#environment-configuration).

Redis passwords are never in `.env`: create the two local secret files
`secrets/redis_ratelimit_password` and `secrets/redis_broker_password` as described in
[secrets/README.md](secrets/README.md) (git-ignored). Redis runs with access-control users only
(`ratelimit`, `broker`; the default user is disabled), and Redis and the API refuse to start
without them.

## Docker startup

```bash
docker compose up --build -d --wait
```

This starts PostgreSQL and Redis, creates the database roles and runs migrations once
(`migrate` service), then starts the API (connected as the least-privileged `larkova_app` role)
and the web app. `--wait` returns when every service is healthy.

### First run: create the owner account

```bash
docker compose exec api python -m app.cli bootstrap-owner \
  --org-name "Larkova" --email you@example.com --display-name "Your Name"
```

Open the printed one-time link (valid 24 hours, single use), choose your password, and you are
signed in at http://127.0.0.1:5173. Details: [docs/security](docs/security/README.md).

> Upgrading from an M0 checkout? Run `docker compose up --build -d --wait` once; the `migrate`
> service creates the new roles on your existing volume. Add the new variables from
> `.env.example` to your `.env` first.

| Service | URL | Notes |
| --- | --- | --- |
| Web dashboard | http://127.0.0.1:5173 | Vite dev server with hot reload; proxies `/api` to the API |
| API | http://127.0.0.1:8000/api/v1/health | Hot reload enabled |
| API docs (dev only) | http://127.0.0.1:8000/api/docs | Disabled when `APP_ENV=production` |
| PostgreSQL | 127.0.0.1:5432 | Bound to localhost only |
| Redis | 127.0.0.1:6379 | Bound to localhost only |

```bash
docker compose ps                 # status and health
docker compose logs -f api        # follow API logs
docker compose down               # stop
docker compose down -v            # stop and DELETE the database volume
```

### Running without Docker (optional)

Start only the data services in Docker, then run the apps on your machine:

```bash
docker compose up -d --wait postgres redis

# Terminal 1 — API
cd apps/api
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --reload --port 8000

# Terminal 2 — web
cd apps/web
npm ci
npm run dev
```

## Environment configuration

All configuration is read from environment variables; when running outside Docker, the
API and web app read the repository-root `.env`. Every variable is documented in
[.env.example](.env.example).

| Variable | Purpose |
| --- | --- |
| `APP_ENV` | `development`, `test`, `staging` or `production` (production disables API docs) |
| `LOG_LEVEL`, `LOG_FORMAT` | Logging verbosity; `console` or `json` output |
| `CORS_ALLOWED_ORIGINS` | Comma-separated browser origins allowed to call the API directly |
| `POSTGRES_HOST/PORT/DB` | Database location |
| `POSTGRES_USER/PASSWORD` | Bootstrap administrator: creates roles; used by the `migrate` container and test fixtures only |
| `POSTGRES_MIGRATOR_PASSWORD` | `larkova_migrator` (owns the schema, runs Alembic) |
| `POSTGRES_APP_PASSWORD` | `larkova_app`: the only credential the API receives |
| `APP_ALLOWED_ORIGINS` | Origins allowed to send state-changing requests (CSRF Origin check) |
| `APP_PUBLIC_URL` | Web app URL used to build setup links |
| `SESSION_COOKIE_SECURE` | Must be `true` outside development/test (`false` only for local HTTP) |
| `SESSION_IDLE_MINUTES`, `SESSION_ABSOLUTE_HOURS` | Session lifetimes (30 min / 12 h) |
| `REDIS_URL` | Redis connection (never contains credentials) |
| `REDIS_USERNAME`, `REDIS_RATELIMIT_PASSWORD_FILE` | Redis ACL user of the rate limiter and the **path** to its password file (see `secrets/README.md`) |
| `TASK_BROKER_HOST`, `_PORT`, `_DB`, `_USERNAME`, `_PASSWORD_FILE` | Task broker (Dramatiq, Redis user `broker`); the password file is read only when a broker is created, never by the API |
| `WORKER_THREADS`, `WORKER_STATEMENT_TIMEOUT_MS`, `WORKER_IDLE_IN_TRANSACTION_TIMEOUT_MS` | Worker runtime (no worker service yet): concurrent actors (pool = threads × 2) and the per-connection database limits applied to every worker connection, never to the shared role |
| `READINESS_TIMEOUT_SECONDS` | Timeout for each dependency check |
| `API_PORT`, `WEB_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT` | Host port mappings for Compose |
| `VITE_API_BASE_URL` | API base path used by the browser (exposed to the bundle; never put secrets in `VITE_*`) |
| `API_PROXY_TARGET` | Where the Vite dev server proxies `/api` (config-time only) |
| `WEB_DEV_POLLING` | Force file polling for hot reload on bind mounts |

Use `127.0.0.1` rather than `localhost` for host-side connections. On Windows,
`localhost` resolves to IPv6 first and the containers listen on IPv4 only.

## Database migrations

Migrations are managed with Alembic in `apps/api/migrations`. The connection is built from
the same environment variables as the API (no URL in `alembic.ini`).

```bash
# Inside Docker
docker compose exec api alembic upgrade head
docker compose exec api alembic current
docker compose exec api alembic revision --autogenerate -m "add clients table"
docker compose exec api alembic downgrade -1

# On the host (from apps/api)
uv run alembic upgrade head
```

Migrations run as `larkova_migrator`. Run `python -m app.database.bootstrap` (admin credentials)
first on a new database. Revisions: `0001` baseline, `0002` identity/client/audit tables,
`0003` bootstrap singleton, `0004` row-level security.

## Tests and checks

```bash
# Backend (from apps/api)
uv run ruff check .
uv run ruff format --check .
uv run pytest                                   # unit tests (integration tests skipped)
LARKOVA_INTEGRATION_TESTS=1 uv run pytest       # unit + integration (needs postgres & redis)
uv run python -m app.openapi --check             # API contract up to date

# Backend inside Docker (the secrets are mounted for this run only; `migrate` has none)
docker compose run --rm -e LARKOVA_INTEGRATION_TESTS=1 -e TASK_BROKER_HOST=redis -e TASK_BROKER_PASSWORD_FILE=/run/secrets/redis_broker_password -v ./secrets:/run/secrets:ro migrate pytest

# Frontend (from apps/web)
npm run generate:api      # regenerate src/generated/api.ts from docs/api/openapi.json
npm run lint
npm run typecheck
npm test
npm run build

# Everything CI runs (except the security job), from the repo root
./scripts/check.sh                 # add --integration with the stack running
```

Integration tests always run against a separate `<POSTGRES_DB>_test` database (created,
bootstrapped and migrated automatically) because they truncate tables.

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the backend checks
against a PostgreSQL service container and a Redis started with ACL users in a dedicated step
(throwaway passwords generated per run), the frontend checks, migration
reversibility, gitleaks secret scanning, `pip-audit`, `npm audit` (fails on high or
critical) and Compose validation.

## API

Contract: [docs/api/openapi.json](docs/api/openapi.json). Reference and conventions (sessions,
CSRF, error codes, every endpoint): [docs/api/README.md](docs/api/README.md).

## Development workflow

Rules for humans and AI agents are in [AGENTS.md](AGENTS.md). In short:

1. Branch from `main` (`feature/…`, `fix/…`, `docs/…`, `chore/…`). Never commit to `main` directly.
2. Stay inside the current milestone; ask before going beyond it.
3. Add tests with every meaningful change; run all checks.
4. Update docs and ADRs when architecture changes.
5. Open a pull request. Merges and deployments require owner approval.

## Documentation

- [Roadmap](docs/ROADMAP.md)
- [System architecture](docs/architecture/SYSTEM_ARCHITECTURE.md)
- [Project structure](docs/architecture/PROJECT_STRUCTURE.md)
- [Data architecture](docs/architecture/DATA_ARCHITECTURE.md)
- [Security architecture](docs/architecture/SECURITY_ARCHITECTURE.md)
- [Architecture decision records](docs/decisions/README.md)
