# Security Architecture

> Status: **M1 implemented.** Items are marked **[M0]**, **[M1]** (implemented) or
> **[planned: Mx]**. The binding decisions are in ADR-003 to ADR-006; this document summarises
> them and records where each control lives and how it is tested.

## 1. Principles

- **Secure by default.** Every route requires authentication unless it is on an explicit public
  allow-list; a test fails if a route has neither (ADR-005).
- **Least privilege** for users, database roles, services and (later) agents.
- **Defence in depth.** The UI only hides what the API forbids; the API authorises; the database
  enforces row-level security independently.
- **Fail closed.** Missing or invalid identity, client context, permissions or database
  security context means the operation fails (ADR-003 principle C).
- **No implicit identity** and **authorization at execution time** (ADR-003 principles A, B).
- **Nothing sensitive in responses, logs or the repository.**
- **Humans approve consequential actions** (from M2c).

## 2. Identity model [M1]

Four separate concepts (ADR-003): user identity (`users`), organization membership
(`organization_memberships`: owner/admin/member), client authorization
(`client_access_grants`: client_manager/editor/viewer, plus the owner rule), and execution
identity (`Principal` + `ExecutionContext` in `app/core/identity.py`), which every request,
CLI command and (from M2a) job runs under.

## 3. Authentication [M1] (ADR-004)

