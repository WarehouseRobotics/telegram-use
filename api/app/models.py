"""Typed response models for the Telegram Client API.

These Pydantic models define the v1 response contract and drive the OpenAPI
schema at ``/openapi.json`` and ``/docs``. Every endpoint added in later
slices should declare a ``response_model`` built from these types so the
schema stays complete enough for an agent to discover behavior.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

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


# --- message write / reaction request and response models ------------------
#
# These cover the message WRITE surface: sending, replying, deleting, and
# reaction management. The request models validate the agent-supplied payload
# (text length, parse mode); the response/action models describe the
# externally visible action precisely so the CLI/skill can drive a human
# confirmation flow before and a clear acknowledgement after.

# Telegram parse modes Telethon accepts for outgoing message formatting. ``None``
# (the default) sends text verbatim with no entity parsing.
_PARSE_MODES = ("markdown", "md", "html")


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
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in _PARSE_MODES:
            raise ValueError(
                "parse_mode must be one of: " + ", ".join(_PARSE_MODES)
            )
        return normalized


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


# --- media request and response models -------------------------------------
#
# These cover the media surface: registering a local file for upload, sending
# media to a chat, inspecting a message's attached media, and downloading
# media into a project-controlled path. File paths are always resolved and
# confined inside the container's data directory by the manager; the request
# models only carry the agent-supplied intent. Request models use
# ``extra="forbid"`` so an unknown field is rejected; response models use
# ``extra="allow"`` because the ``normalize.py`` serializers remain the single
# source of truth for media metadata shape.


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
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in _PARSE_MODES:
            raise ValueError(
                "parse_mode must be one of: " + ", ".join(_PARSE_MODES)
            )
        return normalized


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


# --- contacts request and response models ----------------------------------
#
# These cover the contacts surface: listing/searching contacts, adding and
# deleting a contact, blocking/unblocking a user, inspecting the direct chat
# with a contact, and listing recent direct-contact interactions. The add
# request validates the agent-supplied identity payload; the action/response
# models name each externally visible mutation precisely so the CLI/skill can
# drive a human confirmation flow. ``UserSummary`` mirrors the dict produced by
# :func:`app.normalize.user_to_dict` and uses ``extra="allow"`` so the
# serializer remains the single source of truth for the user payload shape.


class UserSummary(BaseModel):
    """A normalized Telegram user.

    Mirrors the dict produced by :func:`app.normalize.user_to_dict`.
    ``extra="allow"`` keeps the model permissive: it is a documentation aid for
    the OpenAPI schema rather than a strict validator, since the serializer is
    the single source of truth. No phone number is ever included.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable Telegram user id.")
    type: str | None = Field(
        default=None, description="Always 'user' for a user object."
    )
    username: str | None = Field(
        default=None, description="Public username, sanitized; null when unset."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class AddContactRequest(BaseModel):
    """Body for adding a Telegram contact.

    ``user_ref`` identifies the user to add — a numeric id, an ``@username``, a
    ``t.me`` link, or a phone number. ``first_name`` is required because
    Telegram's add-contact API stores the contact under a name the account
    chooses; ``last_name`` is optional. Both names are agent-supplied and are
    sanitized before they cross into the Telegram action. The request is
    rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    user_ref: str = Field(
        ...,
        min_length=1,
        description=(
            "Reference to the user to add as a contact: a numeric id, an "
            "@username, a t.me link, or a phone number."
        ),
    )
    first_name: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description="First name to store the contact under. 1-256 characters.",
    )
    last_name: str | None = Field(
        default=None,
        max_length=256,
        description="Optional last name to store the contact under.",
    )


class ContactMutation(BaseModel):
    """Result of an add/delete/block/unblock contact action.

    Names the action and returns the resolved, stable user id so a CLI/skill
    can confirm the externally visible effect. The optional ``user`` carries a
    normalized copy of the affected user when Telegram returned one.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'contact_added', 'contact_deleted', "
            "'user_blocked', or 'user_unblocked'."
        ),
    )
    user_id: int | None = Field(
        default=None, description="Stable id of the affected Telegram user."
    )
    user: UserSummary | None = Field(
        default=None,
        description="Normalized copy of the affected user, when available.",
    )


