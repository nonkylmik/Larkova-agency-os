# ADR-004: Authentication and sessions

- **Status:** Accepted (owner approval 2026-11-11)
- **Date:** 2026-11-11
- **Deciders:** Project owner; Principal Software Architect (AI-assisted)
- **Supersedes:** — (replaces the "default candidate" in SECURITY_ARCHITECTURE.md §2)

## Context

Larkova's users are agency staff working in a browser SPA served from the same site as the API
(Vite proxy in development, reverse proxy in production). The owner approved server-side
sessions in HTTP-only cookies, PostgreSQL session storage, Argon2id, CSRF tokens on every
state-changing request, Origin/Referer validation, session rotation after login and
privilege changes, and invalidation on logout and credential changes.

## Decision

### Credentials

- **Email + password.** Email is normalised (trimmed, lower-cased) and unique case-insensitively.
- **Argon2id** via `argon2-cffi`, using its RFC 9106 low-memory profile
  (t=3, m=64 MiB, p=4), above the OWASP minimum. Hashes are re-computed on successful login
  when parameters change (`check_needs_rehash`).
- Hashing runs in a worker thread (it is CPU- and memory-bound) behind a small concurrency
  limit, so login bursts cannot block the event loop or exhaust memory.
- **Password policy (NIST SP 800-63B):** minimum 12 characters, maximum 128, no composition
  rules, all Unicode allowed; must not equal the email. Breached-password checking would need
  an external service and is deferred (requires owner approval).
- **Unknown email and wrong password are indistinguishable**: same error message, and a
  dummy hash is verified for unknown users so timing does not reveal account existence.

### Sessions

- **Opaque random token** (256 bits, `secrets.token_urlsafe(32)`) in a cookie. The database
  stores only its **SHA-256 hash**, so a database leak does not yield usable sessions.
- **Table `user_sessions`:** `id, user_id, token_hash (unique), csrf_token, security_stamp,
  created_at, last_seen_at, idle_expires_at, absolute_expires_at, revoked_at, revoked_reason,
  ip_address, user_agent`.
- **Lifetimes (approved):** idle timeout **30 minutes**, absolute lifetime **12 hours**.
  Activity extends only the idle expiry (refreshed at most once per minute). The absolute expiry
  is fixed at login and is **never extended**, including by rotation: a rotated session inherits
  the original `absolute_expires_at`.
- **Permissions are never cached in the session.** They are loaded per request (ADR-005), so
  privilege changes take effect immediately.

### Cookie

| Attribute | Value |
| --- | --- |
| Name | `__Host-larkova_session` (when Secure); `larkova_session` in local HTTP development |
| `HttpOnly` | always |
| `Secure` | always, except `SESSION_COOKIE_SECURE=false`, which startup rejects outside `development`/`test` |
| `SameSite` | `Strict` (web and API are same-site; the SPA shell needs no cookie on cross-site navigation) |
| `Path` | `/`; no `Domain` attribute |
| Lifetime | session cookie (no `Max-Age`); expiry enforced server-side |

### CSRF protection (all state-changing requests: POST, PUT, PATCH, DELETE)

1. **Synchronizer token.** Each session has a random `csrf_token`. The SPA obtains it from
   `GET /api/v1/auth/session` and sends it in an `X-CSRF-Token` header. The server compares it
   in constant time with the session's token. Missing or wrong → `403 csrf_failed`.
2. **Origin/Referer validation.** The `Origin` header must match a configured allow-list
   (`APP_ALLOWED_ORIGINS`). If `Origin` is absent, the `Referer` origin is used. If both are
   absent, the request is **rejected** (fail closed).
3. **Login and other pre-session endpoints** are protected by (2) and by requiring
   `Content-Type: application/json` (forces a CORS preflight from foreign origins).
4. `SameSite=Strict` is an additional layer, not the primary control.

### Rotation and invalidation

`users.security_stamp` is copied into each session at creation.

| Event | Effect |
| --- | --- |
| Successful login | New session and new CSRF token; any session token presented with the login request is revoked (prevents session fixation). |
| Privilege change (org role, client grant, user status) | Target user's `security_stamp` increments. On their next request each session with an older stamp is **rotated**: a new token and CSRF token are issued and the old session row is revoked. |
| Password change | Stamp increments; **all other sessions revoked**; current session rotated. Requires the current password. |
| Logout | Current session revoked; cookie cleared. |
| Logout everywhere | All of the user's sessions revoked. |
| User disabled | All sessions revoked; login refused. |
| Idle or absolute expiry | Session rejected and revoked on next use; expired rows deleted by a cleanup job. |

### Brute-force protection

- Redis-backed counters: per account (5 failures / 15 min → 15 min block) and per IP
  (20 failures / 15 min). Thresholds configurable.
- Blocking returns the same generic error and is audited.
- If Redis is unavailable, **login fails closed** (`503`) rather than skipping the limiter.

