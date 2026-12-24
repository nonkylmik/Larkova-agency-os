# API Reference and Conventions

The **contract** is [`openapi.json`](openapi.json) in this folder, exported from the backend with
`python -m app.openapi` (ADR-007). CI fails if it is out of date, and the frontend's TypeScript
types are generated from it (`npm run generate:api`). Interactive docs are served at
`http://127.0.0.1:8000/api/docs` outside production.

## Conventions

- **Versioning:** all endpoints live under `/api/v1`.
- **Format:** JSON bodies validated by Pydantic. State-changing requests must send
  `Content-Type: application/json`.
- **Operation ids:** stable `{tag}_{function}` (e.g. `auth_login`, `clients_get_client`).
- **Authentication:** session cookie (`__Host-larkova_session` over HTTPS, `larkova_session` in local
  HTTP development). Every route except the public ones below requires it.
- **CSRF:** POST/PUT/PATCH/DELETE need `X-CSRF-Token` (from the session response) and an allowed
  `Origin` (or `Referer`). After a session rotation the API returns a new token in the
  `X-CSRF-Token` response header.
- **Request IDs:** every response carries `X-Request-ID`.
- **Errors:** one envelope, documented as `ErrorEnvelope`:

  ```json
  { "error": { "code": "not_found", "message": "Client not found.", "details": [], "request_id": "4f0c…" } }
  ```

  | Code | Status | Meaning |
  | --- | --- | --- |
  | `validation_error` | 422 | Validation failed; `details` has `loc`, `msg`, `type` (input never echoed) |
  | `invalid_credentials` | 401 | Login failed (identical for every cause) |
  | `unauthorized` | 401 | No valid session |
  | `csrf_failed` | 403 | Missing or wrong CSRF token |
  | `origin_required` / `origin_rejected` | 403 | Missing or disallowed Origin/Referer |
  | `forbidden` | 403 | Missing organization permission, **or** the client is accessible to you but this operation is not |
  | `not_found` | 404 | Unknown resource, **or a client you have no authorization to access** (existence is never revealed) |
  | `conflict` | 409 | Duplicate or rule violation (e.g. last owner) |
  | `invalid_setup_link` | 400 | Setup link invalid, expired, used or superseded |
  | `password_policy` | 422 | Password rejected by policy |
  | `unsupported_media_type` | 415 | Body is not JSON |
  | `service_unavailable` | 503 | Sign-in temporarily unavailable (rate limiter unreachable) |
  | `internal_error` | 500 | Unexpected failure; details only in server logs |

## Endpoints

| Method | Path | Access |
| --- | --- | --- |
| GET | `/api/v1/health` | public |
| GET | `/api/v1/health/ready` | public; `503` if PostgreSQL, Redis or the database security self-check fails |
| GET | `/api/v1/system/info` | public |
| POST | `/api/v1/auth/login` | public |
| POST | `/api/v1/auth/setup` | public (one-time setup token in the body) |
| GET | `/api/v1/auth/session` | signed in |
| POST | `/api/v1/auth/logout`, `/api/v1/auth/logout-all` | signed in |
| POST | `/api/v1/auth/password` | signed in |
| GET | `/api/v1/members` | `members:read` |
| POST | `/api/v1/members` | `members:manage` (returns the setup link once) |
| PATCH | `/api/v1/members/{user_id}` | `members:manage` (role change) |
| POST | `/api/v1/members/{user_id}/disable`, `/enable`, `/setup-link` | `members:manage` |
| GET | `/api/v1/clients` | `org:read` (your clients; owners/admins see the directory) |
| POST | `/api/v1/clients` | `clients:create` |
| GET / PATCH | `/api/v1/clients/{client_id}` | client `client:read` / `client:update` |
| POST | `/api/v1/clients/{client_id}/archive` | `clients:archive` + client access |
| GET / PUT | `/api/v1/clients/{client_id}/brand-profile` | client `brand_profile:read` / `brand_profile:update` |
| GET | `/api/v1/clients/{client_id}/access` | `client_access:manage`, or `client_manager` on that client (ADR-005 Amendment 1) |
| PUT / DELETE | `/api/v1/clients/{client_id}/access/{user_id}` | `client_access:manage` |
| GET | `/api/v1/audit-logs` | `audit:read` (organization-scoped) |
