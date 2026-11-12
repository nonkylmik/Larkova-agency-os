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

No deployment workflow exists. Deployments require explicit owner approval (ADR-002).
