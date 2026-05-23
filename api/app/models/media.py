"""Media upload, send, inspect, and download models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ._parse_modes import normalize_parse_mode
from .chats import MessageSummary


class MediaUploadRequest(BaseModel):
    """Body for registering a local file as a reusable upload reference.

    ``path`` is a path to a file the API process can read; it is resolved and
    confined inside the container's data directory (``/data``) before any IO.
    A path that escapes the data directory, does not exist, or is not a
    regular file is rejected with a structured file error. No Telegram action
    is performed: this only validates the file and returns its metadata.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to a local file to register for later sending. Resolved "
            "inside the API data directory; absolute paths outside it and "
            "parent-directory traversal are rejected."
        ),
    )


class MediaUploadRef(BaseModel):
    """Result of registering a local file for upload.

    Describes a file the API has verified is safe to send: a path-free safe
    filename, the resolved size, and the detected MIME type. The ``upload_ref``
    is the value to pass to a subsequent send-media call.
    """

    model_config = ConfigDict(extra="allow")

    upload_ref: str = Field(
        ...,
        description=(
            "Opaque reference to the registered file, accepted by the "
            "send-media endpoint's `upload_ref` field."
        ),
    )
    filename: str = Field(
        ..., description="Path-free, sanitized basename of the file."
    )
    size: int | None = Field(
        default=None, ge=0, description="File size in bytes, when known."
    )
    mime_type: str | None = Field(
        default=None,
        description="Detected MIME type, or null when it could not be guessed.",
    )


class SendMediaRequest(BaseModel):
    """Body for sending media to a chat.

    Exactly one of ``upload_ref`` (from a prior ``POST /media/uploads`` call)
    or ``path`` (a path resolved inside the data directory) identifies the
    file to send. ``caption`` is optional agent-supplied text, sanitized
    before it crosses into the outgoing Telegram action. The request is
    rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    upload_ref: str | None = Field(
        default=None,
        description=(
            "Reference returned by `POST /media/uploads`. Provide this or "
            "`path`, but not both."
        ),
    )
    path: str | None = Field(
        default=None,
        description=(
            "Path to a local file inside the data directory. Provide this or "
            "`upload_ref`, but not both."
        ),
    )
    caption: str | None = Field(
        default=None,
        max_length=1024,
        description=(
            "Optional caption for the media, up to 1024 characters; sanitized "
            "before sending."
        ),
    )
    parse_mode: str | None = Field(
        default=None,
        description=(
            "Optional caption formatting mode: 'markdown', 'md', or 'html'. "
            "Omit to send the caption verbatim."
        ),
    )
    silent: bool = Field(
        default=False,
        description=(
            "When true, send without triggering a notification for the "
            "recipient."
        ),
    )

    @field_validator("parse_mode")
    @classmethod
    def _check_parse_mode(cls, value: str | None) -> str | None:
        """Normalize and validate ``parse_mode`` against the supported set."""
        return normalize_parse_mode(value)


class MediaSummary(BaseModel):
    """Normalized metadata for media attached to a message.

    Mirrors the dict produced by :func:`app.normalize.media_to_dict`.
    ``extra="allow"`` keeps the model permissive for the same reason as
    :class:`MessageSummary`: the serializer is the source of truth.
    """

    model_config = ConfigDict(extra="allow")

    kind: str | None = Field(
        default=None,
        description="Media kind: 'document', 'photo', or 'other'.",
    )
    mime_type: str | None = Field(
        default=None, description="MIME type, when known."
    )
    size: int | None = Field(
        default=None, ge=0, description="Media size in bytes, when known."
    )
    filename: str | None = Field(
        default=None,
        description="Path-free, sanitized filename, when the media has one.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class SentMedia(BaseModel):
    """Result of sending media to a chat.

    Carries the resolved chat id and the new message id plus a normalized copy
    of the created message, so a CLI/skill can confirm the externally visible
    action and reference the message in follow-up calls.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="media_sent",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the media went to."
    )
    message_id: int | None = Field(
        default=None, description="Stable id of the newly created message."
    )
    message: MessageSummary | None = Field(
        default=None,
        description="Normalized copy of the created message, when available.",
    )


class DownloadedMedia(BaseModel):
    """Result of downloading a message's media to a project-controlled path.

    The file is written under the data directory's ``downloads`` folder; the
    response reports where it landed and its metadata. The file is never
    opened or executed — the path is returned for the caller to handle.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="media_downloaded",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the source chat."
    )
    message_id: int = Field(..., description="Id of the source message.")
    path: str = Field(
        ..., description="Path the media was written to, inside the data directory."
    )
    filename: str = Field(
        ..., description="Path-free, sanitized basename of the downloaded file."
    )
    size: int | None = Field(
        default=None, ge=0, description="Downloaded file size in bytes."
    )
    mime_type: str | None = Field(
        default=None, description="MIME type of the downloaded media, when known."
    )
    opened: bool = Field(
        default=False,
        description=(
            "Always false: downloaded files are never opened or executed "
            "automatically."
        ),
    )
