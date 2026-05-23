"""System and health response models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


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
