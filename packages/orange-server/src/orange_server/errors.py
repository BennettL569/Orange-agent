"""Error envelope (ARCHITECTURE.md §7): every non-2xx JSON response is
``{"error": {"code": str, "message": str, "details": {}}}``.

* :class:`~orange_core.errors.OrangeError` → ``err.http_status`` with its stable ``code``;
* request validation → 422 ``validation_failed`` (``details.errors`` without the submitted values,
  which may contain API keys);
* Starlette HTTP errors (unknown route, wrong method) → their status with a generic code;
* anything else → 500 ``internal`` with a generic message (the exception is logged, redacted).

Messages and details are passed through :func:`orange_core.secrets.redact` before they leave.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from orange_core.errors import ConflictError, OrangeError
from orange_core.privacy.crash import record_crash
from orange_core.secrets import redact
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "AuthRequired",
    "BearerRequired",
    "ClientHeaderMissing",
    "ConversationActive",
    "ConversationDeleting",
    "FeatureUnavailable",
    "HostNotAllowed",
    "InternalErrorMiddleware",
    "InvalidCode",
    "OriginNotAllowed",
    "ServerAlreadyRunning",
    "error_body",
    "error_response",
    "install_error_handlers",
]

log = logging.getLogger(__name__)

_STATUS_CODES = {
    400: "bad_request",
    401: "auth.required",
    403: "permission_denied",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "request_too_large",
    415: "unsupported_media_type",
    422: "validation_failed",
    429: "rate_limited",
}


# --- server-specific error codes (messages: content/locales/*/errors.server.json) -------------
class AuthRequired(OrangeError):
    code = "auth.required"
    http_status = 401


class InvalidCode(OrangeError):
    code = "auth.invalid_code"
    http_status = 401


class BearerRequired(OrangeError):
    code = "auth.bearer_required"
    http_status = 403


class HostNotAllowed(OrangeError):
    code = "security.host_not_allowed"
    http_status = 403


class OriginNotAllowed(OrangeError):
    code = "security.origin_not_allowed"
    http_status = 403


class ClientHeaderMissing(OrangeError):
    code = "security.client_header_missing"
    http_status = 403


class FeatureUnavailable(OrangeError):
    """A part of the server that is not built / installed yet (e.g. the exploration engine)."""

    code = "server.feature_unavailable"
    http_status = 503


class ServerAlreadyRunning(OrangeError):
    code = "server.already_running"
    http_status = 409


class ConversationActive(ConflictError):
    """A chat run of this conversation is still in progress; it cannot be deleted yet."""

    code = "chat.conversation_active"


class ConversationDeleting(ConflictError):
    """This conversation is being deleted; a new chat run of it cannot start."""

    code = "chat.conversation_deleting"


def _clean(value: Any, depth: int = 0) -> Any:
    """JSON-safe, redacted copy of error details."""
    if depth > 6:
        return None
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)  # JSON has no inf / nan (the response encoder refuses them)
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(k): _clean(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [_clean(v, depth + 1) for v in items]
    return redact(str(value))


def error_body(code: str, message: str, details: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": redact(message or code), "details": _clean(details or {})}}


def error_response(
    status: int,
    code: str,
    message: str,
    details: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(error_body(code, message, details), status_code=status, headers=dict(headers or {}))


def orange_error_response(exc: OrangeError) -> JSONResponse:
    status = int(getattr(exc, "http_status", 400) or 400)
    return error_response(status, exc.code, exc.message, exc.details)


async def _orange_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, OrangeError)
    if exc.http_status >= 500:
        log.warning("%s %s -> %s %s", request.method, request.url.path, exc.code, redact(exc.message))
    return orange_error_response(exc)


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "loc": [str(p) for p in err.get("loc", ())],
            "msg": str(err.get("msg", "")),
            "type": str(err.get("type", "")),
        }
        for err in exc.errors()
    ]
    summary = "; ".join(f"{'.'.join(e['loc'])}: {e['msg']}" for e in errors[:5])
    return error_response(422, "validation_failed", summary or "invalid request", {"errors": errors})


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = _STATUS_CODES.get(exc.status_code, f"http_{exc.status_code}")
    detail = exc.detail if isinstance(exc.detail, str) else code
    return error_response(exc.status_code, code, detail, {}, headers=getattr(exc, "headers", None))


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(OrangeError, _orange_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)


class InternalErrorMiddleware:
    """Turn unexpected exceptions into a generic 500 envelope (pure ASGI, streaming-safe).

    Once a response has started (e.g. an SSE stream) nothing can be sent any more; the exception is
    logged and the connection closed.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            if type(exc).__module__.startswith("starlette.middleware.body_limit"):
                raise  # control flow of Starlette's body-size limiter (it answers 413 itself)
            log.error(
                "unhandled error in %s %s: %s",
                scope.get("method"),
                scope.get("path"),
                redact(f"{type(exc).__name__}: {exc}"),
                exc_info=True,
            )
            _record_crash(scope, exc)
            if started:
                return
            response = error_response(500, "internal", "Internal server error", {})
            await response(scope, receive, send)


def _record_crash(scope: Scope, exc: BaseException) -> None:
    """A local, scrubbed crash report when the user turned ``[telemetry] crash_reports`` on (read at
    crash time). Only the method and the route *template* are recorded, never the path or the query
    (:mod:`orange_core.privacy.crash`). Never raises."""
    try:
        app = scope.get("app")
        state = getattr(getattr(app, "state", None), "orange", None)
        if state is None:
            return
        enabled = bool(state.app_config.telemetry.crash_reports)
        route = getattr(scope.get("route"), "path", None)
        record_crash(
            exc,
            enabled=enabled,
            home=state.settings.home,
            kind="server_request",
            method=scope.get("method"),
            route=route if isinstance(route, str) else None,
        )
    except Exception:  # pragma: no cover - crash reporting must never fail a response
        log.debug("crash report skipped", exc_info=False)