class DirectChat(BaseModel):
    """Metadata for the one-to-one direct chat with a contact.

    The direct chat between the account and a user is the user peer itself, so
    this carries the resolved user id alongside the normalized peer object.
    """

    model_config = ConfigDict(extra="allow")

    user_id: int | None = Field(
        default=None, description="Stable id of the user the chat is with."
    )
    chat: UserSummary | None = Field(
        default=None,
        description="Normalized user peer for the direct chat.",
    )
    is_contact: bool = Field(
        default=False,
        description="True when the user is in the account's contact list.",
    )


# --- group and channel administration request and response models ----------
#
# These cover the group/channel ADMINISTRATION surface: creating a
# group/channel, joining/leaving, listing members, inviting users, managing
# admin rights, banning/restricting/unbanning users, default permissions, slow
# mode, forum topics, and invite links. Request models use ``extra="forbid"``
# so an unknown field is rejected; the action/response models name each
# externally visible mutation precisely and carry the resolved stable ids so a
# CLI/skill can run a human confirmation flow. The models that mirror a
# ``normalize.py`` serializer use ``extra="allow"`` because that serializer is
# the single source of truth for the payload shape.


class CreateChatRequest(BaseModel):
    """Body for creating a new group or channel.

    ``title`` is the agent-supplied name, sanitized before it crosses into the
    Telegram action. ``type`` selects the chat kind: ``group`` (a small basic
    group), ``supergroup`` (a megagroup channel), or ``channel`` (a broadcast
    channel). ``about`` is an optional description used for supergroup/channel
    creation. ``members`` is an optional list of user references to seed the
    chat with. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description="Title for the new chat. 1-256 characters.",
    )
    type: str = Field(
        default="group",
        description=(
            "Chat kind to create: 'group' (basic group), 'supergroup' "
            "(megagroup), or 'channel' (broadcast channel)."
        ),
    )
    about: str | None = Field(
        default=None,
        max_length=255,
        description=(
            "Optional description for a supergroup or channel; ignored for a "
            "basic group, which has no description."
        ),
    )
    members: list[str] = Field(
        default_factory=list,
        description=(
            "Optional user references to add to the new chat on creation. A "
            "basic group requires at least one member."
        ),
    )

    @field_validator("type")
    @classmethod
    def _check_type(cls, value: str) -> str:
        """Normalize and validate the chat ``type`` against the supported set."""
        normalized = value.strip().lower()
        if normalized not in ("group", "supergroup", "channel"):
            raise ValueError(
                "type must be one of: group, supergroup, channel"
            )
        return normalized


class InviteMembersRequest(BaseModel):
    """Body for inviting one or more users into a group or channel.

    ``user_refs`` is a non-empty list of user references — numeric ids,
    ``@username`` handles, or phone numbers. The request is rejected for any
    unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    user_refs: list[str] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="User references to invite. 1-100 entries.",
    )


class AdminRights(BaseModel):
    """The set of administrator rights to grant a user.

    Each flag mirrors a Telegram ``ChatAdminRights`` capability. Omitted flags
    default to ``false``. When every flag is ``false`` the user is still
    promoted to an administrator with no special powers; removing admin status
    entirely uses the ``DELETE`` admin route instead.
    """

    model_config = ConfigDict(extra="forbid")

    change_info: bool = Field(
        default=False, description="May change the chat title, photo, and info."
    )
    post_messages: bool = Field(
        default=False, description="May post messages (broadcast channels)."
    )
    edit_messages: bool = Field(
        default=False, description="May edit others' messages (channels)."
    )
    delete_messages: bool = Field(
        default=False, description="May delete others' messages."
    )
    ban_users: bool = Field(
        default=False, description="May ban or restrict users."
    )
    invite_users: bool = Field(
        default=False, description="May invite new users."
    )
    pin_messages: bool = Field(
        default=False, description="May pin messages."
    )
    add_admins: bool = Field(
        default=False, description="May add new administrators."
    )
    manage_call: bool = Field(
        default=False, description="May manage group video/voice calls."
    )
    anonymous: bool = Field(
        default=False, description="The admin's actions are anonymous."
    )