### Endpoints (M1)

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/api/v1/auth/login` | Email + password → sets cookie; returns session summary |
| POST | `/api/v1/auth/logout` | Revokes current session |
| POST | `/api/v1/auth/logout-all` | Revokes all own sessions |
| GET | `/api/v1/auth/session` | Current user, organization, effective permissions, CSRF token |
| POST | `/api/v1/auth/password` | Change password (current password required) |
| POST | `/api/v1/auth/setup` | Set initial password with a one-time setup token |

### Account provisioning: one-time setup links (approved)

There is no email service in M1. Users are created without a password and receive a
**one-time setup link** that an owner or admin hands over through a trusted channel. The user
chooses their own password; nobody else ever knows it.

**Table `user_setup_tokens`:** `id, user_id, token_hash (unique), created_by (actor), created_at,
expires_at, used_at, invalidated_at`.

| Requirement | Implementation |
| --- | --- |
| High-entropy token | 256 bits from `secrets.token_urlsafe(32)` |
| Only the hash stored | SHA-256 of the token; the plaintext is shown once, to the issuer |
| 24-hour expiry | `expires_at = created_at + 24h`, checked on use |
| Single use | Consumed atomically: `UPDATE … SET used_at = now() WHERE token_hash = … AND used_at IS NULL AND invalidated_at IS NULL AND expires_at > now()`; zero rows updated → rejected |
| Invalidated after setup | Consuming a token also invalidates every other open token for that user |
| Superseded links | Issuing a new link, disabling the user, or completing setup invalidates older links |
| Never in logs | The token travels in the **URL fragment** (`/setup#token=…`), which browsers never send to servers, proxies or in `Referer`. The SPA submits it in the `POST /auth/setup` body. Request logging records paths only, never bodies, and a test asserts the token never appears in log output. |
| Outcome | Successful setup sets the Argon2id password, increments `security_stamp`, creates a fresh session and audits `auth.setup`. Failed or expired attempts are audited and rate-limited like logins. |

**Frontend handling of the setup token (owner requirement):**

1. The setup page reads the token from `location.hash` **immediately** on load.
2. It then removes the token from the address bar and browser history with
   `history.replaceState` (URL becomes `/setup` with no fragment) before rendering anything else.
3. The token is held in memory only: never in `localStorage`, `sessionStorage`, cookies, global
   stores or the URL, and it is discarded after the request completes.
4. It is exchanged with the backend only in the body of `POST /api/v1/auth/setup`.
5. The setup page loads **no third-party scripts, analytics or external resources**. The whole
   SPA currently loads none (fonts are bundled). This is enforced for this route by a restrictive
   `Content-Security-Policy` (`default-src 'self'`, no external origins) and
   `Referrer-Policy: no-referrer`.
6. The token never appears in application logs, error messages, error reports or audit
   metadata on either the frontend or the backend.
7. **Atomic consumption:** marking the token used, setting the password, invalidating the user's
   other setup tokens, incrementing `security_stamp`, creating the session and writing the
   `auth.setup` audit row happen in **one database transaction**. If any step fails, everything
   rolls back and the token stays unused; concurrent submissions of the same token succeed at most once.

**Initial owner bootstrap (documented operator procedure):**

1. The operator runs, where the database is reachable (e.g. `docker compose exec api …`):
   `python -m app.cli bootstrap-owner --org-name "Larkova" --email <owner email>`
2. The command refuses to run if any organization owner already exists, so it cannot create a
   second owner or take over an organization.
3. In one transaction it creates the organization, the user (no password) and an `owner`
   membership, and audits `org.bootstrap` under a named `system` principal (`cli.bootstrap-owner`).
   It prints the one-time setup link **to the operator's terminal only**; the link is never logged.
4. The owner opens the link and sets their password within 24 hours. Otherwise the operator
   issues a new link with `python -m app.cli issue-setup-link --email <owner email>`.

The procedure is documented in the README and `docs/security/` as part of M1.

### Out of scope for M1 (explicitly deferred)

- **Two-factor authentication (TOTP).** Not implemented in M1. **Security gate (owner decision):
  staging must not contain real client data until 2FA is implemented and tested.** Synthetic
  development and test data are permitted.
- SSO / OIDC, passkeys, breached-password checks (external service), email delivery.

## Alternatives considered

| Option | Why not |
| --- | --- |
| JWT access tokens (stateless) | Cannot be revoked immediately without a denylist (which reintroduces server state); privilege changes lag token expiry; larger attack surface in the browser. |
| Tokens in `localStorage` | Readable by any XSS payload. |
| Redis session storage | Approved for later consideration; PostgreSQL gives durability and transactional consistency with user changes now. |
| bcrypt / PBKDF2 | Argon2id is memory-hard and the current OWASP first choice. |
| Double-submit CSRF cookie only | Weaker than a server-side session-bound token; acceptable only as fallback. |

## Consequences

- One indexed lookup per request for the session; acceptable at current scale.
- New backend dependencies: `argon2-cffi` (password hashing), `email-validator` (Pydantic `EmailStr`).
- Local development over plain HTTP uses a non-prefixed cookie name; staging and production
  require HTTPS.
- Tests use an `https://` test-client base URL so `Secure` cookies behave as in production.

## Security acceptance tests (M1)

- Login: success, wrong password, unknown email (same response and similar timing path), disabled user, no membership.
- Cookie attributes asserted exactly (`HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/`, no `Domain`).
- Session token is not stored in plaintext (DB row holds only the hash).
- Every state-changing endpoint rejects: missing CSRF token, wrong CSRF token, foreign `Origin`, missing `Origin` and `Referer`.
- Session fixation: a pre-login token is not valid after login.
- Rotation after privilege change; invalidation after logout, logout-all, password change, user disable.
- Idle and absolute expiry enforced.
- Rate limiting triggers per account and per IP; Redis outage causes fail-closed login.
- Password hashes are Argon2id; parameter upgrade triggers rehash.
- Absolute lifetime is not extended by activity or by rotation.
- Setup links: valid exactly once; rejected when expired, reused, superseded, or for a disabled
  user; stored only as a hash; absent from all log output. The bootstrap command refuses when an
  owner already exists.
- Setup page (frontend tests): token removed from URL and history via `replaceState`; not
  written to any browser storage; sent only in the POST body; no external resources requested;
  token absent from rendered error messages.
- Atomic setup (backend tests): a failure injected after token consumption rolls back the whole
  transaction and leaves the token usable; two concurrent submissions of one token produce exactly
  one success.
