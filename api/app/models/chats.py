"""Chat, message, read-receipt, write, and reaction models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ._parse_modes import normalize_parse_mode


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


class MessageReactionCount(BaseModel):
    """Aggregate count for one reaction on a message."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(
        ...,
        description=(
            "Reaction kind: 'emoji', 'custom_emoji', 'paid', or 'unknown'."
        ),
    )
    emoji: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Sanitized emoji text for standard emoji reactions.",
    )
    custom_emoji_id: int | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Telegram document id for custom emoji reactions.",
    )
    count: int = Field(
        ...,
        ge=0,
        description="Number of times this reaction appears on the message.",
    )


class MessageReactionsSummary(BaseModel):
    """Aggregate reaction counts for a message, without reactor identities."""

    model_config = ConfigDict(extra="forbid")

    counts: list[MessageReactionCount] = Field(
        default_factory=list,
        description="Per-reaction aggregate counts.",
    )
    total_count: int = Field(
        default=0,
        ge=0,
        description="Sum of all included reaction counts.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks reaction text fields as sanitized untrusted data.",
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
    reactions: MessageReactionsSummary | None = Field(
        default=None,
        description=(
            "Aggregate message reaction counts, or null when Telegram did not "
            "provide reaction metadata. Reactor identities are never included."
        ),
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

class SendMessageRequest(BaseModel):
    """Body for sending a new message or a reply.

    ``text`` is required and bounded to Telegram's 4096-character message
    limit. ``parse_mode`` is optional; when omitted the text is sent verbatim
    with no formatting-entity parsing. ``silent`` suppresses the recipient's
    notification; the request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description="Message body to send. 1-4096 characters.",
    )
    parse_mode: str | None = Field(
        default=None,
        description=(
            "Optional formatting mode: 'markdown', 'md', or 'html'. Omit to "
            "send the text verbatim with no entity parsing."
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


class SetReactionRequest(BaseModel):
    """Body for setting a reaction on a message.

    ``emoji`` is the reaction to apply — a single standard emoji string. The
    request is rejected for any unknown field. Clearing a reaction uses the
    ``DELETE`` verb instead and needs no body.
    """

    model_config = ConfigDict(extra="forbid")

    emoji: str = Field(
        ...,
        min_length=1,
        max_length=32,
        description=(
            "The emoji reaction to apply, e.g. a thumbs-up character. Bounded "
            "to 32 characters so a single emoji with skin-tone/ZWJ sequences "
            "still fits."
        ),
    )
    big: bool = Field(
        default=False,
        description="When true, play the reaction as a large animation.",
    )


class SentMessage(BaseModel):
    """Result of sending or replying to a message.

    Carries the resolved chat id and the new message id plus a normalized copy
    of the created message, so a CLI/skill can confirm the externally visible
    action and reference the message in follow-up calls.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="message_sent",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the message went to."
    )
    message_id: int | None = Field(
        default=None, description="Stable id of the newly created message."
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Id of the message replied to, when this was a reply.",
    )
    message: MessageSummary | None = Field(
        default=None,
        description="Normalized copy of the created message, when available.",
    )


class MessageDeletion(BaseModel):
    """Result of deleting a message."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(
        default="message_deleted",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the message was in."
    )
    message_id: int = Field(..., description="Id of the deleted message.")
    deleted: bool = Field(
        ..., description="True when Telegram accepted the deletion."
    )
    revoke: bool = Field(
        default=True,
        description=(
            "True when the message was deleted for everyone, not only the "
            "account's own copy."
        ),
    )


class ReactionResult(BaseModel):
    """Result of setting or clearing a reaction on a message."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'reaction_set' or 'reaction_cleared'."
        ),
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the message is in."
    )
    message_id: int = Field(..., description="Id of the reacted-to message.")
    emoji: str | None = Field(
        default=None,
        description=(
            "The reaction emoji that was set, sanitized; null when the "
            "reaction was cleared."
        ),
    )
