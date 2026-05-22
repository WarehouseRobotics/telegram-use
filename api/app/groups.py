"""Group and channel administration endpoints for the Telegram Client API.

This router exposes the ``Chats and Groups`` administration slice defined in
``docs/api-spec.md``:

- ``POST /chats`` — create a group or channel.
- ``POST /chats/{chat_ref}/join`` — join a chat by username or invite link.
- ``POST /chats/{chat_ref}/leave`` — leave a chat.
- ``GET /chats/{chat_ref}/members`` — list a chat's members when permitted.
- ``POST /chats/{chat_ref}/invite`` — invite users into a chat.
- ``POST /chats/{chat_ref}/admins`` — promote a user / update admin rights.
- ``DELETE /chats/{chat_ref}/admins/{user_ref}`` — remove admin rights.
- ``POST /chats/{chat_ref}/bans`` — ban or restrict a user.
- ``DELETE /chats/{chat_ref}/bans/{user_ref}`` — unban or unrestrict a user.
- ``PATCH /chats/{chat_ref}/permissions`` — set default member permissions.
- ``PATCH /chats/{chat_ref}/slow-mode`` — set the slow-mode delay.
- ``GET /chats/{chat_ref}/topics`` — list forum topics where available.
- ``POST /chats/{chat_ref}/topics`` — create a forum topic where available.
- ``GET /chats/{chat_ref}/invite-links`` — list invite links when permitted.
- ``POST /chats/{chat_ref}/invite-links`` — create an invite link.

Every endpoint here performs an administrative — and often destructive or
externally visible — Telegram action (kick/ban, promote/demote, edit defaults,
create/join/leave). Each response names the action it performed and returns
stable ids so a CLI/skill can drive a human confirmation flow before and a
clear acknowledgement after. Agent-supplied text (titles, ranks, topic names,
link labels) is sanitized before it crosses into a real Telegram action.

Every handler delegates Telegram connectivity, entity resolution, raw-request
construction, and serialization to :class:`~app.telegram.TelegramClientManager`
(supplied through the ``get_manager`` dependency so tests can override it with a
mocked manager) and reuses :mod:`app.normalize` rather than re-implementing any
of it. Responses use the shared success/pagination envelopes; failures raise
:class:`~app.errors.ApiError` and are rendered as the error envelope by the
handlers registered in :mod:`app.main`. A permission fault (the account is not
an admin) maps to ``telegram_permission_denied`` (403); an unresolvable
chat/user maps to ``telegram_entity_not_found`` (404).
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query

from app.accounts import get_manager
from app.models import (
    AdminChange,
    BanChange,
    BanUserRequest,
    ChatCreated,
    ChatMember,
    CreateChatRequest,
    CreateInviteLinkRequest,
    CreateTopicRequest,
    ForumTopic,
    InviteLink,
    InviteLinkCreated,
    InviteMembersRequest,
    InviteResult,
    MembershipChange,
    PermissionsChange,
    SetAdminRequest,
    SetPermissionsRequest,
    SlowModeChange,
    SlowModeRequest,
    SuccessEnvelope,
    TopicCreated,
    paginated,
    success,
)
from app.telegram import DEFAULT_ACCOUNT, TelegramClientManager

# The administration surface shares the ``/chats`` prefix with the chat
# discovery and message routers; this is a separate router registered in
# :mod:`app.main` so the module stays focused on the admin slice.
router = APIRouter(prefix="/chats", tags=["groups"])

# Pagination bounds shared across the list endpoints. A hard upper bound keeps
# a single response (and the upstream Telegram request) bounded.
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


@router.post(
    "",
    summary="Create a group or channel",
    description=(
        "Creates a new basic group, supergroup, or broadcast channel. This is "
        "an externally visible action: the response names the action and "
        "returns the new chat's resolved metadata so a CLI/skill can confirm "
        "it. The title is sanitized before being sent. A basic group requires "
        "at least one seed member. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[ChatCreated],
    status_code=201,
)
async def create_chat(
    body: CreateChatRequest = Body(
        ..., description="The chat title, kind, and optional seed members."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.create_chat(
        body.title,
        account,
        chat_type=body.type,
        about=body.about,
        member_refs=body.members,
    )
    return success(result, account=account)


@router.post(
    "/{chat_ref}/join",
    summary="Join a group or channel",
    description=(
        "Joins a group or channel by public username/link or by private "
        "invite link. This is an externally visible action: the response "
        "names the action and returns the resolved chat id so a CLI/skill can "
        "confirm it. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[MembershipChange],
)
async def join_chat(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.join_chat(chat_ref, account)
    return success(result, account=account)


@router.post(
    "/{chat_ref}/leave",
    summary="Leave a group or channel",
    description=(
        "Leaves a group or channel. This is an externally visible action: the "
        "response names the action and returns the resolved chat id so a "
        "CLI/skill can confirm it with the user. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[MembershipChange],
)
async def leave_chat(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.leave_chat(chat_ref, account)
    return success(result, account=account)


@router.get(
    "/{chat_ref}/members",
    summary="List a chat's members",
    description=(
        "Lists the members of a group or channel as normalized member objects, "
        "each carrying the user and their role (creator/admin/member/"
        "restricted/banned). Paginated via `limit`/`offset`; an optional "
        "`search` filters by name. Listing members can require admin "
        "permission; a permission fault maps to a 403. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[list[ChatMember]],
)
async def list_members(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum members to return.",
    ),
    offset: int = Query(
        default=0, ge=0, description="Number of members to skip."
    ),
    search: str | None = Query(
        default=None,
        description="Optional text to filter members by name.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    members, has_more = await manager.list_members(
        chat_ref, account, limit=limit, offset=offset, search=search
    )
    return paginated(
        members, limit=limit, offset=offset, has_more=has_more, account=account
    )


@router.post(
    "/{chat_ref}/invite",
    summary="Invite users into a group or channel",
    description=(
        "Invites one or more users into a group or channel. This is an "
        "externally visible action affecting other users: the response names "
        "the action and returns the resolved chat id and the invited user ids "
        "so a CLI/skill can confirm it. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[InviteResult],
)
async def invite_members(
    chat_ref: str,
    body: InviteMembersRequest = Body(
        ..., description="The user references to invite."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.invite_members(chat_ref, body.user_refs, account)
    return success(result, account=account)


@router.post(
    "/{chat_ref}/admins",
    summary="Promote a user to administrator or update admin rights",
    description=(
        "Promotes a user to administrator, or updates an existing admin's "
        "rights, in a group or channel. This is an externally visible action: "
        "the response names the action and returns the resolved chat and user "
        "ids so a CLI/skill can confirm it. An optional custom admin rank is "
        "sanitized before being sent. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[AdminChange],
)
async def set_admin(
    chat_ref: str,
    body: SetAdminRequest = Body(
        ..., description="The user to promote and the rights to grant."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_admin(
        chat_ref,
        body.user_ref,
        body.rights.model_dump(),
        account,
        rank=body.rank,
    )
    return success(result, account=account)


@router.delete(
    "/{chat_ref}/admins/{user_ref}",
    summary="Remove a user's administrator rights",
    description=(
        "Demotes an administrator back to a regular member of a group or "
        "channel. This is an externally visible action: the response names "
        "the action and returns the resolved chat and user ids so a CLI/skill "
        "can confirm it. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[AdminChange],
)
async def remove_admin(
    chat_ref: str,
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.remove_admin(chat_ref, user_ref, account)
    return success(result, account=account)


@router.post(
    "/{chat_ref}/bans",
    summary="Ban or restrict a user",
    description=(
        "Bans (removes and bars rejoining) or restricts (keeps but limits) a "
        "user in a supergroup or channel. This is a destructive, externally "
        "visible action affecting another user: the response names the action "
        "and returns the resolved chat and user ids so a CLI/skill can confirm "
        "it with the user before proceeding. Banning is not supported in basic "
        "groups. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[BanChange],
)
async def ban_user(
    chat_ref: str,
    body: BanUserRequest = Body(
        ..., description="The user to ban/restrict and the restriction terms."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    permissions = (
        body.permissions.model_dump() if body.permissions is not None else None
    )
    result = await manager.ban_user(
        chat_ref,
        body.user_ref,
        account,
        restrict=body.restrict,
        permissions=permissions,
        until_date=body.until_date,
    )
    return success(result, account=account)


@router.delete(
    "/{chat_ref}/bans/{user_ref}",
    summary="Unban or unrestrict a user",
    description=(
        "Lifts every ban and restriction on a user in a supergroup or "
        "channel. This is an externally visible action: the response names "
        "the action and returns the resolved chat and user ids so a CLI/skill "
        "can confirm it. Unbanning is not supported in basic groups. Requires "
        "an authenticated session."
    ),
    response_model=SuccessEnvelope[BanChange],
)
async def unban_user(
    chat_ref: str,
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.unban_user(chat_ref, user_ref, account)
    return success(result, account=account)


@router.patch(
    "/{chat_ref}/permissions",
    summary="Set a group's default member permissions",
    description=(
        "Updates the default permissions applied to every member of a group. "
        "This is an externally visible action affecting all members: the "
        "response names the action and returns the resolved chat id and the "
        "permissions now in effect so a CLI/skill can confirm it. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[PermissionsChange],
)
async def set_permissions(
    chat_ref: str,
    body: SetPermissionsRequest = Body(
        ..., description="The new default permissions for the chat."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_default_permissions(
        chat_ref, body.permissions.model_dump(), account
    )
    return success(result, account=account)


@router.patch(
    "/{chat_ref}/slow-mode",
    summary="Set a supergroup's slow-mode delay",
    description=(
        "Sets the slow-mode delay between a member's messages in a supergroup; "
        "a delay of 0 disables slow mode. This is an externally visible action "
        "affecting all members: the response names the action and returns the "
        "resolved chat id and the delay now in effect. Slow mode is not "
        "supported in basic groups. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[SlowModeChange],
)
async def set_slow_mode(
    chat_ref: str,
    body: SlowModeRequest = Body(
        ..., description="The slow-mode delay in seconds."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_slow_mode(chat_ref, body.seconds, account)
    return success(result, account=account)


@router.get(
    "/{chat_ref}/topics",
    summary="List a forum's topics",
    description=(
        "Lists the forum topics of a forum-enabled supergroup. Only "
        "forum-enabled supergroups have topics; for a chat without forum mode "
        "Telegram reports the feature as unavailable rather than returning a "
        "misleading empty list. `limit` bounds the result set. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[list[ForumTopic]],
)
async def list_topics(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum topics to return.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    topics = await manager.list_topics(chat_ref, account, limit=limit)
    return success(topics, account=account, meta={"count": len(topics)})


@router.post(
    "/{chat_ref}/topics",
    summary="Create a forum topic",
    description=(
        "Creates a new forum topic in a forum-enabled supergroup. This is an "
        "externally visible action: the response names the action and returns "
        "the resolved chat id and the new topic's metadata so a CLI/skill can "
        "confirm it. The topic title is sanitized before being sent. Requires "
        "an authenticated session."
    ),
    response_model=SuccessEnvelope[TopicCreated],
    status_code=201,
)
async def create_topic(
    chat_ref: str,
    body: CreateTopicRequest = Body(
        ..., description="The topic title and optional icon color."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.create_topic(
        chat_ref, body.title, account, icon_color=body.icon_color
    )
    return success(result, account=account)


@router.get(
    "/{chat_ref}/invite-links",
    summary="List a chat's invite links",
    description=(
        "Lists the invite links the account created for a group or channel. "
        "Listing invite links requires admin permission; a permission fault "
        "maps to a 403. `limit` bounds the result set. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[list[InviteLink]],
)
async def list_invite_links(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum invite links to return.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    links = await manager.list_invite_links(chat_ref, account, limit=limit)
    return success(links, account=account, meta={"count": len(links)})


@router.post(
    "/{chat_ref}/invite-links",
    summary="Create an invite link",
    description=(
        "Creates a new invite link for a group or channel, optionally bounded "
        "by an expiry timestamp and a usage limit. This is an externally "
        "visible action: the response names the action and returns the "
        "resolved chat id and the new link so a CLI/skill can confirm it. The "
        "optional link label is sanitized before being sent. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[InviteLinkCreated],
    status_code=201,
)
async def create_invite_link(
    chat_ref: str,
    body: CreateInviteLinkRequest = Body(
        default=CreateInviteLinkRequest(),
        description="Optional expiry, usage limit, and label for the link.",
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.create_invite_link(
        chat_ref,
        account,
        expire_date=body.expire_date,
        usage_limit=body.usage_limit,
        title=body.title,
    )
    return success(result, account=account)
