"""Group and channel administration models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .chats import ChatSummary
from .contacts import UserSummary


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
