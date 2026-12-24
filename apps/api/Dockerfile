# syntax=docker/dockerfile:1

# ---- Base -------------------------------------------------------------------
# CPython 3.13.18 (Debian trixie), pinned to the official image-index digest; Docker uses only
# the digest. Update procedure: infrastructure/README.md, "Python image pin".
FROM python:3.13.18-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /uvx /bin/
RUN groupadd --system app && useradd --system --gid app --no-create-home app
WORKDIR /app

# ---- Development (used by docker-compose.yml) -------------------------------
# Includes dev dependencies (pytest, ruff). Source is bind-mounted for hot reload.
FROM base AS dev
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-install-project
COPY . .
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--reload", "--no-access-log"]

# ---- Production dependencies ------------------------------------------------
FROM base AS prod-deps
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

# ---- Production image (not deployed anywhere before M7) ----------------------
FROM base AS production
COPY --from=prod-deps /opt/venv /opt/venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app app ./app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers"]
