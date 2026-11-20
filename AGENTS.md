# AGENTS.md — Rules for AI coding agents and contributors

This file governs **every** AI agent (Claude Code, Codex, Copilot, others) and every human
contributor working in this repository. `CLAUDE.md` imports this file; this file is the
single source of truth.

## Authority

The **project owner** has final decision-making authority over scope, architecture,
merges, deployments and spending. Agents may independently inspect, plan, implement and
test work **inside the currently authorised milestone**. Anything else requires the
owner's explicit approval first.

## Mandatory rules

1. **Never commit directly to `main`.**
2. **Work on dedicated feature branches** (`feature/…`, `fix/…`, `docs/…`, `chore/…`).
3. **Never merge pull requests** without explicit owner approval.
4. **Never deploy** anywhere without explicit owner approval.
5. **Never delete or overwrite existing project files without inspecting them first.**
6. **Never expose credentials or API keys**: not in code, commits, logs, test fixtures, API responses, issues or chat.
7. **Never introduce unnecessary dependencies.** Every new dependency needs a reason stated in the PR.
8. **Never silently change architectural decisions.** Changes require a new or superseding ADR in `docs/decisions/`.
9. **Every meaningful backend feature requires tests** (pytest).
10. **Every meaningful frontend feature requires appropriate tests** (Vitest + Testing Library).
11. **Update documentation when architecture changes** (`docs/architecture/`, ADRs, README).
12. **Report modified files** at the end of every task.
13. **Report executed tests and their results**: the actual commands and the actual outcome.
14. **Identify incomplete functionality honestly.** Placeholders must be labelled as placeholders in code and UI.
15. **Never fabricate test results**, metrics, data or functionality.
16. **Ask before implementing functionality outside the current milestone.**

Also prohibited without explicit owner approval: pushing to remotes, creating external
accounts or infrastructure, purchasing services, publishing campaigns, contacting
prospects, and anything that incurs cost.

## Current milestone

**M1: Authentication, RBAC and client management** is **accepted and completed** (owner
acceptance 2026-11-11; accepted implementation commit `5ed42ad` on `feature/m1-identity-access`,
not yet merged to `main`). The conditions carried forward from M1 remain binding; see
[docs/ROADMAP.md](docs/ROADMAP.md#m1-acceptance-2026-11-11).

**M2a: Task system and execution records (no AI)**: planning complete; design accepted
(ADR-005 Amendment 2, ADR-006 Amendment 3, ADR-009; ADR-008 conditionally accepted pending evidence
C1–C5); Stage 1 execution plan approved. Decisions:
[docs/decisions/M2A-DECISION-REGISTER.md](docs/decisions/M2A-DECISION-REGISTER.md).

**Implementation is authorized one commit at a time.** Each Stage 1 commit (1.0, 1a–1d, the
Stage 1e commits 1e.0, 1e.1, 1e.2 and 1e.3, then 1f) and every later M2a stage needs the owner's
explicit authorization *for that commit*; Stage 1e is split into the documentation commit 1e.0 and
three implementation commits (1e.1 in-process runtime, 1e.2 process lifecycle, 1e.3 deployment),
each authorized separately (S1e-D13). After each commit,
stop and report for review before doing anything else. Approval of a design, a plan or a previous
commit never authorizes the next one. See [docs/ROADMAP.md](docs/ROADMAP.md) for the sequence and
exit criteria.

**Sequencing rule:** no AI agent runtime or AI employee is built before identity/permissions
and client context (M1) and the task system with execution records (M2a) exist.

## Architecture rules (summary)

Full detail: [docs/architecture/SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md).

- **Modular monolith.** Backend domain code lives in `apps/api/app/modules/<module>/`.
  Modules talk to each other through service functions, never through each other's
  models or repositories.
- **Layering:** `router` (HTTP) → `service` (business rules) → `repository` (DB) → `models`.
  Routers contain no business logic. `app/core` contains no business logic.
- **Validation:** every request and response body is a Pydantic model.
- **Errors:** raise `AppError` subclasses; never return stack traces, hostnames or connection strings.
- **Database:** schema changes only through Alembic migrations. Client-owned tables carry `client_id`.
- **Configuration:** only through environment variables read by `app.core.config.Settings`.
  Secrets are `SecretStr`. Add every new variable to `.env.example` with a comment.
- **Frontend:** server state via TanStack Query hooks in `src/hooks`; API calls only via
  `src/services`; UI primitives in `src/components/ui` (shadcn/ui pattern).
- **External services:** only through `app/modules/integrations` or `app/ai/providers`, behind interfaces, with fakes for tests.
- **AI layer (`app/ai`)** stays empty until M2 is authorised.

## Workflow

1. Confirm the task is inside the current milestone; if not, ask.
2. Create a branch from `main`: `git switch -c feature/<short-description>`.
3. Inspect relevant code and docs before changing anything.
4. Implement with tests. Keep changes focused.
5. Run **all** checks (below) and fix failures you introduced.
6. Commit with clear messages (Conventional Commits style: `feat:`, `fix:`, `docs:`, `chore:`, `test:`, `refactor:`).
7. Report (see below). Do not push or merge unless the owner asks.

## Commands

```bash
# Full stack (Docker Desktop)
cp .env.example .env              # first time only
docker compose up --build -d --wait
docker compose down               # stop (add -v to also delete the database volume)

# Backend (apps/api)
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pytest                                          # unit tests
LARKOVA_INTEGRATION_TESTS=1 uv run pytest              # + integration (uses <POSTGRES_DB>_test)
docker compose run --rm -e LARKOVA_INTEGRATION_TESTS=1 -e TASK_BROKER_HOST=redis -e TASK_BROKER_PASSWORD_FILE=/run/secrets/redis_broker_password -v ./secrets:/run/secrets:ro migrate pytest   # inside a container
uv run python -m app.database.bootstrap                # create/refresh DB roles (admin creds)
uv run python -m app.openapi                           # re-export docs/api/openapi.json
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "describe change"

# Frontend (apps/web)
npm ci
npm run generate:api                                   # regenerate types from the contract
npm run lint && npm run typecheck && npm test && npm run build

# Everything
./scripts/check.sh
```

## Definition of done

- [ ] Inside the authorised milestone.
- [ ] Tests added/updated; all checks pass locally.
- [ ] No secrets, no fabricated data, placeholders clearly labelled.
- [ ] Docs/ADRs updated if behaviour or architecture changed.
- [ ] `.env.example` updated for any new configuration.

## Report format (end of every task)

1. **Summary**: what was done and why.
2. **Modified files**: list.
3. **Tests executed**: exact commands and results (pass/fail counts).
4. **Incomplete / known issues**: honest list.
5. **Decisions needing owner input**, if any.
