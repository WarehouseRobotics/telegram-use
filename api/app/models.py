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


class AccountSummary(BaseModel):
    """Safe summary of one configured account.

    Contains no secrets by construction: never the API hash, the session
    string, a phone number, or a file session path.
    """

    model_config = ConfigDict(extra="forbid")

    account: str = Field(..., description="Stable account label.")
    session_mode: str = Field(
        ..., description="Session backend for this account: 'file' or 'string'."
    )
    credentials_configured: bool = Field(
        ..., description="True when this account has API id and hash set."
    )
    connected: bool = Field(
        ..., description="True when the Telethon client is currently connected."
    )
    authorized: bool = Field(
        ...,
        description=(
            "True when the session is authenticated against Telegram. "
            "False when no client has been connected yet."
        ),
    )


class AccountUser(BaseModel):
    """The authenticated account's own Telegram user, with safe fields only.

    User-controlled display text is sanitized before it reaches this model;
    no phone number is ever included.
    """

    model_config = ConfigDict(extra="forbid")

    id: int = Field(..., description="Stable Telegram user id.")
    username: str | None = Field(
        default=None, description="Public username, sanitized; null when unset."
    )
    first_name: str | None = Field(
        default=None, description="First name, sanitized; null when unset."
    )
    last_name: str | None = Field(
        default=None, description="Last name, sanitized; null when unset."
    )
    is_bot: bool = Field(
        default=False, description="True when the account is a bot account."
    )
    is_premium: bool = Field(
        default=False, description="True when the account has Telegram Premium."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class ConnectionState(BaseModel):
    """Result of a connect/disconnect lifecycle operation."""

    model_config = ConfigDict(extra="forbid")

    account: str = Field(..., description="Account label the operation targeted.")
    connected: bool = Field(
        ..., description="True when the client is connected after the operation."
    )
    authorized: bool = Field(
        ..., description="True when the connected session is authenticated."
    )
    session_mode: str = Field(
        ..., description="Session backend for this account: 'file' or 'string'."
    )


class ChatSummary(BaseModel):
    """A normalized Telegram chat, channel, or private peer.

    Mirrors the dict produced by :func:`app.normalize.chat_to_dict` (a private
    dialog's peer is serialized as a user, so identity fields may be present
    instead of ``title``). ``extra="allow"`` keeps the model permissive: it is
    a documentation/discovery aid for the OpenAPI schema rather than a strict
    validator, since the serializers are the single source of truth.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable Telegram peer id.")
    type: str | None = Field(
        default=None,
        description=(
            "Peer kind: 'group', 'supergroup', or 'channel'. Absent for a "
            "private peer, which is serialized as a user object instead."
        ),
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class MessageSummary(BaseModel):
    """A normalized Telegram message.

    Mirrors the dict produced by :func:`app.normalize.message_to_dict`.
    ``extra="allow"`` keeps the model permissive for the same reason as
    :class:`ChatSummary`.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable message id.")
    date: str | None = Field(
        default=None, description="ISO 8601 timestamp, when known."
    )
    text: str | None = Field(
        default=None,
        description="Message body or media caption, sanitized; null when empty.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class MessageLink(BaseModel):
    """A public/private link to a single message, when one is available."""

    model_config = ConfigDict(extra="forbid")

    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the message belongs to."
    )
    message_id: int = Field(..., description="Target message id.")
    link: str | None = Field(
        default=None,
        description=(
            "A t.me link to the message, or null when the chat has no public "
            "username and no shareable private link is available."
        ),
    )


class ReadReceipt(BaseModel):
    """Result of marking a chat's messages as read."""

    model_config = ConfigDict(extra="forbid")

    chat_id: int | None = Field(
        default=None, description="Stable id of the chat that was marked read."
    )
    marked_read: bool = Field(
        ..., description="True when the read acknowledgement was accepted."
    )
    max_id: int | None = Field(
        default=None,
        description="Message id up to which the chat was marked read, when given.",
    )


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
