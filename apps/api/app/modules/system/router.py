"""HTTP routes for health, readiness and system information."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app import __version__
from app.core.config import Settings
from app.modules.system.schemas import HealthResponse, ReadinessResponse, SystemInfoResponse
from app.modules.system.service import ReadinessService

router = APIRouter(tags=["system"])

API_VERSION = "v1"
PRODUCT_NAME = "Larkova Agency OS"


def get_settings_from_app(request: Request) -> Settings:
    return request.app.state.settings


def get_readiness_service(request: Request) -> ReadinessService:
    state = request.app.state
    return ReadinessService(
        engine=state.engine, redis=state.redis, timeout=state.settings.readiness_timeout_seconds
    )


@router.get("/health", response_model=HealthResponse, summary="Liveness: the API process is up")
async def health() -> HealthResponse:
    return HealthResponse()


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness: required dependencies are reachable",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse}},
)
async def readiness(
    response: Response,
    service: Annotated[ReadinessService, Depends(get_readiness_service)],
) -> ReadinessResponse:
    result = await service.check()
    if result.status != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/system/info", response_model=SystemInfoResponse, summary="Public system information")
async def system_info(
    settings: Annotated[Settings, Depends(get_settings_from_app)],
) -> SystemInfoResponse:
    return SystemInfoResponse(
        name=PRODUCT_NAME,
        version=__version__,
        api_version=API_VERSION,
        environment=settings.app_env,
    )
