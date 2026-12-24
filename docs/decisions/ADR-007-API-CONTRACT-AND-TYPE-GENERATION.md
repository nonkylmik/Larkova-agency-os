# ADR-007: API contract and generated TypeScript types

- **Status:** Accepted (owner approval 2026-11-11, including `openapi-fetch`)
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (changes where generated types live; see "Location")

## Context

M0 has hand-written frontend types mirroring three endpoints. M1 adds roughly 20 endpoints
(auth, users, memberships, clients, grants, brand profiles, audit). Hand-maintained types would
drift from the backend. The owner approved generating TypeScript from FastAPI's OpenAPI schema.

## Decision

### Pipeline

```
FastAPI app ──export──▶ docs/api/openapi.json ──openapi-typescript──▶ apps/web/src/generated/api.ts
   (backend)            (committed contract)                        (committed, never edited by hand)
```

1. **Export without a running server:** `uv run python -m app.openapi` builds the app with
   inert settings and writes `docs/api/openapi.json` (sorted keys, stable output).
2. **Generate types:** `npm run generate:api` runs `openapi-typescript` on that file.
3. **Typed client:** `openapi-fetch` (0.17; one type-only dependency) consumes the generated
   `paths` type, so URL, path parameters, query, body and response are all type-checked at
   each call site. Our existing `api-client` becomes middleware on it: base URL,
   `credentials: "same-origin"`, `X-CSRF-Token` on unsafe methods, and the error envelope →
   `ApiError` mapping.
4. **Both artifacts are committed.** API changes appear in pull-request diffs as contract changes.

### CI checks (fail the build)

1. **Schema matches backend:** re-export the OpenAPI schema → `git diff --exit-code docs/api/openapi.json`.
2. **Types match schema:** regenerate types → `git diff --exit-code apps/web/src/generated/`.
3. **Frontend works with those types:** type check, Vitest and the production build run against
   the committed generated types (existing frontend job).

### Backend contract rules

- Every route has an explicit `response_model` and a stable `operation_id`
  (`{tag}_{function_name}`, enforced by a custom `generate_unique_id_function`).
- Documented error responses reference a shared `ErrorEnvelope` schema.
- No `dict`/`Any` responses on public endpoints. A test fails if a route lacks a response model.

### Location

Generated code lives in `apps/web/src/generated/`, not in `packages/shared-types` as
README/PROJECT_STRUCTURE anticipated. Reasons: the web container only mounts `apps/web`,
Vite and `tsc` resolve it without npm workspaces or a repo-root Docker build context, and there
is one consumer. `packages/shared-types` stays reserved until a second consumer exists (same
reasoning as `packages/design-system`). The README is updated accordingly.

### New dependencies

- `openapi-typescript` 7.x (dev dependency: code generation only).
- `openapi-fetch` (runtime; small, with one type-only dependency, `openapi-typescript-helpers`).
  Its bundle cost is measured in the M1 build report; justification above, alternative below.

## Alternatives considered

| Option | Why not |
| --- | --- |
| Hand-written types | Drift; no compile-time detection of backend changes. |
| `openapi-typescript` types only, keep hand-written fetch wrappers | One dependency fewer, but the actual requests (paths, parameters, bodies) would not be type-checked. Rejected by the owner in favour of `openapi-fetch`. |
| Full client generators (orval, openapi-generator, hey-api) | Larger generated surface and more runtime code than needed; React Query hooks stay hand-written and readable. |
| Runtime response validation (zod) | The backend is trusted and already validates responses with Pydantic; it adds bundle size and duplicate schemas. |
| npm workspaces with `packages/shared-types` now | Requires a repo-root build context and workspace tooling for a single consumer. |

## Consequences

- Backend changes that alter the contract fail CI until the schema and types are regenerated and committed.
- Frontend type errors surface immediately when an endpoint changes shape.
- `apps/web/src/types/api.ts` (M0 hand-written types) is removed once the generated types replace it.
