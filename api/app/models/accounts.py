"""Account lifecycle and identity response models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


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
