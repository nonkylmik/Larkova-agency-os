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

No deployment workflow exists. Deployments require explicit owner approval (ADR-002).