class SetAdminRequest(BaseModel):
    """Body for promoting a user to administrator or updating their rights.

    ``user_ref`` identifies the user to promote. ``rights`` is the set of admin
    capabilities to grant; omit it to grant a default administrator with no
    special powers. ``rank`` is an optional custom admin title, sanitized
    before it crosses into the Telegram action. The request is rejected for any
    unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    user_ref: str = Field(
        ...,
        min_length=1,
        description="Reference to the user to promote to administrator.",
    )
    rights: AdminRights = Field(
        default_factory=AdminRights,
        description="Administrator rights to grant the user.",
    )
    rank: str | None = Field(
        default=None,
        max_length=16,
        description=(
            "Optional custom admin title (rank), up to 16 characters; "
            "sanitized before sending."
        ),
    )


class ChatPermissions(BaseModel):
    """The set of default permissions for a group's members.

    Each flag mirrors a Telegram ``ChatBannedRights`` permission (expressed
    here positively: ``true`` means the action is allowed). Omitted flags
    default to ``true`` so a partial update grants the unspecified permissions
    rather than silently revoking them.
    """

    model_config = ConfigDict(extra="forbid")

    send_messages: bool = Field(
        default=True, description="Members may send text messages."
    )
    send_media: bool = Field(
        default=True, description="Members may send media."
    )
    send_stickers: bool = Field(
        default=True, description="Members may send stickers and GIFs."
    )
    send_polls: bool = Field(
        default=True, description="Members may send polls."
    )
    embed_links: bool = Field(
        default=True, description="Members may send messages with link previews."
    )
    change_info: bool = Field(
        default=True, description="Members may change the chat info."
    )
    invite_users: bool = Field(
        default=True, description="Members may invite new users."
    )
    pin_messages: bool = Field(
        default=True, description="Members may pin messages."
    )


class BanUserRequest(BaseModel):
    """Body for banning or restricting a user in a group or channel.

    ``user_ref`` identifies the user. When ``restrict`` is false (the default)
    the user is fully banned (removed and barred from rejoining). When
    ``restrict`` is true the user stays in the chat but loses the permissions
    set to false on the optional ``permissions`` object — a partial restriction
    rather than a full ban. ``until_date`` is an optional Unix timestamp after
    which the ban/restriction lifts; omit it for a permanent action. The
    request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    user_ref: str = Field(
        ...,
        min_length=1,
        description="Reference to the user to ban or restrict.",
    )
    restrict: bool = Field(
        default=False,
        description=(
            "When false, fully ban (remove) the user. When true, keep the "
            "user but apply the restriction in `permissions`."
        ),
    )
    permissions: ChatPermissions | None = Field(
        default=None,
        description=(
            "Permissions the restricted user keeps; only consulted when "
            "`restrict` is true. Omit to fall back to a full restriction."
        ),
    )
    until_date: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Optional Unix timestamp after which the ban/restriction lifts; "
            "omit for a permanent action."
        ),
    )


class SetPermissionsRequest(BaseModel):
    """Body for updating a group's default member permissions.

    ``permissions`` carries the new default permission set; any omitted flag
    defaults to allowed. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    permissions: ChatPermissions = Field(
        ..., description="The new default permissions for the chat's members."
    )


class SlowModeRequest(BaseModel):
    """Body for setting a supergroup's slow-mode delay.

    ``seconds`` is the per-user delay between messages; ``0`` disables slow
    mode. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    seconds: int = Field(
        ...,
        ge=0,
        le=3600,
        description=(
            "Slow-mode delay in seconds between a member's messages; 0 "
            "disables slow mode. Telegram accepts a bounded set of values."
        ),
    )


class CreateTopicRequest(BaseModel):
    """Body for creating a forum topic in a forum-enabled supergroup.

    ``title`` is the agent-supplied topic name, sanitized before it crosses
    into the Telegram action. ``icon_color`` is an optional RGB color for the
    topic icon. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Title for the new forum topic. 1-128 characters.",
    )
    icon_color: int | None = Field(
        default=None,
        ge=0,
        le=0xFFFFFF,
        description="Optional RGB color for the topic icon.",
    )


class CreateInviteLinkRequest(BaseModel):
    """Body for creating a new invite link for a group or channel.

    All fields are optional: ``expire_date`` is a Unix timestamp after which
    the link stops working; ``usage_limit`` caps how many users may join
    through it; ``title`` is an optional admin-facing label, sanitized before
    sending. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    expire_date: int | None = Field(
        default=None,
        ge=0,
        description="Optional Unix timestamp after which the link expires.",
    )
    usage_limit: int | None = Field(
        default=None,
        ge=1,
        le=100000,
        description="Optional maximum number of users who may join via the link.",
    )
    title: str | None = Field(
        default=None,
        max_length=32,
        description="Optional admin-facing label for the link; sanitized.",
    )


