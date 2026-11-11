"""Origin/Referer validation for state-changing requests (ADR-004 CSRF layer 2).

For POST/PUT/PATCH/DELETE under /api:
- ``Origin`` must be in the allow-list; if absent, the ``Referer`` origin is used;
  if both are absent the request is rejected (fail closed).
- A request body must be ``application/json`` (forces a CORS preflight cross-origin).
"""

from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import error_response

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _origin_of(url: str) -> str | None:
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


class OriginValidationMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self.app = app
        self.allowed = {origin.rstrip("/").lower() for origin in allowed_origins}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] not in UNSAFE_METHODS
            or not scope["path"].startswith("/api/")
        ):
            await self.app(scope, receive, send)
            return

        headers = {
            name.decode("latin-1"): value.decode("latin-1") for name, value in scope["headers"]
        }
        origin = headers.get("origin")
        if origin is None or origin == "null":
            referer = headers.get("referer")
            origin = _origin_of(referer) if referer else None
        else:
            origin = origin.rstrip("/").lower()

        if origin is None:
            response = error_response(
                403, "origin_required", "Request origin could not be verified."
            )
            await response(scope, receive, send)
            return
        if origin not in self.allowed:
            response = error_response(403, "origin_rejected", "Request origin is not allowed.")
            await response(scope, receive, send)
            return

        content_type = headers.get("content-type", "")
        has_body = (
            headers.get("content-length", "0") not in ("", "0") or "transfer-encoding" in headers
        )
        if has_body and content_type.split(";")[0].strip().lower() != "application/json":
            response = error_response(415, "unsupported_media_type", "Request body must be JSON.")
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
