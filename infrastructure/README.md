# Infrastructure

> Status: **reserved (M7)**, apart from local development, which is fully defined by
> `docker-compose.yml` and `apps/*/Dockerfile`.

Planned layout (directories are created when they have content; git does not track empty ones):

| Directory | Purpose | Milestone |
| --- | --- | --- |
| `docker/` | Shared container assets (e.g. web server config for the production web image) | M7 |
| `docker/redis/` | **In use (local development and CI):** Redis start script and ACL user template; passwords come from `secrets/` (ADR-008 D13) | M2a Stage 1a |
| `deployment/` | Infrastructure-as-code for the cloud environment chosen by ADR | M7 |
| `monitoring/` | Metrics, tracing, dashboards and alert rules | M7 |
| `scripts/` | Operational scripts (backups, restores, maintenance) | M7 |

Dockerfiles live next to each application (`apps/api/Dockerfile`, `apps/web/Dockerfile`)
so that each build context and `.dockerignore` stays self-contained.

## Redis image pin

Redis is pinned to an immutable multi-platform **index digest**, with the version tag kept for
readability (Docker uses only the digest). The identical reference appears in two places:
`docker-compose.yml` (`services.redis.image`) and `.github/workflows/ci.yml` (the "Start Redis
with ACL users" step). Dependabot does not watch either file, so updates are deliberate:

1. Resolve the new index digest: `docker buildx imagetools inspect redis:<version>-alpine`
   (use the top-level `Digest`, the index, not a per-platform manifest).
2. Replace the reference in both files with `redis:<version>-alpine@sha256:<digest>`; check with
   `grep -rn "image: redis\|sh redis:" docker-compose.yml .github/workflows/ci.yml`.
3. Recreate Redis (`docker compose up -d --wait --force-recreate redis api`) and confirm the
   running image (`docker inspect larkova-redis-1 --format '{{.Config.Image}}'`).
4. Rerun the Redis ACL verification: host and container test suites (including
   `tests/integration/test_redis_acl.py` and `tests/unit/test_redis_credentials.py`), and check
   `ACL GETUSER` for `default`, `ratelimit` and `broker` against `docker/redis/users.acl.template`.
5. Commit the change on its own with the old and new version and digest in the message; it needs
   owner review like any other change.

## Python image pin

The backend image (`apps/api/Dockerfile`, `FROM … AS base`) is pinned to the official
`python` image's **index digest**, with the exact version tag kept for readability:

| Use | Reference |
| --- | --- |
| Backend image (API, migrate, worker) | `python:3.13.18-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90` |
| Python 3.12 compatibility check (local only, not built into any image) | `python:3.12.16-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b` |

CI (`.github/workflows/ci.yml`, backend job) does not use the image. It runs a matrix of exact
uv-managed CPython versions, **3.13.15** and **3.12.14**, the newest uv 0.12.9 provides. The CI
3.13 patch therefore differs from the image's 3.13.18 (owner decision D-P1, 2026-11-17): both are
CPython 3.13 with the GIL, but they are different builds (python-build-standalone vs the official
Debian build). The container test suite is the evidence for the image runtime.

Every pytest run prints a `runtime:` header line from the test process itself (executable,
virtual environment, version, implementation, GIL status). When `LARKOVA_EXPECTED_PYTHON` is set
(CI sets it from the matrix), `tests/conftest.py` stops the session before any test runs unless
the interpreter is CPython at exactly that version with the GIL enabled, running in the
environment `uv sync` created.

Updating (deliberate; Dependabot does not watch these files):

1. Resolve the index digest: `docker buildx imagetools inspect python:<version>-slim` (the
   top-level `Digest`, not a per-platform manifest). Confirm `docker.io/library/python` and the
   `org.opencontainers.image.version` annotation.
2. Replace the `FROM` reference in `apps/api/Dockerfile` and the table above.
3. To move CI, change the matrix in `.github/workflows/ci.yml`; only versions listed by
   `uv python list --only-downloads --all-versions` for the pinned uv version are available.
4. Rebuild (`docker compose build --no-cache migrate`) and rerun the host, container and
   Python 3.12 test suites with `LARKOVA_EXPECTED_PYTHON` set to each exact version.
5. Commit the change on its own with the old and new version and digest in the message; it needs
   owner review like any other change.

No deployment workflow exists. Deployments require explicit owner approval (ADR-002).