class ChatMember(BaseModel):
    """A normalized member/participant of a group or channel.

    Mirrors the dict produced by :func:`app.normalize.participant_to_dict`: the
    member's normalized user object plus a ``role`` describing their standing
    (``creator``, ``admin``, ``member``, ``restricted``, or ``banned``).
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth.
    """

    model_config = ConfigDict(extra="allow")

    user: UserSummary | None = Field(
        default=None, description="Normalized user object for the member."
    )
    role: str | None = Field(
        default=None,
        description=(
            "Member standing: 'creator', 'admin', 'member', 'restricted', or "
            "'banned'."
        ),
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class ForumTopic(BaseModel):
    """A normalized forum topic of a forum-enabled supergroup.

    Mirrors the dict produced by :func:`app.normalize.topic_to_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable topic id.")
    title: str | None = Field(
        default=None, description="Topic title, sanitized; null when empty."
    )
    closed: bool = Field(
        default=False, description="True when the topic is closed."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class InviteLink(BaseModel):
    """A normalized invite link for a group or channel.

    Mirrors the dict produced by :func:`app.normalize.invite_link_to_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth.
    """

    model_config = ConfigDict(extra="allow")

    link: str | None = Field(default=None, description="The t.me invite URL.")
    revoked: bool = Field(
        default=False, description="True when the link has been revoked."
    )
    usage_limit: int | None = Field(
        default=None, description="Maximum joins allowed via the link, when set."
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class ChatCreated(BaseModel):
    """Result of creating a new group or channel.

    Names the action and carries the resolved chat metadata so a CLI/skill can
    confirm the externally visible creation.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="chat_created",
        description="Stable action label describing what happened.",
    )
    chat: ChatSummary | None = Field(
        default=None, description="Normalized metadata for the new chat."
    )


class MembershipChange(BaseModel):
    """Result of a join or leave action on a chat.

    Names the action and carries the resolved chat id so a CLI/skill can
    confirm the externally visible membership change.
    """

    model_config = ConfigDict(extra="forbid")

    action: str = Field(
        ...,
        description="Stable action label: 'chat_joined' or 'chat_left'.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat that was joined/left."
    )


class AdminChange(BaseModel):
    """Result of granting or removing administrator rights.

    Names the action and carries the resolved chat and user ids so a CLI/skill
    can confirm the externally visible rights change.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description="Stable action label: 'admin_granted' or 'admin_removed'.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the change applies to."
    )
    user_id: int | None = Field(
        default=None, description="Stable id of the affected user."
    )
    user: UserSummary | None = Field(
        default=None,
        description="Normalized copy of the affected user, when available.",
    )


class BanChange(BaseModel):
    """Result of a ban, restrict, or unban action.

    Names the action and carries the resolved chat and user ids so a CLI/skill
    can confirm the externally visible — and potentially destructive — change.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'user_banned', 'user_restricted', or "
            "'user_unbanned'."
        ),
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the change applies to."
    )
    user_id: int | None = Field(
        default=None, description="Stable id of the affected user."
    )
    user: UserSummary | None = Field(
        default=None,
        description="Normalized copy of the affected user, when available.",
    )


class PermissionsChange(BaseModel):
    """Result of updating a chat's default member permissions."""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="permissions_updated",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the change applies to."
    )
    permissions: ChatPermissions | None = Field(
        default=None, description="The default permissions now in effect."
    )


class SlowModeChange(BaseModel):
    """Result of updating a supergroup's slow-mode delay."""

    model_config = ConfigDict(extra="forbid")

    action: str = Field(
        default="slow_mode_updated",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the change applies to."
    )
    seconds: int = Field(
        ..., ge=0, description="The slow-mode delay now in effect, in seconds."
    )


class InviteResult(BaseModel):
    """Result of inviting one or more users into a chat."""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="users_invited",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat users were invited to."
    )
    invited_user_ids: list[int] = Field(
        default_factory=list,
        description="Stable ids of the users invited.",
    )


class TopicCreated(BaseModel):
    """Result of creating a forum topic."""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="topic_created",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the forum the topic is in."
    )
    topic: ForumTopic | None = Field(
        default=None, description="Normalized metadata for the new topic."
    )


class InviteLinkCreated(BaseModel):
    """Result of creating an invite link for a chat."""

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        default="invite_link_created",
        description="Stable action label describing what happened.",
    )
    chat_id: int | None = Field(
        default=None, description="Stable id of the chat the link is for."
    )
    invite_link: InviteLink | None = Field(
        default=None, description="The newly created invite link."
    )


# --- profile, folders, and drafts request and response models --------------
#
# These cover the PROFILE, FOLDERS, and DRAFTS surface: reading and updating
# the account's own profile (name, bio, username) and profile photo, managing
# Telegram dialog folders (list/create/update/reorder/delete), and managing
# message drafts (list/save/clear). Request models use ``extra="forbid"`` so an
# unknown field is rejected; the action/response models name each externally
# visible mutation precisely so a CLI/skill can drive a human confirmation
# flow. The models that mirror a ``normalize.py`` serializer use
# ``extra="allow"`` because that serializer is the single source of truth.


class UpdateProfileRequest(BaseModel):
    """Body for updating the authenticated account's own profile.

    Every field is optional; only the fields that are present are changed.
    ``first_name``, ``last_name``, and ``bio`` are agent-supplied free text,
    sanitized before they cross into the Telegram action. The request is
    rejected for any unknown field, and for a body that sets no field at all.
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = Field(
        default=None,
        max_length=64,
        description="New first name; omit to leave it unchanged.",
    )
    last_name: str | None = Field(
        default=None,
        max_length=64,
        description="New last name; omit to leave it unchanged.",
    )
    bio: str | None = Field(
        default=None,
        max_length=70,
        description=(
            "New bio/about text, up to 70 characters; omit to leave it "
            "unchanged."
        ),
    )

    @field_validator("first_name", "last_name", "bio")
    @classmethod
    def _not_blank(cls, value: str | None) -> str | None:
        """Reject a field that is present but empty/whitespace-only.

        Sending a present-but-blank field is almost always a mistake; an
        omitted field (``None``) is the way to leave a value unchanged.
        ``first_name``/``last_name`` may be cleared deliberately, so an empty
        string is allowed to pass through and is treated as a clear by the
        manager; only stray whitespace is rejected here.
        """
        if value is None:
            return None
        if value and not value.strip():
            raise ValueError(
                "Field must not be whitespace-only; omit it to leave it "
                "unchanged."
            )
        return value


class SetUsernameRequest(BaseModel):
    """Body for setting or clearing the account's public username.

    ``username`` is the new public username, without a leading ``@``. An empty
    string clears the username. The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    username: str = Field(
        ...,
        max_length=32,
        description=(
            "New public username without a leading '@'. Pass an empty string "
            "to remove the current username."
        ),
    )


class SetProfilePhotoRequest(BaseModel):
    """Body for setting the account's profile photo from a local file.

    ``path`` is a path to an image file the API process can read; it is
    resolved and confined inside the container's data directory before any IO,
    exactly like the media-upload surface. The request is rejected for any
    unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        ...,
        min_length=1,
        description=(
            "Path to a local image file to set as the profile photo. "
            "Resolved inside the API data directory; absolute paths outside "
            "it and parent-directory traversal are rejected."
        ),
    )


class AccountProfile(BaseModel):
    """The authenticated account's own profile, with safe fields only.

    Mirrors the dict produced by :func:`app.normalize.me_to_safe_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth. ``bio`` is present only when the profile was
    fetched as a full user. No phone number is ever included.
    """

    model_config = ConfigDict(extra="allow")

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
    bio: str | None = Field(
        default=None,
        description="Bio/about text, sanitized; null when unset or unknown.",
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


class ProfileUpdate(BaseModel):
    """Result of updating the account's profile or username.

    Names the action and carries the account's profile after the change so a
    CLI/skill can confirm the externally visible effect.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'profile_updated', 'username_updated', "
            "'profile_photo_updated', or 'profile_photo_deleted'."
        ),
    )
    profile: AccountProfile | None = Field(
        default=None,
        description="The account's profile after the change, when available.",
    )


