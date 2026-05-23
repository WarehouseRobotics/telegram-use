"""Telegram Client API application entrypoint.

This module wires up the FastAPI application for the v1 foundation: the
response/error envelope contract, structured exception handling, OpenAPI
metadata, and the safe ``/health`` endpoint. Telegram-specific endpoints are
added by later implementation slices.
"""

from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from typing import AsyncIterator, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.accounts import router as accounts_router
from app.chats import router as chats_router
from app.chats import users_router
from app.config import settings
from app.contacts import router as contacts_router
from app.errors import ApiError, ErrorCode
from app.groups import router as groups_router
from app.media import chat_media_router
from app.media import router as media_router
from app.models import ErrorEnvelope, HealthData, SuccessEnvelope
from app.profile import drafts_router, folders_router, profile_router
from app.telegram import manager as telegram_manager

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
    401: {"model": ErrorEnvelope, "description": "API key required or invalid."},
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


def _json_safe(value: object) -> object:
    """Coerce an arbitrary value into a JSON-serializable form.

    Validation error entries can carry an exception object (for example a
    ``ValueError`` raised by a custom Pydantic validator) inside ``ctx``.
    Such objects are not JSON-serializable; this collapses anything that is
    not a plain JSON type to its string form so the error response is always
    encodable.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def _safe_validation_errors(
    exc: RequestValidationError,
) -> list[dict[str, object]]:
    """Return ``exc.errors()`` with every entry coerced to a JSON-safe shape.

    The structural fields (``loc``, ``msg``, ``type``) are always JSON-safe;
    only ``ctx`` may carry a non-serializable object, so the whole entry is
    passed through :func:`_json_safe` defensively.

    Each ``exc.errors()`` entry is a mapping, so :func:`_json_safe` always
    returns a ``dict`` here; the per-entry result is narrowed with ``cast`` so
    the declared ``list[dict[str, object]]`` return type holds without a loose
    blanket ``type: ignore``.
    """
    return [
        cast("dict[str, object]", _json_safe(dict(entry)))
        for entry in exc.errors()
    ]


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Application lifespan: connect lazily, shut down Telethon clients cleanly.

    No Telegram connection is opened at startup — clients are built on demand
    by request handlers. On shutdown every per-account client is disconnected
    so the process exits without leaking sockets.
    """
    try:
        yield
    finally:
        await telegram_manager.shutdown()


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    app = FastAPI(
        title="Telegram Client API",
        version=API_VERSION,
        description=DESCRIPTION,
        lifespan=_lifespan,
        openapi_tags=[
            {"name": "system", "description": "Liveness and service status."},
            {
                "name": "accounts",
                "description": (
                    "Account lifecycle: connect/disconnect the Telethon "
                    "client and read authentication status."
                ),
            },
            {
                "name": "chats",
                "description": (
                    "Chat discovery, message reads, and message actions: list "
                    "and inspect chats, read and search messages, message "
                    "context and links, send/reply/delete messages, set and "
                    "clear reactions, read receipts, and common chats."
                ),
            },
            {
                "name": "media",
                "description": (
                    "Media handling: register a local file for upload, send "
                    "media to a chat, inspect a message's attached media, and "
                    "download media into a project-controlled path."
                ),
            },
            {
                "name": "contacts",
                "description": (
                    "Contacts and direct chats: list and search contacts, "
                    "add and delete a contact, block and unblock a user, "
                    "inspect the direct chat with a user, and list recent "
                    "direct-contact interactions."
                ),
            },
            {
                "name": "groups",
                "description": (
                    "Group and channel administration: create groups and "
                    "channels, join and leave chats, list and invite members, "
                    "manage admin rights, ban/restrict/unban users, set "
                    "default permissions and slow mode, and manage forum "
                    "topics and invite links."
                ),
            },
            {
                "name": "profile",
                "description": (
                    "Account profile: read and update the account's own "
                    "profile, username, and photo, and read the account's "
                    "global privacy settings."
                ),
            },
            {
                "name": "folders",
                "description": (
                    "Telegram dialog folders: list, create, update, reorder, "
                    "and delete folders, and list saved message drafts."
                ),
            },
            {
                "name": "drafts",
                "description": (
                    "Message drafts: save and clear the draft for a chat."
                ),
            },
        ],
    )

    # --- exception handlers: every error path yields the error envelope ----

    @app.middleware("http")
    async def require_api_key(request: Request, call_next):
        if settings.api_key is None:
            return await call_next(request)

        supplied = request.headers.get("X-API-Key") or ""
        if not secrets.compare_digest(supplied, settings.api_key):
            return _error_response(
                status_code=401,
                code=ErrorCode.api_key_required,
                message="A valid X-API-Key header is required.",
            )

        return await call_next(request)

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
        # Pydantic error entries describe field locations and constraints, not
        # caller-supplied values. A custom validator that raises ``ValueError``
        # leaves the exception object inside an entry's ``ctx``, which is not
        # JSON-serializable; coerce every entry to a JSON-safe form before it
        # reaches the response so the error path never crashes.
        return _error_response(
            status_code=422,
            code=ErrorCode.validation_error,
            message="Request validation failed.",
            details={"errors": _safe_validation_errors(exc)},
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

    # --- account lifecycle and identity routes -----------------------------

    # Advertise the common error shapes (422/500/503) on every account route
    # so the OpenAPI schema stays complete for an agent. Passing `responses`
    # to `include_router` applies them per inclusion without mutating the
    # module-level router, which `create_app()` is called repeatedly.
    app.include_router(accounts_router, responses=COMMON_ERROR_RESPONSES)

    # --- chat discovery and message-read routes ----------------------------

    app.include_router(chats_router, responses=COMMON_ERROR_RESPONSES)
    app.include_router(users_router, responses=COMMON_ERROR_RESPONSES)

    # --- media upload / send / inspect / download routes -------------------

    app.include_router(media_router, responses=COMMON_ERROR_RESPONSES)
    app.include_router(chat_media_router, responses=COMMON_ERROR_RESPONSES)

    # --- contacts and direct-chat routes -----------------------------------

    app.include_router(contacts_router, responses=COMMON_ERROR_RESPONSES)

    # --- group and channel administration routes ---------------------------

    app.include_router(groups_router, responses=COMMON_ERROR_RESPONSES)

    # --- profile, folders, and drafts routes -------------------------------

    app.include_router(profile_router, responses=COMMON_ERROR_RESPONSES)
    app.include_router(folders_router, responses=COMMON_ERROR_RESPONSES)
    app.include_router(drafts_router, responses=COMMON_ERROR_RESPONSES)

    return app


app = create_app()
