"""Telegram Client API application entrypoint.

This module wires up the FastAPI application for the v1 foundation: the
response/error envelope contract, structured exception handling, OpenAPI
metadata, and the safe ``/health`` endpoint. Telegram-specific endpoints are
added by later implementation slices.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.errors import ApiError, ErrorCode
from app.models import ErrorEnvelope, HealthData, SuccessEnvelope

logger = logging.getLogger("telegram_client_api")

API_VERSION = "0.1.0"

DESCRIPTION = (
    "HTTP API wrapping Telethon for authenticated Telegram client access.\n\n"
    "All responses use a consistent envelope: successful responses carry "
    "`ok: true` with a `data` payload and a `meta` object (pagination on list "
    "endpoints); failures carry `ok: false` with a structured `error` object. "
    "Error messages are safe to surface to an agent and never contain secrets."
)

# Standard error responses advertised on every route so the OpenAPI schema is
# complete enough for an agent to discover failure shapes.
COMMON_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    422: {"model": ErrorEnvelope, "description": "Request validation failed."},
    500: {"model": ErrorEnvelope, "description": "Unexpected internal error."},
    503: {
        "model": ErrorEnvelope,
        "description": "Service not ready (configuration invalid or missing).",
    },
}


def _error_response(
    *,
    status_code: int,
    code: ErrorCode,
    message: str,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    """Render a structured :class:`ErrorEnvelope` as a JSON response."""
    envelope = ErrorEnvelope.model_validate(
        {
            "ok": False,
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
            },
        }
    )
    return JSONResponse(status_code=status_code, content=envelope.model_dump(mode="json"))


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    app = FastAPI(
        title="Telegram Client API",
        version=API_VERSION,
        description=DESCRIPTION,
        openapi_tags=[
            {"name": "system", "description": "Liveness and service status."},
        ],
    )

    # --- exception handlers: every error path yields the error envelope ----

    @app.exception_handler(ApiError)
    async def handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Pydantic error entries are safe to expose: they describe field
        # locations and constraints, not values supplied by the caller.
        return _error_response(
            status_code=422,
            code=ErrorCode.validation_error,
            message="Request validation failed.",
            details={"errors": exc.errors()},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        _: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = {
            404: ErrorCode.not_found,
            405: ErrorCode.method_not_allowed,
        }.get(exc.status_code, ErrorCode.bad_request)
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        return _error_response(
            status_code=exc.status_code, code=code, message=message
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        # Log the real exception server-side; never leak the message/traceback
        # to the client since it may contain sensitive values.
        logger.exception("Unhandled exception while processing request")
        return _error_response(
            status_code=500,
            code=ErrorCode.internal_error,
            message="An unexpected internal error occurred.",
        )

    # --- routes ------------------------------------------------------------

    @app.get(
        "/health",
        tags=["system"],
        summary="Service liveness and safe configuration summary",
        description=(
            "Reports process liveness and a secrets-free configuration "
            "summary. Always available, including before credentials are "
            "configured. Never returns the API hash, session string, or any "
            "other sensitive value."
        ),
        response_model=SuccessEnvelope[HealthData],
        responses=COMMON_ERROR_RESPONSES,
    )
    async def health() -> SuccessEnvelope[HealthData]:
        # Read typed attributes straight off `settings`; this stays type-safe
        # without the untyped `safe_summary()` dict round-trip. `safe_summary()`
        # remains available for raw-dict consumers.
        data = HealthData(
            status="ok",
            credentials_configured=settings.credentials_configured,
            session_mode=settings.session_mode,
            config_valid=settings.is_valid,
            config_errors=list(settings.errors),
            api_version=API_VERSION,
        )
        return SuccessEnvelope[HealthData](data=data)

    return app


app = create_app()