| Control | Implementation | Evidence |
| --- | --- | --- |
| Passwords | Argon2id (t=3, m=64 MiB, p=4), NFKC-normalised, 12–128 chars, not equal to email; rehash on parameter change; hashing in threads with a concurrency cap | `tests/integration/test_auth.py` |
| Unknown accounts | Same error and a dummy-hash verification | `test_login_failures_are_indistinguishable`, `test_unknown_email_still_verifies_a_hash` |
| Sessions | 256-bit opaque token; only SHA-256 stored; `user_sessions` in PostgreSQL | `test_session_token_is_stored_only_as_hash` |
| Cookie | `HttpOnly`, `Secure` (only `false` allowed in development/test), `SameSite=Strict`, `Path=/`, no `Domain`, `__Host-` prefix when secure, no `Max-Age` | `test_secure_cookie_attributes` |
| Lifetimes | 30 min idle (refreshed at most once per minute), 12 h absolute, never extended (not even by rotation) | expiry tests |
| CSRF | Session-bound token in `X-CSRF-Token` for POST/PUT/PATCH/DELETE; Origin/Referer allow-list (missing both = rejected); JSON-only bodies | CSRF/origin tests (API and frontend) |
| Rotation | `users.security_stamp` increments on privilege/credential change; next request rotates the session (new token and CSRF token) | `test_privilege_change_rotates_session` |
| Invalidation | Logout, logout-all, password change, user disable | invalidation tests |
| Fixation | A session presented at login/setup is revoked | `test_login_revokes_presented_session` |
| Brute force | Redis counters per account (5/15 min) and per IP (20/15 min); Redis outage = login refused (503) | lockout tests |
| Redis access (M2a 1a) | ACL users only, default user disabled (ADR-008 D13): `ratelimit` (`~larkova:*`; PING, MGET, INCRBY, EXPIRE, DEL, MULTI, EXEC, ACL WHOAMI) and `broker` (`~larkova-tasks`, `~larkova-tasks:*`; SELECT, EVALSHA, SCRIPT LOAD and the commands Dramatiq's dispatch script runs with maintenance off, proven by C2 in Stage 1b, plus DEL for test and planned Stage 5 clean-up); no channels, no KEYS/SCAN/HLEN/SCARD. Passwords only from secret files, hashed into a tmpfs ACL file; never in env, URLs or arguments | `test_redis_acl.py`, `test_redis_credentials.py`, `test_dramatiq_broker_acl.py` |
| Setup links | 256-bit token, hash stored, 24 h, single use (atomic conditional UPDATE), superseded links invalidated, URL fragment only, stripped from history by the SPA, never logged, consumption + account setup in one transaction | `test_setup_links.py`, `tests/auth.test.tsx` |
| Owner bootstrap | Operator CLI, refuses if an owner exists (singleton row), prints the link to the terminal only | `test_bootstrap_*` |
| 2FA | **Not implemented.** Security gate: no real client data in staging until 2FA is implemented and tested | roadmap standing rule |

## 4. Authorization [M1] (ADR-005)

- Permissions and role mappings are code constants in `app/modules/auth/permissions.py`.
- Organization permissions: `require_permission(...)` → 403 when missing.
- Client data: `client_context(permission)` resolves the owner rule, a grant or directory
  visibility, audits the attempt, binds the client to the database context, and returns **404**
  when the user has no authorization to access the client and **403** when the client is
  accessible but the operation is not (ADR-005 Amendment 1).
- Access management: `client_access_management(...)` (owners/admins see the client directory,
  ADR-006 Amendment 1); endpoints also load the client under RLS.
- Privilege escalation rules (no self-modification, admins cannot touch owners, assignable-role
  limits, last-owner protection) are enforced in `app/modules/auth/members.py` and tested.
- Effective permissions are computed per request; nothing is cached in the session.

## 5. Client data isolation [M1] (ADR-006)

- Roles: `larkova_migrator` owns the schema; `larkova_app` owns nothing; neither is a superuser
  or has `BYPASSRLS`. Created by `python -m app.database.bootstrap`.
- RLS is **enabled and forced** on every tenant table (migration `0004`). Policies call helper
  functions in schema `app` that read the transaction-local context and check the grant / owner /
  directory rules **in the database**, so a wrong context cannot expose another client.
- Context is written with `set_config(..., true)` at the start of every transaction
  (`app/database/context.py`); a code scan forbids session-level settings.
- Composite foreign keys prevent cross-organization references; uniqueness is scoped per organization.
- The API checks its own database role at readiness and refuses to start in staging/production
  if it could bypass RLS.
- Evidence: `tests/integration/test_isolation.py`: database-level refusal as `larkova_app`,
  each layer alone (RLS with the application gate bypassed; application with a test-only
  BYPASSRLS role), every client-scoped route, pooled connections, 50 concurrent jobs, failed jobs,
  catalog coverage.
- **Worker database identity (M2a 1c).** The worker runtime (`app/workers/database.py`,
  `app/workers/runtime.py`) connects as `larkova_app`, like the API, and gains nothing extra:
  a live test compares the worker's and the API's role, attributes, recursive memberships,
  `SET ROLE` targets and privileges on every object in `public` and `app`, and requires them
  to be identical. Per connection only (D16): `statement_timeout` 5 s,
  `idle_in_transaction_session_timeout` 10 s, `application_name` `larkova-worker`; the role's
  own configuration stays empty. READ COMMITTED is set and asserted (D30). The worker refuses
  to start, in every environment, on a different role, isolation level or timeout; the M1
  security self-check refuses in staging/production and warns in development/test. Boot is
  bounded at 15 s and fails closed. Evidence: `tests/integration/test_worker_runtime.py`,
  `tests/unit/test_worker_runtime.py`.
- Access assignments (`client_access_grants`) are visible only to the assignee, owners/admins and
  client managers of that client, enforced by RLS through a non-login `SECURITY DEFINER` helper
  role (ADR-006 Amendment 2).

## 6. Secrets management

- **[M0]** Configuration from environment variables (Pydantic Settings); secrets are `SecretStr`.
- **[M0]** `.env` is git-ignored; `.env.example` holds development-only values.
- **[M1]** Three database credentials with separated use: the API container receives only the
  application role's password; the bootstrap admin and migrator passwords exist only in the
  one-shot `migrate` container.
- **[M1]** SQL bound parameters are never included in database error messages (`hide_parameters`).
- **[M0]** gitleaks in CI.
- **[planned: M2b]** Provider and integration credentials in a secrets store, referenced by pointer.
- **[planned: M7]** Cloud secrets manager and rotation.

## 7. API and browser security

- **[M0]** Pydantic validation; uniform error envelope; no stack traces or infrastructure details;
  request IDs; baseline security headers; docs disabled in production; localhost-only ports.
- **[M1]** Production web build carries a Content-Security-Policy meta tag (`default-src 'self'`,
  no external origins, no inline scripts) and `Referrer-Policy: no-referrer`; verified in a real
  browser with zero violations. The Vite dev server is exempt (hot reload needs inline scripts).
- **Hard prerequisite before any external staging deployment:** real HTTP security headers
  (TLS + HSTS, the same CSP plus `frame-ancestors`, `Referrer-Policy`, `X-Content-Type-Options`).
  WAF and remaining hardening follow in M7.

## 8. Audit logging [M1]

Append-only `audit_logs` (application role: `INSERT`/`SELECT` only). Records authentication,
session rotation/revocation, user and membership changes, grants, client lifecycle, brand-profile
changes and **every client-scoped request** (`client.access`, allowed and denied, with access
basis). Metadata keys are allow-listed per action; no passwords, tokens or unnecessary personal
data (unknown login emails are stored as a hash). Readable via `GET /api/v1/audit-logs` with
`audit:read`, organization-scoped. Partitioning, retention and storage cost are reviewed before
the pilot.

## 9. AI tool permissions [planned: M2c]

Unchanged from ADR-003/ADR-006 direction: agents act as `agent` principals on behalf of a user,
with permissions = intersection of agent allowance and the user's permissions at execution time;
tools are executed only by the runtime against declared risk classes; external effects need approval.

## 10. Prompt injection protection [planned: M2c onwards]

All externally sourced content is untrusted data; tool permissions are enforced in code; outputs
feeding other systems are schema-validated; high-risk actions require human approval; one
client's content never enters another client's context (also enforced by RLS).

## 11. Dependency and supply-chain security

- **[M0]** Lockfiles committed; `pip-audit` and `npm audit` (high) in CI; Dependabot; actions pinned to SHAs.
- **[M1]** Runtime npm dependencies: 0 known vulnerabilities. A moderate advisory remains in the
  ESLint toolchain (dev-only; never shipped).
- **[M0]** Containers run as non-root users.
