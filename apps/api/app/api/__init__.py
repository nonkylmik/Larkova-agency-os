"""API routing: version prefixes and router aggregation."""

from fastapi import APIRouter

from app.modules.system.router import router as system_router

API_V1_PREFIX = "/api/v1"

api_v1_router = APIRouter(prefix=API_V1_PREFIX)
api_v1_router.include_router(system_router)
