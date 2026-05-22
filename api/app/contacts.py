"""Contacts and direct-chat endpoints for the Telegram Client API.

This module exposes the ``Contacts`` surface defined in ``docs/api-spec.md``:

- ``GET /contacts`` — list the account's contacts.
- ``GET /contacts/search`` — search known contacts/users.
- ``POST /contacts`` — add a contact.
- ``DELETE /contacts/{user_ref}`` — delete a contact.
- ``POST /contacts/{user_ref}/block`` — block a user.
- ``POST /contacts/{user_ref}/unblock`` — unblock a user.
- ``GET /contacts/{user_ref}/chat`` — direct-chat metadata for a user.
- ``GET /contacts/recent-interactions`` — recent direct-contact interactions.

The add/delete/block/unblock endpoints perform externally visible Telegram
actions; their responses name the action and return the resolved, stable user
id so a CLI/skill can run a human confirmation flow.

Every handler delegates Telegram connectivity, entity resolution, and
serialization to :class:`~app.telegram.TelegramClientManager`, supplied through
the ``get_manager`` dependency so tests can override it with a mocked manager.
Entity-reference parsing/resolution, the ``user_to_dict`` serializer, and text
sanitization are reused from :mod:`app.normalize` via the manager; this module
re-implements none of it. Responses use the shared success/pagination
envelopes; failures raise :class:`~app.errors.ApiError` and are rendered as the
error envelope by the handlers registered in :mod:`app.main`.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query

from app.accounts import get_manager
from app.models import (
    AddContactRequest,
    ContactMutation,
    DirectChat,
    SuccessEnvelope,
    UserSummary,
    paginated,
    success,
)
from app.telegram import DEFAULT_ACCOUNT, TelegramClientManager

router = APIRouter(prefix="/contacts", tags=["contacts"])

# Pagination bounds shared across the list endpoints. A hard upper bound keeps
# a single response (and the upstream Telegram request) bounded.
_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


@router.get(
    "",
    summary="List the account's contacts",
    description=(
        "Lists the authenticated account's saved contacts as normalized user "
        "objects with stable ids and sanitized identity text. Paginated via "
        "`limit`/`offset`; the `meta` object carries `has_more`. The phone "
        "number is never included. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[list[UserSummary]],
)
async def list_contacts(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum contacts to return.",
    ),
    offset: int = Query(
        default=0, ge=0, description="Number of contacts to skip."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    contacts, has_more = await manager.list_contacts(
        account, limit=limit, offset=offset
    )
    return paginated(
        contacts, limit=limit, offset=offset, has_more=has_more, account=account
    )


@router.get(
    "/search",
    summary="Search known contacts and users",
    description=(
        "Searches the users the account already knows — saved contacts and "
        "prior correspondents — for a text query and returns the matching "
        "users as normalized objects with stable ids. `limit` bounds the "
        "result set. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[list[UserSummary]],
)
async def search_contacts(
    q: str = Query(
        ...,
        min_length=1,
        description="Text to search for among known contacts/users.",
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
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    matches = await manager.search_contacts(q, account, limit=limit)
    return success(matches, account=account, meta={"count": len(matches)})


@router.get(
    "/recent-interactions",
    summary="List recent direct-contact interactions",
    description=(
        "Lists the account's most recent one-to-one direct chats, newest "
        "first, as normalized user objects. Group, supergroup, and channel "
        "dialogs are excluded so the result is direct-contact conversations "
        "only. `limit` bounds the result set. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[list[UserSummary]],
)
async def recent_interactions(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    limit: int = Query(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum recent interactions to return.",
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    interactions = await manager.recent_interactions(account, limit=limit)
    return success(
        interactions, account=account, meta={"count": len(interactions)}
    )


@router.post(
    "",
    summary="Add a contact",
    description=(
        "Adds a user to the account's contacts, storing them under the "
        "supplied first/last name. This is an externally visible action: the "
        "response names the action and returns the resolved stable user id so "
        "a CLI/skill can confirm it with the user. The names are sanitized "
        "before being sent. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[ContactMutation],
    status_code=201,
)
async def add_contact(
    body: AddContactRequest = Body(
        ..., description="The user reference and the name to store them under."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.add_contact(
        body.user_ref,
        body.first_name,
        account,
        last_name=body.last_name,
    )
    return success(result, account=account)


@router.delete(
    "/{user_ref}",
    summary="Delete a contact",
    description=(
        "Removes a user from the account's contacts. This only deletes the "
        "contact entry — it does not block the user or delete any "
        "conversation. This is an externally visible action: the response "
        "names the action and returns the resolved stable user id so a "
        "CLI/skill can confirm it. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[ContactMutation],
)
async def delete_contact(
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.delete_contact(user_ref, account)
    return success(result, account=account)


@router.post(
    "/{user_ref}/block",
    summary="Block a user",
    description=(
        "Blocks a user so they can no longer contact the account. This is an "
        "externally visible action: the response names the action and returns "
        "the resolved stable user id so a CLI/skill can confirm it. Requires "
        "an authenticated session."
    ),
    response_model=SuccessEnvelope[ContactMutation],
)
async def block_user(
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_block(user_ref, True, account)
    return success(result, account=account)


@router.post(
    "/{user_ref}/unblock",
    summary="Unblock a user",
    description=(
        "Unblocks a previously blocked user. This is an externally visible "
        "action: the response names the action and returns the resolved "
        "stable user id so a CLI/skill can confirm it. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[ContactMutation],
)
async def unblock_user(
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_block(user_ref, False, account)
    return success(result, account=account)


@router.get(
    "/{user_ref}/chat",
    summary="Get direct-chat metadata for a user",
    description=(
        "Resolves a `user_ref` and returns metadata for the one-to-one direct "
        "chat with that user: the resolved stable user id, the normalized "
        "user peer, and whether the user is a saved contact. A reference that "
        "resolves to a group or channel yields `telegram_entity_not_found`. "
        "Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[DirectChat],
)
async def get_direct_chat(
    user_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    chat = await manager.direct_chat(user_ref, account)
    return success(chat, account=account)
