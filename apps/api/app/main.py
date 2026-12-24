"""Application factory.

Run with uvicorn's factory mode so that importing this module has no side effects::

    uvicorn app.main:create_app --factory
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from app import __version__
from app.api import api_v1_router
from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.origin import OriginValidationMiddleware
from app.core.redis import create_redis_client
from app.database.security import verify_database_security
from app.database.session import create_engine, create_session_factory

logger = logging.getLogger(__name__)


def operation_id(route: APIRoute) -> str:
    """Stable OpenAPI operation ids: ``{tag}_{function}`` (ADR-007)."""
    return f"{route.tags[0]}_{route.name}" if route.tags else route.name


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Redis first: it reads its secret file and fails closed before anything is opened.
        redis = create_redis_client(settings)
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis
        if settings.enforce_strict_startup:
            # Fail closed (ADR-006 §2): never serve traffic on a role that can bypass RLS.
            problems = await verify_database_security(engine)
            if problems:
                await redis.aclose()
                await engine.dispose()
                raise RuntimeError("Database security check failed: " + "; ".join(problems))
        logger.info("Larkova API %s starting (env=%s)", __version__, settings.app_env)
        try:
            yield
        finally:
            await redis.aclose()
            await engine.dispose()
            logger.info("Larkova API stopped")

    docs_enabled = not settings.is_production
    app = FastAPI(
        title="Larkova Agency OS API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
        generate_unique_id_function=operation_id,
    )
    app.state.settings = settings

    register_exception_handlers(app)

    # Middleware is listed innermost first; RequestContextMiddleware ends up outermost.
    app.add_middleware(OriginValidationMiddleware, allowed_origins=settings.app_allowed_origins)
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "X-CSRF-Token", REQUEST_ID_HEADER],
            expose_headers=[REQUEST_ID_HEADER, "X-CSRF-Token"],
        )
    # Added last so it is the outermost middleware and wraps every response.
    app.add_middleware(RequestContextMiddleware)

    app.include_router(api_v1_router)
    return app
