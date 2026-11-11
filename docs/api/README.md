# API Reference and Conventions

The interactive OpenAPI documentation is served by the running API at
`http://127.0.0.1:8000/api/docs` (disabled when `APP_ENV=production`). The raw schema is at
`/api/openapi.json`.

## Conventions

- **Versioning:** all endpoints live under `/api/v1`. Breaking changes require a new version prefix.
- **Format:** JSON request and response bodies, validated by Pydantic models.
- **Request IDs:** every response carries `X-Request-ID`. A well-formed client-supplied
  `X-Request-ID` (1–128 chars of `A-Z a-z 0-9 . _ -`) is propagated; otherwise one is generated.
- **Security headers:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
- **Errors:** every error uses this envelope:

  ```json
  {
    "error": {
      "code": "not_found",
      "message": "Not Found",
      "details": [],
      "request_id": "4f0c…"
    }
  }
  ```

  | Code | Status | Meaning |
  | --- | --- | --- |
  | `validation_error` | 422 | Request failed validation; `details` lists `loc`, `msg`, `type` (input values are never echoed) |
  | `not_found` | 404 | Resource or route does not exist |
  | `method_not_allowed` | 405 | Wrong HTTP method |
  | `internal_error` | 500 | Unexpected failure; details are only in server logs (search by `request_id`) |

## Endpoints (M0)

### `GET /api/v1/health`

Liveness. Returns `200` while the process is running. Performs no dependency checks.

```json
{ "status": "ok" }
```

### `GET /api/v1/health/ready`

Readiness. Checks PostgreSQL (`SELECT 1`) and Redis (`PING`) concurrently, each with a
`READINESS_TIMEOUT_SECONDS` timeout. Returns `200` when all are `ok`, otherwise `503` with
the same body shape. Failure causes are logged server-side only. `Cache-Control: no-store`.

```json
{ "status": "ready", "checks": { "database": "ok", "redis": "ok" } }
```

```json
{ "status": "not_ready", "checks": { "database": "ok", "redis": "unavailable" } }
```

### `GET /api/v1/system/info`

Public, non-sensitive metadata.

```json
{ "name": "Larkova Agency OS", "version": "0.1.0", "api_version": "v1", "environment": "development" }
```

## Authentication

None yet. All M0 endpoints are intentionally public and expose no sensitive data.
Authentication and authorisation arrive in M1, after which new endpoints are
authenticated by default.
