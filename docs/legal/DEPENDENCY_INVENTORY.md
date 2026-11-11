# Dependency and licence inventory

- **Created:** 2026-11-11, by owner authorization (licensing decision D2, condition 3).
- **Decision numbers:** [M2A-DECISION-REGISTER.md](../decisions/M2A-DECISION-REGISTER.md).
- This is an engineering record, not a legal opinion.

## Scope

This inventory lists every **direct runtime dependency** of the two applications:

- `apps/api`: `[project].dependencies` in `apps/api/pyproject.toml`;
- `apps/web`: `dependencies` in `apps/web/package.json`.

Development and test tooling (for example pytest, ruff, ESLint, Vitest, TypeScript, Vite) is not
listed, because it never runs in production and is never delivered to users. Transitive
dependencies are **not listed**, but they are **not exempt from licence review** (see the rules).

## Rules

1. **Same-commit updates.** Every addition, removal or version change of a direct runtime
   dependency updates this inventory in the same commit. This complements AGENTS.md rule 7, which
   already requires a stated reason for every new dependency.
2. **Transitive review.** When a runtime dependency is added or updated, its **resolved transitive
   runtime dependencies** (from `uv.lock` or `package-lock.json`) are reviewed for licence and
   copyleft implications **before approval**, and the result is stated in the change's report.
3. **Copyleft needs an owner decision.** Any newly introduced copyleft dependency, **direct or
   transitive**, requires an owner licensing decision **before installation**.
4. **Distribution.** If any software is ever distributed beyond the hosted service (Docker images,
   executables, on-premise installations or other copies given to customers), every copyleft entry
   is reviewed for distribution compliance first. For Dramatiq this is D2 condition 4.
5. **No generator yet.** A full transitive inventory or an automated licence scanner is not part of
   this document. Introducing one would be a separate decision (a new tool is a new dependency).

## Columns

- **Declared / Locked:** the specifier in the manifest and the exact version resolved in the
  lockfile (`uv.lock`, `package-lock.json`), as of the date above.
- **Licence:** SPDX identifier from the package's own metadata (Python distribution metadata;
  npm `package.json` `license`).
- **Delivered to users:** whether the package reaches users' machines. The backend runs only on
  Larkova's hosted servers (**no**). The frontend production bundle is downloaded by users'
  browsers (**yes**), which is a form of distribution for those packages; see the follow-up below.

## Backend (`apps/api`)

| Package | Declared | Locked | Licence | Copyleft | Delivered to users | Decision | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| fastapi | `>=0.162,<1.0` | 0.162.4 | MIT | no | no | pre-M2a (M0/M1) | |
| uvicorn | `[standard]>=0.54,<1.0` | 0.54.0 | BSD-3-Clause | no | no | pre-M2a (M0/M1) | `standard` extra |
| pydantic | `>=2.14,<3.0` | 2.14.3 | MIT | no | no | pre-M2a (M0/M1) | |
| pydantic-settings | `>=2.16,<3.0` | 2.16.2 | MIT | no | no | pre-M2a (M0/M1) | |
| sqlalchemy | `[asyncio]>=2.1,<2.2` | 2.1.8 | MIT | no | no | pre-M2a (M0/M1) | `asyncio` extra |
| asyncpg | `>=0.32,<1.0` | 0.32.0 | Apache-2.0 | no | no | pre-M2a (M0/M1) | |
| alembic | `>=1.20,<2.0` | 1.20.1 | MIT | no | no | pre-M2a (M0/M1) | |
| redis | `>=8.1,<9.0` | 8.1.0 | MIT | no | no | pre-M2a (M0/M1) | |
| argon2-cffi | `>=25.1,<26` | 25.1.0 | MIT | no | no | pre-M2a (M1, ADR-004) | |
| email-validator | `>=2.3,<3` | 2.3.0 | Unlicense | no | no | pre-M2a (M1, ADR-004) | |

### Planned: Dramatiq (added in Stage 1, not installed yet)

| Package | Declared | Locked | Licence | Copyleft | Delivered to users | Decision | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| dramatiq | `[redis]==2.2.1` (planned) | to be recorded in Stage 1 | LGPL-3.0-or-later | **yes (weak)** | no (hosted SaaS only) | **D2**, approved 2026-11-11 with conditions 1–5 | ADR-008. Licence text: retained in the installed package's licence files; their location is recorded in Stage 1. Transitive review required by rule 2 (C4). |

D2 conditions, binding for this entry (full text in ADR-008 "Licensing decision (D2)"): (1) never
modified, forked, patched or vendored; (2) exact version pinned, and its licence text and copyright
notices retained (package-provided licence files are never stripped from hosted environments or
images); (3) listed here, in the commit that adds it; (4) a separate LGPL distribution-compliance
review before any copy is distributed to customers; (5) no change of deployment model is implied.

## Frontend (`apps/web`)

| Package | Declared | Locked | Licence | Copyleft | Delivered to users | Decision | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @fontsource-variable/manrope | `^5.3.0` | 5.3.0 | OFL-1.1 | no | yes | pre-M2a (M0/M1) | font files in the bundle |
| @tanstack/react-query | `^5.107.1` | 5.107.1 | MIT | no | yes | pre-M2a (M0/M1) | |
| class-variance-authority | `^0.7.1` | 0.7.1 | Apache-2.0 | no | yes | pre-M2a (M0/M1) | |
| clsx | `^2.1.1` | 2.1.1 | MIT | no | yes | pre-M2a (M0/M1) | |
| lucide-react | `^1.71.0` | 1.71.0 | ISC | no | yes | pre-M2a (M0/M1) | |
| openapi-fetch | `^0.17.0` | 0.17.0 | MIT | no | yes | pre-M2a (M1, ADR-007) | |
| react | `^19.3.1` | 19.3.1 | MIT | no | yes | pre-M2a (M0/M1) | |
| react-dom | `^19.3.1` | 19.3.1 | MIT | no | yes | pre-M2a (M0/M1) | |
| react-router | `^8.5.1` | 8.5.1 | MIT | no | yes | pre-M2a (M0/M1) | |
| tailwind-merge | `^3.7.0` | 3.7.0 | MIT | no | yes | pre-M2a (M0/M1) | |

## Open follow-ups

| ID | Follow-up | Status |
| --- | --- | --- |
| FU-1 | **Frontend licence notices.** Verify that the production frontend distribution (the browser bundle and its assets) preserves the third-party licence and copyright notices that the licences above require (for example MIT, ISC, Apache-2.0 and OFL-1.1 notice requirements). Not yet verified. | Open (owner, 2026-11-11). Does not block D2; must be resolved, not silently dropped. |
