"""Message draft models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Draft(BaseModel):
    """A normalized Telegram message draft.

    Mirrors the dict produced by :func:`app.normalize.draft_to_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth. The draft body is sanitized untrusted text.
    """

    model_config = ConfigDict(extra="allow")

    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the draft belongs to."
    )
    text: str | None = Field(
        default=None, description="Draft body, sanitized; null when empty."
    )
    date: str | None = Field(
        default=None, description="ISO 8601 timestamp of the draft, when known."
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Id of the message the draft replies to, when set.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class SaveDraftRequest(BaseModel):
    """Body for saving a message draft in a chat.

    ``text`` is the agent-supplied draft body, sanitized before it crosses
    into the Telegram action. ``reply_to`` optionally threads the draft under
    an existing message. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description="Draft body to save. 1-4096 characters.",
    )
    reply_to: int | None = Field(
        default=None,
        ge=1,
        description="Optional id of the message this draft replies to.",
    )


class DraftChange(BaseModel):
    """Result of saving or clearing a message draft."""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description="Stable action label: 'draft_saved' or 'draft_cleared'.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the draft is in."
    )
    draft: Draft | None = Field(
        default=None,
        description="Normalized copy of the saved draft; null when cleared.",
    )
