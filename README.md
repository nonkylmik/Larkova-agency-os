# Larkova Agency OS

**Intelligent Growth. Engineered.**

Larkova is an AI-native advertising and marketing agency. **Larkova Agency OS** is the
proprietary platform it runs on: a multi-agent operating system in which specialised
AI employees (research, strategy, creative, content, advertising, analytics and sales)
do the agency's work under human supervision, across multiple clients, from one
central dashboard.

> **Current status: Milestone M0 (project foundation).** What exists today is the
> platform skeleton: a running API with health checks, database and cache connectivity,
> migrations, a dashboard shell, Docker environment, CI, and architecture documentation.
> **No AI agents, client management, campaigns or integrations exist yet.** The dashboard
> labels every unbuilt area as a placeholder. See the [roadmap](docs/ROADMAP.md).

## Vision

- Run a full-service agency through AI employees that are permissioned, auditable and cost-tracked.
- Keep humans in control: every externally visible or spend-related action requires approval.
- Serve many clients with strict data isolation.
- Stay provider-agnostic across AI model vendors.

## Technology stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, TypeScript 6, Vite 8, Tailwind CSS 4, shadcn/ui pattern, React Router 8, TanStack Query 5, Vitest 5, ESLint 10 |
| Backend | Python 3.13 (≥ 3.12 supported), FastAPI, Pydantic v2, SQLAlchemy 2.1 (async, asyncpg), Alembic, Pytest, Ruff, uv |
| Data | PostgreSQL 18, Redis 8 |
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

## Docker startup

```bash
docker compose up --build -d --wait
```

This starts PostgreSQL and Redis, runs migrations once (`migrate` service), then starts the
API and the web app. `--wait` returns when every service is healthy.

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
| `POSTGRES_HOST/PORT/DB/USER/PASSWORD` | Database connection (also initialises the postgres container) |
| `REDIS_URL` | Redis connection |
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

M0 contains only an empty baseline revision (`0001`). Domain tables arrive in later milestones.

## Tests and checks

```bash
# Backend (from apps/api)
uv run ruff check .
uv run ruff format --check .
uv run pytest                                   # unit tests (integration tests skipped)
LARKOVA_INTEGRATION_TESTS=1 uv run pytest       # unit + integration (needs postgres & redis)

# Backend inside Docker
docker compose exec -e LARKOVA_INTEGRATION_TESTS=1 api pytest

# Frontend (from apps/web)
npm run lint
npm run typecheck
npm test
npm run build

# Everything CI runs (except the security job), from the repo root
./scripts/check.sh                 # add --integration with the stack running
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the backend checks
against PostgreSQL and Redis service containers, the frontend checks, migration
reversibility, gitleaks secret scanning, `pip-audit`, `npm audit` (fails on high or
critical) and Compose validation.

## API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/health` | Liveness: the API process is running |
| GET | `/api/v1/health/ready` | Readiness: PostgreSQL and Redis reachable (`503` if not) |
| GET | `/api/v1/system/info` | Public name, version, API version, environment |

See [docs/api/README.md](docs/api/README.md) for conventions and response formats.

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
