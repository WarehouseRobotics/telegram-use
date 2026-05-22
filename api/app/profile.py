"""Profile, folders, and drafts endpoints for the Telegram Client API.

This module exposes the ``Profile, Folders, and Drafts`` surface defined in
``docs/api-spec.md`` across three routers:

- ``GET /me`` — the authenticated account's own profile.
- ``PATCH /me`` — update the own profile (name and/or bio).
- ``PUT /me/username`` — set or clear the account's public username.
- ``GET /me/privacy`` — read the account's global privacy settings.
- ``PUT /me/photo`` — set the account's profile photo from a local file.
- ``DELETE /me/photo`` — delete the account's current profile photo.
- ``GET /folders`` — list the account's Telegram dialog folders.
- ``POST /folders`` — create a folder.
- ``PATCH /folders/{folder_id}`` — update a folder.
- ``POST /folders/reorder`` — reorder the folders.
- ``DELETE /folders/{folder_id}`` — delete a folder.
- ``GET /drafts`` — list the account's saved message drafts.
- ``PUT /chats/{chat_ref}/draft`` — save a draft in a chat.
- ``DELETE /chats/{chat_ref}/draft`` — clear a chat's draft.

The profile-update, photo, folder-mutation, and draft-mutation endpoints
perform write operations that modify the real account: their responses name
the action precisely so a CLI/skill can run a human confirmation flow.

Every handler delegates Telegram connectivity, entity resolution,
raw-request construction, and serialization to
:class:`~app.telegram.TelegramClientManager`, supplied through the
``get_manager`` dependency so tests can override it with a mocked manager.
Entity-reference parsing/resolution, the serializers, and text sanitization
are reused from :mod:`app.normalize` via the manager; this module
re-implements none of it. Responses use the shared success/pagination
envelopes; failures raise :class:`~app.errors.ApiError` and are rendered as
the error envelope by the handlers registered in :mod:`app.main`.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Path, Query

from app.accounts import get_manager
from app.models import (
    AccountProfile,
    CreateFolderRequest,
    Draft,
    DraftChange,
    Folder,
    FolderChange,
    PrivacySettings,
    ProfileUpdate,
    ReorderFoldersRequest,
    SaveDraftRequest,
    SetProfilePhotoRequest,
    SetUsernameRequest,
    SuccessEnvelope,
    UpdateFolderRequest,
    UpdateProfileRequest,
    success,
)
from app.telegram import DEFAULT_ACCOUNT, TelegramClientManager

# Three routers share this module: the account profile surface (``/me``),
# the dialog-folder surface (``/folders``, plus the ``/drafts`` listing),
# and the per-chat draft surface (``/chats/{chat_ref}/draft``). They are
# registered separately in :mod:`app.main` but live together because they
# form one cohesive slice.
profile_router = APIRouter(tags=["profile"])
folders_router = APIRouter(tags=["folders"])
drafts_router = APIRouter(prefix="/chats", tags=["drafts"])


# --- profile ---------------------------------------------------------------


@profile_router.get(
    "/me",
    summary="Get the authenticated account's own profile",
    description=(
        "Returns the signed-in account's own profile: id, username, display "
        "name, and bio, with user-controlled text sanitized. The phone number "
        "is never included. Fails with `telegram_auth_required` when the "
        "session is not authenticated. This is the profile surface; for the "
        "leaner account-lifecycle view of the signed-in user, use "
        "`GET /accounts/{account}/me` instead."
    ),
    response_model=SuccessEnvelope[AccountProfile],
)
async def get_me(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    profile = await manager.get_profile(account)
    return success(profile, account=account)


@profile_router.patch(
    "/me",
    summary="Update the account's own profile",
    description=(
        "Updates the authenticated account's first name, last name, and/or "
        "bio. Only the fields present in the body are changed. This is a write "
        "operation that modifies the real account: the response names the "
        "action and returns the profile after the change so a CLI/skill can "
        "confirm it. The supplied text is sanitized before being sent. "
        "Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[ProfileUpdate],
)
async def update_me(
    body: UpdateProfileRequest = Body(
        ..., description="The profile fields to change."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.update_profile(
        account,
        first_name=body.first_name,
        last_name=body.last_name,
        bio=body.bio,
    )
    return success(result, account=account)


@profile_router.put(
    "/me/username",
    summary="Set or clear the account's public username",
    description=(
        "Sets the authenticated account's public username, or clears it when "
        "an empty string is supplied. This is a write operation that modifies "
        "the real account: the response names the action and returns the "
        "profile after the change so a CLI/skill can confirm it. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[ProfileUpdate],
)
async def set_username(
    body: SetUsernameRequest = Body(
        ..., description="The new username, or an empty string to clear it."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_username(body.username, account)
    return success(result, account=account)


@profile_router.get(
    "/me/privacy",
    summary="Read the account's global privacy settings",
    description=(
        "Returns the authenticated account's global privacy settings — the "
        "account-wide privacy flags — as a safe, secret-free summary. A "
        "read-only helper useful to agents before they act. Requires an "
        "authenticated session."
    ),
    response_model=SuccessEnvelope[PrivacySettings],
)
async def get_privacy(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    settings = await manager.get_privacy(account)
    return success(settings, account=account)


@profile_router.put(
    "/me/photo",
    summary="Set the account's profile photo",
    description=(
        "Sets the authenticated account's profile photo from a local image "
        "file. The path is resolved inside the API data directory; absolute "
        "paths outside it and parent-directory traversal are rejected. This "
        "is a write operation that modifies the real account: the response "
        "names the action and returns the profile after the change. Requires "
        "an authenticated session."
    ),
    response_model=SuccessEnvelope[ProfileUpdate],
)
async def set_profile_photo(
    body: SetProfilePhotoRequest = Body(
        ..., description="The local image file path to set as the photo."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.set_profile_photo(body.path, account)
    return success(result, account=account)


@profile_router.delete(
    "/me/photo",
    summary="Delete the account's current profile photo",
    description=(
        "Deletes the authenticated account's current profile photo. When the "
        "account has no profile photo the call is a no-op reported with "
        "`deleted: false`. This is a write operation that modifies the real "
        "account: the response names the action. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[ProfileUpdate],
)
async def delete_profile_photo(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.delete_profile_photo(account)
    return success(result, account=account)


# --- folders ---------------------------------------------------------------


@folders_router.get(
    "/folders",
    summary="List the account's Telegram dialog folders",
    description=(
        "Lists the authenticated account's dialog folders (Telegram 'dialog "
        "filters') as normalized objects with stable ids and sanitized "
        "titles. The implicit 'All chats' folder is included with id 0 and "
        "`is_default` true. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[list[Folder]],
)
async def list_folders(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    folders = await manager.list_folders(account)
    return success(folders, account=account, meta={"count": len(folders)})


@folders_router.post(
    "/folders",
    summary="Create a Telegram dialog folder",
    description=(
        "Creates a new dialog folder with the given title and optional "
        "inclusion/exclusion sets and structural flags. This is a write "
        "operation that modifies the real account: the response names the "
        "action and returns the new folder's metadata. The title is "
        "sanitized before being sent. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[FolderChange],
    status_code=201,
)
async def create_folder(
    body: CreateFolderRequest = Body(
        ..., description="The folder title, membership, and flags."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.create_folder(
        body.title,
        account,
        include=body.include,
        exclude=body.exclude,
        flags={
            "contacts": body.contacts,
            "non_contacts": body.non_contacts,
            "groups": body.groups,
            "broadcasts": body.broadcasts,
            "bots": body.bots,
            "exclude_muted": body.exclude_muted,
            "exclude_read": body.exclude_read,
            "exclude_archived": body.exclude_archived,
        },
    )
    return success(result, account=account)


@folders_router.post(
    "/folders/reorder",
    summary="Reorder the account's Telegram dialog folders",
    description=(
        "Reorders the account's dialog folders to the supplied list of folder "
        "ids. Every id must name an existing folder; an unknown id yields "
        "`telegram_entity_not_found`. This is a write operation that modifies "
        "the real account: the response names the action and returns the "
        "order now in effect. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[FolderChange],
)
async def reorder_folders(
    body: ReorderFoldersRequest = Body(
        ..., description="The folder ids in their new display order."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.reorder_folders(body.order, account)
    return success(result, account=account)


@folders_router.patch(
    "/folders/{folder_id}",
    summary="Update a Telegram dialog folder",
    description=(
        "Updates an existing dialog folder's title and/or membership. Only "
        "the fields present in the body are changed. An unknown folder id "
        "yields `telegram_entity_not_found`; the default 'All chats' folder "
        "cannot be edited. This is a write operation that modifies the real "
        "account: the response names the action. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[FolderChange],
)
async def update_folder(
    folder_id: int = Path(..., description="Stable id of the folder to update."),
    body: UpdateFolderRequest = Body(
        ..., description="The folder fields to change."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.update_folder(
        folder_id,
        account,
        title=body.title,
        include=body.include,
        exclude=body.exclude,
    )
    return success(result, account=account)


@folders_router.delete(
    "/folders/{folder_id}",
    summary="Delete a Telegram dialog folder",
    description=(
        "Deletes a dialog folder. An unknown folder id yields "
        "`telegram_entity_not_found`; the default 'All chats' folder cannot "
        "be deleted. This is a write operation that modifies the real "
        "account: the response names the action. Requires an authenticated "
        "session."
    ),
    response_model=SuccessEnvelope[FolderChange],
)
async def delete_folder(
    folder_id: int = Path(..., description="Stable id of the folder to delete."),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.delete_folder(folder_id, account)
    return success(result, account=account)


# --- drafts ----------------------------------------------------------------


@folders_router.get(
    "/drafts",
    summary="List the account's saved message drafts",
    description=(
        "Lists the authenticated account's saved message drafts as normalized "
        "objects, each carrying the chat id and the sanitized draft body. "
        "Empty drafts are omitted. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[list[Draft]],
)
async def list_drafts(
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    drafts = await manager.list_drafts(account)
    return success(drafts, account=account, meta={"count": len(drafts)})


@drafts_router.put(
    "/{chat_ref}/draft",
    summary="Save a message draft in a chat",
    description=(
        "Saves a message draft in a chat, replacing any existing draft. The "
        "draft body is sanitized before being sent. This is a write operation "
        "that modifies the real account: the response names the action and "
        "returns the saved draft. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[DraftChange],
)
async def save_draft(
    chat_ref: str,
    body: SaveDraftRequest = Body(
        ..., description="The draft body and optional reply target."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.save_draft(
        chat_ref, body.text, account, reply_to=body.reply_to
    )
    return success(result, account=account)


@drafts_router.delete(
    "/{chat_ref}/draft",
    summary="Clear a chat's message draft",
    description=(
        "Clears any saved message draft in a chat. This is a write operation "
        "that modifies the real account: the response names the action. "
        "Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[DraftChange],
)
async def clear_draft(
    chat_ref: str,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.clear_draft(chat_ref, account)
    return success(result, account=account)
