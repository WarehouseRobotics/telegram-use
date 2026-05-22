"""Chat discovery and message-read endpoints for the Telegram Client API.

This router exposes the read-first slice of the ``Chats and Groups`` and
``Messages`` surfaces defined in ``docs/api-spec.md``:

- ``GET /chats`` — list the account's dialogs.
- ``GET /chats/{chat_ref}`` — chat metadata visible to the account.
- ``GET /chats/{chat_ref}/messages`` — recent messages in a chat.
- ``GET /chats/{chat_ref}/messages/search`` — search messages in a chat.
- ``GET /chats/{chat_ref}/messages/{message_id}`` — inspect one message.
- ``GET /chats/{chat_ref}/messages/{message_id}/context`` — messages around a
  target message.
- ``GET /chats/{chat_ref}/messages/{message_id}/link`` — a shareable link.
- ``POST /chats/{chat_ref}/read`` — mark a chat's messages as read.
- ``GET /users/{user_ref}/common-chats`` — chats in common with a user.

Every handler delegates Telegram connectivity and serialization to
:class:`~app.telegram.TelegramClientManager`, supplied through the
``get_manager`` dependency so tests can override it with a mocked manager.
Entity-reference parsing/resolution and serialization are reused from
:mod:`app.normalize` via the manager; this module does not re-implement any of
it. Responses use the shared success/pagination envelopes; failures raise
:class:`~app.errors.ApiError` and are rendered as the error envelope by the
handlers registered in :mod:`app.main`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.accounts import get_manager
from app.models import (
    ChatSummary,
    MessageLink,
    MessageSummary,
    ReadReceipt,
    SuccessEnvelope,
    paginated,
    success,
)
from app.telegram import DEFAULT_ACCOUNT, TelegramClientManager

# Two routers: one for the chat-scoped surface, one for the single
# ``/users/{user_ref}/common-chats`` route. Both are registered in
# :mod:`app.main`.
router = APIRouter(prefix="/chats", tags=["chats"])
users_router = APIRouter(prefix="/users", tags=["chats"])

# Pagination bounds shared across list endpoints. A hard upper bound keeps a
# single response (and the upstream Telegram request) bounded.
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


@router.get(
    "",
    summary="List the account's chats and dialogs",
    description=(
        "Lists the authenticated account's dialogs as normalized chat objects "
        "with stable ids and sanitized titles. Paginated via `limit`/`offset`; "
        "the `meta` object carries `has_more`. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[list[ChatSummary]],
)
async def list_chats(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum chats to return.",
    ),
    offset: int = Query(
        default=0, ge=0, description="Number of chats to skip."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    chats, has_more = await manager.list_chats(
        account, limit=limit, offset=offset
    )
    return paginated(
        chats, limit=limit, offset=offset, has_more=has_more, account=account
    )


@router.get(
    "/{chat_ref}",
    summary="Get chat metadata",
    description=(
        "Resolves a `chat_ref` (numeric id, @username, t.me link, or phone) "
        "and returns the chat's normalized metadata with a stable id and "
        "sanitized title. A private peer is returned as a user object. "
        "Unknown references yield `telegram_entity_not_found`."
    ),
    response_model=SuccessEnvelope[ChatSummary],
)
async def get_chat(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    chat = await manager.get_chat(chat_ref, account)
    return success(chat, account=account)


@router.get(
    "/{chat_ref}/messages",
    summary="List recent messages in a chat",
    description=(
        "Lists a chat's most recent messages, newest first, with sanitized "
        "text and media metadata. Paginated via `limit`/`offset`; `offset` "
        "skips that many of the most recent messages. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[list[MessageSummary]],
)
async def list_messages(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum messages to return.",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Number of most-recent messages to skip.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    messages, has_more = await manager.list_messages(
        chat_ref, account, limit=limit, offset=offset
    )
    return paginated(
        messages,
        limit=limit,
        offset=offset,
        has_more=has_more,
        account=account,
    )


@router.get(
    "/{chat_ref}/messages/search",
    summary="Search messages in a chat",
    description=(
        "Searches a chat's messages for a text query, newest match first, "
        "with sanitized content. Paginated via `limit`/`offset`. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[list[MessageSummary]],
)
async def search_messages(
    chat_ref: str,
    q: str = Query(
        ...,
        min_length=1,
        description="Text to search for within the chat's messages.",
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum matches to return.",
    ),
    offset: int = Query(
        default=0, ge=0, description="Number of matches to skip."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    messages, has_more = await manager.search_messages(
        chat_ref, q, account, limit=limit, offset=offset
    )
    return paginated(
        messages,
        limit=limit,
        offset=offset,
        has_more=has_more,
        account=account,
    )


@router.get(
    "/{chat_ref}/messages/{message_id}",
    summary="Inspect a single message",
    description=(
        "Fetches one message by id from a chat, with sanitized text and "
        "media metadata. A missing or deleted message yields "
        "`telegram_entity_not_found`."
    ),
    response_model=SuccessEnvelope[MessageSummary],
)
async def get_message(
    chat_ref: str,
    message_id: int,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    message = await manager.get_message(chat_ref, message_id, account)
    return success(message, account=account)


@router.get(
    "/{chat_ref}/messages/{message_id}/context",
    summary="Get messages around a target message",
    description=(
        "Returns a target message together with the messages immediately "
        "before and after it, oldest first, so an agent can read a "
        "conversation slice. `radius` controls how many messages are "
        "returned on each side."
    ),
    response_model=SuccessEnvelope[dict],
)
async def get_message_context(
    chat_ref: str,
    message_id: int,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    radius: int = Query(
        default=5,
        ge=1,
        le=50,
        description="Messages to return on each side of the target.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    context = await manager.get_message_context(
        chat_ref, message_id, account, radius=radius
    )
    return success(
        context,
        account=account,
        meta={"radius": radius, "count": len(context["messages"])},
    )


@router.get(
    "/{chat_ref}/messages/{message_id}/link",
    summary="Get a shareable link to a message",
    description=(
        "Returns a t.me link to a message when the chat has a public "
        "username. A private chat has no public link, so `link` is null "
        "while the resolved chat id and message id are still returned."
    ),
    response_model=SuccessEnvelope[MessageLink],
)
async def get_message_link(
    chat_ref: str,
    message_id: int,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    link = await manager.message_link(chat_ref, message_id, account)
    return success(link, account=account)


@router.post(
    "/{chat_ref}/read",
    summary="Mark a chat's messages as read",
    description=(
        "Marks a chat's messages as read up to `max_id`, or all messages "
        "when `max_id` is omitted. This only updates the account's own "
        "unread marker; it does not modify message content or membership."
    ),
    response_model=SuccessEnvelope[ReadReceipt],
)
async def mark_chat_read(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    max_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Mark read up to this message id; omit to mark the whole chat."
        ),
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    receipt = await manager.mark_read(chat_ref, account, max_id=max_id)
    return success(receipt, account=account)


@users_router.get(
    "/{user_ref}/common-chats",
    summary="List chats in common with a user",
    description=(
        "Resolves a `user_ref` and lists the chats the account has in common "
        "with that user, as normalized chat objects with stable ids. "
        "Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[list[ChatSummary]],
)
async def list_common_chats(
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum common chats to return.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    chats = await manager.common_chats(user_ref, account, limit=limit)
    return success(chats, account=account, meta={"count": len(chats)})
