"""Structured error model for the Telegram Client API.

Every error returned by the API uses the same JSON shape (see
:mod:`app.models`) and a stable machine-readable ``code``. Error messages are
required to be safe for an LLM agent to read: no secrets, no session strings,
no authorization codes, no raw tracebacks.
"""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    """Stable, machine-readable error codes.

    Codes are part of the API contract: clients and the CLI wrapper may branch
    on them, so values must not change once published.
    """

    # --- request / routing -------------------------------------------------
    not_found = "not_found"
    validation_error = "validation_error"
    method_not_allowed = "method_not_allowed"
    bad_request = "bad_request"
    api_key_required = "api_key_required"

    # --- configuration -----------------------------------------------------
    config_invalid = "config_invalid"
    credentials_missing = "credentials_missing"

    # --- telegram (used by later slices; defined here for a stable set) -----
    telegram_auth_required = "telegram_auth_required"
    telegram_unauthorized = "telegram_unauthorized"
    telegram_flood_wait = "telegram_flood_wait"
    telegram_entity_not_found = "telegram_entity_not_found"
    telegram_permission_denied = "telegram_permission_denied"
    telegram_error = "telegram_error"

    # --- catch-all ---------------------------------------------------------
    internal_error = "internal_error"


class ApiError(Exception):
    """An error that maps deterministically to the structured error envelope.

    Raise this anywhere in request handling; the registered exception handler
    converts it into an :class:`~app.models.ErrorEnvelope` response.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details: dict[str, object] = details or {}


# Convenience constructors for the most common cases. Keeping them here means
# call sites stay short and the status-code mapping lives in one place.


def config_invalid_error(config_errors: list[str]) -> ApiError:
    """Build an error describing why the current configuration is unusable."""
    return ApiError(
        ErrorCode.config_invalid,
        "API configuration is invalid. Fix the environment variables listed "
        "in details and restart the service.",
        status_code=503,
        details={"config_errors": config_errors},
    )


def credentials_missing_error() -> ApiError:
    """Build an error for the not-yet-configured (no credentials) state."""
    return ApiError(
        ErrorCode.credentials_missing,
        "Telegram credentials are not configured. Set TELEGRAM_APP_ID and "
        "TELEGRAM_API_HASH and restart the service.",
        status_code=503,
    )
