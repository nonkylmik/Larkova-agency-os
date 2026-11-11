"""API routing: version prefixes and router aggregation."""

from fastapi import APIRouter

from app.core.errors import ERROR_RESPONSES
from app.modules.audit.router import router as audit_router
from app.modules.auth.members import router as members_router
from app.modules.auth.router import router as auth_router
from app.modules.clients.router import router as clients_router
from app.modules.system.router import router as system_router

API_V1_PREFIX = "/api/v1"

api_v1_router = APIRouter(prefix=API_V1_PREFIX, responses=ERROR_RESPONSES)
api_v1_router.include_router(system_router)
api_v1_router.include_router(auth_router)
api_v1_router.include_router(members_router)
api_v1_router.include_router(clients_router)
api_v1_router.include_router(audit_router)