class PrivacySettings(BaseModel):
    """A read-only summary of the account's global privacy settings.

    A privacy-facing read helper for agents. The fields mirror Telegram's
    ``GlobalPrivacySettings`` flags; they describe account-wide privacy
    behavior and contain no secrets.
    """

    model_config = ConfigDict(extra="allow")

    archive_and_mute_new_noncontact_peers: bool | None = Field(
        default=None,
        description=(
            "True when new chats from non-contacts are auto-archived and "
            "muted."
        ),
    )
    keep_archived_unmuted: bool | None = Field(
        default=None,
        description="True when unmuted chats are kept out of the archive.",
    )
    keep_archived_folders: bool | None = Field(
        default=None,
        description="True when archived folders are kept archived.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks the payload as derived from safe, secret-free data.",
    )


class CreateFolderRequest(BaseModel):
    """Body for creating a new Telegram dialog folder.

    ``title`` is the agent-supplied folder name, sanitized before it crosses
    into the Telegram action. ``include`` and ``exclude`` are optional lists of
    chat references that seed the folder's inclusion/exclusion sets. The
    optional structural flags mirror Telegram's dialog-filter flags. The
    request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        ...,
        min_length=1,
        max_length=12,
        description="Title for the new folder. 1-12 characters.",
    )
    include: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Chat references to include in the folder.",
    )
    exclude: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Chat references to exclude from the folder.",
    )
    contacts: bool = Field(
        default=False, description="Include all chats with contacts."
    )
    non_contacts: bool = Field(
        default=False, description="Include all chats with non-contacts."
    )
    groups: bool = Field(default=False, description="Include all group chats.")
    broadcasts: bool = Field(
        default=False, description="Include all broadcast channels."
    )
    bots: bool = Field(default=False, description="Include all bot chats.")
    exclude_muted: bool = Field(
        default=False, description="Exclude muted chats from the folder."
    )
    exclude_read: bool = Field(
        default=False, description="Exclude fully-read chats from the folder."
    )
    exclude_archived: bool = Field(
        default=False, description="Exclude archived chats from the folder."
    )


class UpdateFolderRequest(BaseModel):
    """Body for updating an existing Telegram dialog folder.

    Every field is optional; only the fields that are present are changed. A
    folder's full inclusion/exclusion set is replaced when ``include`` /
    ``exclude`` is provided. The request is rejected for any unknown field and
    for a body that sets no field at all.
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="New folder title; omit to leave it unchanged.",
    )
    include: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Replacement set of included chat references; omit to leave the "
            "current set unchanged."
        ),
    )
    exclude: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Replacement set of excluded chat references; omit to leave the "
            "current set unchanged."
        ),
    )


