"""Typed response models for the Telegram Client API.

These Pydantic models define the v1 response contract and drive the OpenAPI
schema at ``/openapi.json`` and ``/docs``. Every endpoint added in later
slices should declare a ``response_model`` built from these types so the
schema stays complete enough for an agent to discover behavior.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.errors import ErrorCode

DataT = TypeVar("DataT")


class PaginationMeta(BaseModel):
    """Pagination metadata returned in the ``meta`` field of list responses."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(..., ge=0, description="Maximum items requested.")
    offset: int = Field(..., ge=0, description="Number of items skipped.")
    has_more: bool = Field(
        ..., description="True when more items exist beyond this page."
    )
    count: int | None = Field(
        default=None,
        ge=0,
        description="Number of items returned in this page, when known.",
    )


class SuccessEnvelope(BaseModel, Generic[DataT]):
    """Standard success envelope wrapping every non-error response.

    ``data`` carries the resource payload; ``meta`` is free-form metadata
    (pagination on list endpoints, empty otherwise).
    """

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(default=True, description="Always true for success.")
    account: str = Field(
        default="default",
        description="Account label this response is scoped to.",
    )
    data: DataT = Field(..., description="Response payload.")
    meta: dict[str, object] = Field(
        default_factory=dict,
        description="Response metadata; includes pagination on list endpoints.",
    )


class ErrorDetail(BaseModel):
    """Structured, agent-safe description of a failure."""

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode = Field(..., description="Stable machine-readable code.")
    message: str = Field(
        ..., description="Human-readable, secret-free explanation."
    )
    details: dict[str, object] = Field(
        default_factory=dict,
        description="Optional structured context; never contains secrets.",
    )


class ErrorEnvelope(BaseModel):
    """Standard error envelope returned for every failed request."""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(default=False, description="Always false for errors.")
    error: ErrorDetail = Field(..., description="Structured error information.")


class HealthData(BaseModel):
    """Safe ``/health`` payload. Contains no secrets by construction."""

    model_config = ConfigDict(extra="forbid")

    status: str = Field(
        default="ok", description="Process liveness indicator."
    )
    credentials_configured: bool = Field(
        ..., description="True when Telegram API id and hash are both set."
    )
    session_mode: str = Field(
        ..., description="Session backend in use: 'file' or 'string'."
    )
    config_valid: bool = Field(
        ..., description="True when no configuration errors were detected."
    )
    config_errors: list[str] = Field(
        default_factory=list,
        description="Secret-free descriptions of invalid configuration.",
    )
    api_version: str = Field(..., description="API application version.")


def success(
    data: object,
    *,
    account: str = "default",
    meta: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build a success-envelope dict.

    Returning a plain dict (rather than a model instance) keeps call sites
    free to pass already-serialized payloads while the declared
    ``response_model`` still validates the shape.
    """
    return {
        "ok": True,
        "account": account,
        "data": data,
        "meta": meta or {},
    }


def paginated(
    items: list[object],
    *,
    limit: int,
    offset: int,
    has_more: bool,
    account: str = "default",
) -> dict[str, object]:
    """Build a success envelope for a list endpoint with pagination metadata."""
    meta = PaginationMeta(
        limit=limit,
        offset=offset,
        has_more=has_more,
        count=len(items),
    ).model_dump()
    return success(items, account=account, meta=meta)
