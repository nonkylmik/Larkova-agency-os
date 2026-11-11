# Security Architecture

> **Authoritative M1 decisions (accepted 2026-11-11):** where this document differs, ADR-003 to
> ADR-006 govern: [identity model](../decisions/ADR-003-IDENTITY-AND-ACCESS-MODEL.md),
> [authentication and sessions](../decisions/ADR-004-AUTHENTICATION-AND-SESSIONS.md),
> [authorization and audit](../decisions/ADR-005-AUTHORIZATION-RBAC-AND-AUDIT.md),
> [client isolation with mandatory RLS](../decisions/ADR-006-CLIENT-DATA-ISOLATION.md).
> This document is rewritten to match during M1 implementation.
>
> Status: M0. Items are marked **[M0]** (implemented now) or **[planned: Mx]**.

## 1. Principles

- **Secure by default.** New endpoints are authenticated and authorised unless explicitly public.
- **Least privilege** for users, services, agents and tools.
- **Defence in depth.** UI checks are convenience; the API is the enforcement point.
- **Nothing sensitive in responses, logs or the repository.**
- **Humans approve consequential actions.** No AI action that spends money, publishes,
  or contacts a third party happens without an approval record.

## 2. Authentication [planned: M1]

- Email + password for agency staff, with passwords hashed using Argon2id.
- Session strategy decided by ADR in M1. Default candidate: short-lived access token plus
  rotating refresh token in an `HttpOnly`, `Secure`, `SameSite` cookie, with CSRF protection.
- Account lockout / rate limiting on authentication endpoints.
- MFA and SSO evaluated before the commercial pilot (M8).

## 3. Authorization [planned: M1]

- RBAC: permissions are code-defined constants (e.g. `clients:read`, `approvals:decide`);
  roles map to permissions; checks are FastAPI dependencies on each route.
- Two scopes: **global** roles (agency-wide) and **client** roles via `client_memberships`.
- Every client-scoped request resolves a client context and verifies membership before
  any data access.

## 4. Client data isolation [planned: M1]

See [DATA_ARCHITECTURE.md §4](DATA_ARCHITECTURE.md#4-client-isolation-strategy). In summary:
`client_id` on every client-owned row, mandatory client context in repositories,
cross-client access tests, and optional PostgreSQL Row-Level Security as defence in depth.
AI memory and retrieval are client-isolated as well: an agent working for client A can
never retrieve client B's data.

## 5. Secrets management

- **[M0]** Configuration comes from environment variables (Pydantic Settings). Passwords are
  typed `SecretStr` and never printed, logged or returned.
- **[M0]** `.env` is git-ignored; only `.env.example` with development-only values is committed.
- **[M0]** Docker Compose refuses to start without required variables (`${VAR:?}`) and contains no credentials.
- **[M0]** CI runs secret scanning (gitleaks) on every push and pull request.
- **[planned: M2b]** Provider API keys and per-client integration credentials are held in a
  secrets store and referenced by pointer (`credential_ref`); the database never holds them in plaintext.
- **[planned: M7]** Cloud secrets manager; rotation procedures.

## 6. API security

- **[M0]** Strict input validation via Pydantic on every request.
- **[M0]** Uniform error envelope; unhandled exceptions return a generic message with a
  request ID. Stack traces, connection strings and hostnames are never returned.
- **[M0]** Readiness reports only `ok` / `unavailable` per dependency; the underlying
  error is logged server-side, not returned.
- **[M0]** CORS from an explicit origin allow-list (no wildcard with credentials).
- **[M0]** Baseline security headers (`X-Content-Type-Options`, `X-Frame-Options`,
  `Referrer-Policy`) on API responses.
- **[M0]** Interactive API docs (`/api/docs`) are disabled when `APP_ENV=production`.
- **[M0]** PostgreSQL and Redis host ports are bound to `127.0.0.1` in Docker Compose.
- **[planned: M1]** Rate limiting, request size limits, authentication on all non-public routes.
- **[planned: M7]** TLS everywhere, WAF, HSTS, CSP for the web bundle.

## 7. Audit logging [planned: M1]

Append-only `audit_logs` table recording actor, action, target, client, request ID and
time for security-relevant events: authentication, permission changes, client data changes,
approvals, integration connections, agent tool executions with external effect.
The application role has `INSERT`/`SELECT` but not `UPDATE`/`DELETE` on this table (enforced by
database grants in production).

## 8. AI tool permissions [planned: M2c]

- Each agent definition declares `allowed_tools` and `requires_approval_for`.
- The runtime is the only component that executes tools, and it checks every call against
  (a) the agent definition, (b) the client's agent-instance configuration, and (c) the
  tool's own risk classification (`read`, `write_internal`, `external_effect`, `spend`).
- `external_effect` and `spend` tools always require an approved `approvals` record.
- Every permission decision (allowed or denied) is recorded in the run's step log.
- Agents never receive raw credentials; tools resolve credentials server-side.

## 9. Prompt injection protection [planned: M2c onwards]

Any content an agent reads (web pages, client documents, emails, ad platform data,
other agents' outputs) is **untrusted data**.

- Instructions and untrusted content are kept in separate, clearly delimited message parts.
- Tool permissions are enforced by code, not by instructions, so an injected instruction
  cannot grant itself new tools.
- Outputs that feed other systems are schema-validated; free-text outputs that trigger
  actions are not accepted.
- High-risk actions require human approval regardless of the agent's reasoning.
- Content from one client is never placed in another client's context.
- Red-team test cases for injection are part of the evaluation suite (`app/ai/evaluation`).

## 10. Dependency and supply-chain security

- **[M0]** Minimal dependencies; lockfiles committed (`uv.lock`, `package-lock.json`).
- **[M0]** CI: `pip-audit` and `npm audit` for known vulnerabilities; Dependabot configuration for updates.
- **[M0]** Containers run as a non-root user.