class ReorderFoldersRequest(BaseModel):
    """Body for reordering the account's dialog folders.

    ``order`` is the complete list of folder ids in their new display order.
    The request is rejected for any unknown field.
    """

    model_config = ConfigDict(extra="forbid")

    order: list[int] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Folder ids in their new display order.",
    )


class Folder(BaseModel):
    """A normalized Telegram dialog folder.

    Mirrors the dict produced by :func:`app.normalize.folder_to_dict`.
    ``extra="allow"`` keeps the model permissive since the serializer is the
    single source of truth. The implicit "All chats" folder is reported with
    ``id`` 0 and ``is_default`` true.
    """

    model_config = ConfigDict(extra="allow")

    id: int | None = Field(default=None, description="Stable folder id.")
    title: str | None = Field(
        default=None,
        description="Folder title, sanitized; null for the default folder.",
    )
    is_default: bool = Field(
        default=False,
        description="True for the implicit, un-editable 'All chats' folder.",
    )
    sanitized: bool = Field(
        default=True,
        description="Marks user-controlled text fields as sanitized untrusted data.",
    )


class FolderChange(BaseModel):
    """Result of creating, updating, reordering, or deleting a folder.

    Names the action and carries the affected folder id(s) so a CLI/skill can
    confirm the change.
    """

    model_config = ConfigDict(extra="allow")

    action: str = Field(
        ...,
        description=(
            "Stable action label: 'folder_created', 'folder_updated', "
            "'folders_reordered', or 'folder_deleted'."
        ),
    )
    folder_id: int | None = Field(
        default=None,
        description="Stable id of the affected folder, when a single one.",
    )
    folder: Folder | None = Field(
        default=None,
        description="Normalized metadata for the affected folder, when available.",
    )
    order: list[int] | None = Field(
        default=None,
        description="The folder id order now in effect, for a reorder action.",
    )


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
