"""Telethon client lifecycle management for the Telegram Client API.

This module owns Telegram connectivity. It exposes :class:`TelegramClientManager`,
a reusable, per-account manager that:

- Builds a Telethon client lazily, from a ``StringSession`` when
  ``TELEGRAM_SESSION`` is set, or from a file-backed session under
  ``DATA_DIR/<TELEGRAM_SESSION_NAME>`` otherwise.
- Connects on demand, reconnects, disconnects, and reports authentication
  state separately from process health.
- Maps Telethon and transport exceptions onto the stable, secret-free
  :class:`~app.errors.ApiError` contract.

v1 ships a single ``default`` account, but every public method is keyed by an
account label so multi-account support can be added without breaking callers.

Safety contract: this module never returns, logs, or embeds the API hash, the
session string, an authorization code, a password, or a phone number in any
error message, log line, or response payload. The Telethon client object is
constructed lazily and the session credentials are only ever passed straight
into Telethon.

Normalization, entity resolution, and sanitization helpers live in the shared
:mod:`app.normalize` module so every later API slice reuses one implementation.
``_safe_telegram_error``, ``sanitize_text``, and ``me_to_safe_dict`` are
re-exported here as thin aliases for backward compatibility with existing
imports.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from typing import Awaitable, Callable, Protocol

from app.config import Settings, settings as default_settings
from app.errors import (
    ApiError,
    ErrorCode,
    config_invalid_error,
    credentials_missing_error,
)
from app.normalize import (
    EntityRefKind,
    chat_to_dict,
    confine_to_data_dir,
    draft_to_dict,
    file_error,
    folder_title_text,
    folder_to_dict,
    guess_mime_type,
    invite_link_to_dict,
    looks_like_user,
    media_to_dict,
    message_to_dict,
    parse_entity_ref,
    participant_to_dict,
    resolve_entity,
    sanitize_filename,
    topic_to_dict,
    user_to_dict,
)
from app.normalize import _TME_HOST_RE, _safe_int
from app.normalize import map_telegram_error as _safe_telegram_error
from app.normalize import me_to_safe_dict, sanitize_text

# Re-exported so existing call sites and tests can keep importing these names
# from ``app.telegram``; the implementations now live in ``app.normalize``.
__all__ = [
    "DEFAULT_ACCOUNT",
    "TelegramClient",
    "TelegramClientManager",
    "ClientFactory",
    "CommonChatsRequestFactory",
    "ReactionRequestFactory",
    "ContactRequestFactory",
    "BlockRequestFactory",
    "AdminRequestFactory",
    "ProfileRequestFactory",
    "manager",
    "sanitize_text",
    "me_to_safe_dict",
]

logger = logging.getLogger("telegram_client_api.telegram")

# v1 single-account label. Kept as a constant so callers and tests share one
# source of truth and multi-account routing can key off it later.
DEFAULT_ACCOUNT = "default"

# Hard ceiling on how many dialogs ``recent_interactions`` will scan through
# ``iter_dialogs`` while looking for direct (user-peer) chats. The scan also
# stops early once ``limit`` direct chats are found and uses a per-request
# ceiling of ``limit * 10``; this constant caps that even for a large
# ``limit`` so an account with thousands of group dialogs cannot make the
# scan effectively unbounded.
_RECENT_DIALOG_SCAN_CAP = 1000


class TelegramClient(Protocol):
    """Minimal structural interface the manager needs from a Telethon client.

    Declaring this as a ``Protocol`` keeps the manager decoupled from the real
    ``telethon.TelegramClient`` so the offline test suite can inject a mock
    that satisfies the same surface without importing Telethon internals.
    """

    async def connect(self) -> None: ...

    async def disconnect(self) -> None | Awaitable[None]: ...

    def is_connected(self) -> bool: ...

    async def is_user_authorized(self) -> bool: ...

    async def get_me(self) -> object: ...

    async def get_entity(self, ref: object) -> object: ...

    async def get_input_entity(self, ref: object) -> object: ...

    async def get_profile_photos(self, entity: object) -> object: ...

    async def send_file(self, entity: object, file: object) -> object: ...

    async def download_media(self, message: object, file: object) -> object: ...

    async def __call__(self, request: object) -> object: ...


# A factory builds a fresh client for an account from validated settings. The
# real factory imports Telethon lazily; tests pass a stub factory instead.
ClientFactory = Callable[[Settings], TelegramClient]

# A factory builds the Telethon ``messages.GetCommonChats`` request for a
# resolved user entity. The real factory imports Telethon lazily; the offline
# test suite injects a sentinel so it never needs Telethon's request classes.
CommonChatsRequestFactory = Callable[[object, int], object]

# A factory builds the Telethon ``contacts.GetContacts`` request used to fetch
# the saved-contact list. Telethon's high-level client has no ``get_contacts``
# helper, so contacts are fetched through this raw request. The real factory
# imports Telethon lazily; the offline test suite injects a sentinel.
GetContactsRequestFactory = Callable[[], object]

# A factory builds the Telethon ``contacts.Search`` people-search request for a
# query and an upstream ``limit``. The real factory imports Telethon lazily; the
# offline test suite injects a sentinel.
SearchContactsRequestFactory = Callable[[str, int], object]

# A factory builds the Telethon ``messages.SendReaction`` request for a
# resolved chat entity, message id, and optional emoji (``None`` clears the
# reaction). The real factory imports Telethon lazily; the offline test suite
# injects a sentinel so reaction tests never need Telethon's request classes.
ReactionRequestFactory = Callable[[object, int, str | None, bool], object]

# A factory builds either the Telethon ``contacts.AddContact`` or
# ``contacts.DeleteContacts`` request. ``action`` is ``"add"`` or ``"delete"``;
# for ``"add"`` the first/last name kwargs are honored, for ``"delete"`` they
# are ignored. The real factory imports Telethon lazily; the offline test suite
# injects a sentinel so contact-mutation tests never need Telethon's request
# classes.
ContactRequestFactory = Callable[..., object]

# A factory builds the Telethon ``contacts.Block`` / ``contacts.Unblock``
# request for a resolved user entity. ``block`` selects which one. The real
# factory imports Telethon lazily; the offline test suite injects a sentinel.
BlockRequestFactory = Callable[[object, bool], object]

# A factory builds one of the raw Telethon ``functions.channels.*`` /
# ``functions.messages.*`` requests the group/channel administration surface
# needs (create chat, join, leave, list members, invite, edit admin,
# ban/restrict, default permissions, slow mode, forum topics, invite links).
# Telethon's high-level client covers only a few of these (``get_participants``
# is used directly), so the rest go through this single dispatch-by-``op``
# factory. The real factory imports Telethon lazily; the offline test suite
# injects a sentinel so every admin write stays fully offline-testable. The
# first argument is the operation name; the remaining keyword arguments carry
# the already-resolved entities and validated parameters for that operation.
AdminRequestFactory = Callable[..., object]

# A factory builds one of the raw Telethon ``functions.account.*`` /
# ``functions.photos.*`` / ``functions.messages.*`` requests the
# profile/folders/drafts surface needs (update profile/username, upload/delete
# profile photo, read global privacy, list/create/update/reorder/delete dialog
# folders, list/save/clear drafts). Telethon's high-level client has no
# convenience method for these, so each goes through this single
# dispatch-by-``op`` factory. The real factory imports Telethon lazily; the
# offline test suite injects a sentinel so every profile/folder/draft write
# stays fully offline-testable. The first argument is the operation name; the
# remaining keyword arguments carry the already-resolved entities and validated
# parameters for that operation.
ProfileRequestFactory = Callable[..., object]


def _build_common_chats_request(user: object, limit: int) -> object:
    """Construct a real Telethon ``GetCommonChatsRequest``.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``max_id=0`` requests the first page of common chats.
    """
    from telethon.tl.functions.messages import GetCommonChatsRequest

    return GetCommonChatsRequest(user_id=user, max_id=0, limit=limit)


def _build_get_contacts_request() -> object:
    """Construct a real Telethon ``contacts.GetContacts`` request.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    Telethon's high-level ``TelegramClient`` has no ``get_contacts`` helper, so
    the saved-contact list is fetched through this raw request. ``hash=0``
    requests the full, uncached list; the response is a ``contacts.Contacts``
    carrying ``.users``.
    """
    from telethon.tl.functions.contacts import GetContactsRequest

    return GetContactsRequest(hash=0)


def _build_search_contacts_request(query: str, limit: int) -> object:
    """Construct a real Telethon ``contacts.Search`` request.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``limit`` is passed upstream so Telegram returns a bounded result set
    rather than the manager over-fetching and slicing client-side. The
    response is a ``contacts.Found`` carrying ``.users``.
    """
    from telethon.tl.functions.contacts import SearchRequest

    return SearchRequest(q=query, limit=limit)


def _build_reaction_request(
    peer: object, message_id: int, emoji: str | None, big: bool
) -> object:
    """Construct a real Telethon ``SendReactionRequest``.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    A non-empty ``emoji`` sets a single standard-emoji reaction; ``emoji`` of
    ``None`` sends an empty reaction list, which clears any existing reaction.
    """
    from telethon.tl.functions.messages import SendReactionRequest
    from telethon.tl.types import ReactionEmoji

    reaction = [ReactionEmoji(emoticon=emoji)] if emoji is not None else []
    return SendReactionRequest(
        peer=peer, msg_id=message_id, reaction=reaction, big=big
    )


def _build_contact_request(
    action: str,
    user: object,
    *,
    first_name: str = "",
    last_name: str = "",
) -> object:
    """Construct a real Telethon contact add/delete request.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``action`` of ``"add"`` builds an ``AddContactRequest`` (storing the
    contact under the supplied name); ``"delete"`` builds a
    ``DeleteContactsRequest`` for the single resolved user.
    """
    from telethon.tl.functions.contacts import (
        AddContactRequest,
        DeleteContactsRequest,
    )

    if action == "add":
        # ``phone`` is intentionally empty: the target is already a resolved
        # ``InputUser`` (the caller resolves ``user_ref`` via ``resolve_entity``
        # before building this request), so Telegram identifies the contact
        # from ``id`` and does not need a phone number. ``AddContact`` accepts
        # an empty phone in that case.
        return AddContactRequest(
            id=user,
            first_name=first_name,
            last_name=last_name,
            phone="",
        )
    return DeleteContactsRequest(id=[user])


def _build_block_request(user: object, block: bool) -> object:
    """Construct a real Telethon ``contacts.Block`` / ``Unblock`` request.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``block`` selects blocking; otherwise the user is unblocked.
    """
    from telethon.tl.functions.contacts import BlockRequest, UnblockRequest

    if block:
        return BlockRequest(id=user)
    return UnblockRequest(id=user)


def _build_admin_request(op: str, **kwargs: object) -> object:
    """Construct a real raw Telethon request for a group/channel admin op.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``op`` selects the request; the keyword arguments carry the already-resolved
    entities and validated parameters. Every request class and field name used
    below was verified against the installed Telethon (``telethon>=1.36``); the
    raw requests are necessary because Telethon's high-level client exposes no
    convenience method for these operations.

    Supported ``op`` values and the Telethon request each builds:

    * ``create_channel`` — ``channels.CreateChannelRequest`` (supergroup or
      broadcast channel).
    * ``create_chat`` — ``messages.CreateChatRequest`` (basic group).
    * ``join`` — ``channels.JoinChannelRequest``.
    * ``import_invite`` — ``messages.ImportChatInviteRequest`` (join by hash).
    * ``leave`` — ``channels.LeaveChannelRequest``.
    * ``delete_chat_user`` — ``messages.DeleteChatUserRequest`` (leave a basic
      group).
    * ``invite`` — ``channels.InviteToChannelRequest``.
    * ``add_chat_user`` — ``messages.AddChatUserRequest`` (basic group invite).
    * ``edit_admin`` — ``channels.EditAdminRequest``.
    * ``edit_chat_admin`` — ``messages.EditChatAdminRequest`` (basic group).
    * ``edit_banned`` — ``channels.EditBannedRequest``.
    * ``default_permissions`` — ``messages.EditChatDefaultBannedRightsRequest``.
    * ``slow_mode`` — ``channels.ToggleSlowModeRequest``.
    * ``get_topics`` — ``messages.GetForumTopicsRequest``.
    * ``create_topic`` — ``messages.CreateForumTopicRequest``.
    * ``export_invite`` — ``messages.ExportChatInviteRequest``.
    * ``get_invites`` — ``messages.GetExportedChatInvitesRequest``.
    """
    from telethon.tl.functions.channels import (
        CreateChannelRequest,
        EditAdminRequest,
        EditBannedRequest,
        InviteToChannelRequest,
        JoinChannelRequest,
        LeaveChannelRequest,
        ToggleSlowModeRequest,
    )
    from telethon.tl.functions.messages import (
        AddChatUserRequest,
        CreateChatRequest,
        CreateForumTopicRequest,
        DeleteChatUserRequest,
        EditChatAdminRequest,
        EditChatDefaultBannedRightsRequest,
        ExportChatInviteRequest,
        GetExportedChatInvitesRequest,
        GetForumTopicsRequest,
        ImportChatInviteRequest,
    )

    if op == "create_channel":
        return CreateChannelRequest(
            title=kwargs["title"],
            about=kwargs.get("about") or "",
            broadcast=bool(kwargs.get("broadcast", False)),
            megagroup=bool(kwargs.get("megagroup", False)),
        )
    if op == "create_chat":
        return CreateChatRequest(
            users=list(kwargs["users"]),  # type: ignore[arg-type]
            title=kwargs["title"],
        )
    if op == "join":
        return JoinChannelRequest(channel=kwargs["channel"])
    if op == "import_invite":
        return ImportChatInviteRequest(hash=kwargs["hash"])
    if op == "leave":
        return LeaveChannelRequest(channel=kwargs["channel"])
    if op == "delete_chat_user":
        return DeleteChatUserRequest(
            chat_id=kwargs["chat_id"], user_id=kwargs["user_id"]
        )
    if op == "invite":
        return InviteToChannelRequest(
            channel=kwargs["channel"],
            users=list(kwargs["users"]),  # type: ignore[arg-type]
        )
    if op == "add_chat_user":
        return AddChatUserRequest(
            chat_id=kwargs["chat_id"],
            user_id=kwargs["user_id"],
            fwd_limit=0,
        )
    if op == "edit_admin":
        # ``admin_rights`` arrives as a plain flag dict; the Telethon
        # ``ChatAdminRights`` is constructed here so the manager never builds a
        # Telethon type directly and the offline test sentinel can capture the
        # flags as-is.
        return EditAdminRequest(
            channel=kwargs["channel"],
            user_id=kwargs["user_id"],
            admin_rights=_build_admin_rights(
                dict(kwargs["admin_rights"])  # type: ignore[arg-type]
            ),
            rank=str(kwargs.get("rank") or ""),
        )
    if op == "edit_chat_admin":
        return EditChatAdminRequest(
            chat_id=kwargs["chat_id"],
            user_id=kwargs["user_id"],
            is_admin=bool(kwargs["is_admin"]),
        )
    if op == "edit_banned":
        # ``banned_rights`` arrives as a plain restriction-flag dict; the
        # Telethon ``ChatBannedRights`` is constructed here for the same reason.
        return EditBannedRequest(
            channel=kwargs["channel"],
            participant=kwargs["participant"],
            banned_rights=_build_banned_rights(
                dict(kwargs["banned_rights"]),  # type: ignore[arg-type]
                kwargs.get("until_date"),  # type: ignore[arg-type]
            ),
        )
    if op == "default_permissions":
        return EditChatDefaultBannedRightsRequest(
            peer=kwargs["peer"],
            banned_rights=_build_banned_rights(
                dict(kwargs["banned_rights"]),  # type: ignore[arg-type]
                None,
            ),
        )
    if op == "slow_mode":
        return ToggleSlowModeRequest(
            channel=kwargs["channel"],
            seconds=int(kwargs["seconds"]),  # type: ignore[call-overload]
        )
    if op == "get_topics":
        return GetForumTopicsRequest(
            peer=kwargs["peer"],
            offset_date=None,
            offset_id=0,
            offset_topic=0,
            limit=int(kwargs["limit"]),  # type: ignore[call-overload]
        )
    if op == "create_topic":
        topic_kwargs: dict[str, object] = {
            "peer": kwargs["peer"],
            "title": kwargs["title"],
            "random_id": kwargs["random_id"],
        }
        if kwargs.get("icon_color") is not None:
            topic_kwargs["icon_color"] = kwargs["icon_color"]
        return CreateForumTopicRequest(**topic_kwargs)  # type: ignore[arg-type]
    if op == "export_invite":
        invite_kwargs: dict[str, object] = {"peer": kwargs["peer"]}
        if kwargs.get("expire_date") is not None:
            invite_kwargs["expire_date"] = kwargs["expire_date"]
        if kwargs.get("usage_limit") is not None:
            invite_kwargs["usage_limit"] = kwargs["usage_limit"]
        if kwargs.get("title"):
            invite_kwargs["title"] = kwargs["title"]
        return ExportChatInviteRequest(**invite_kwargs)  # type: ignore[arg-type]
    if op == "get_invites":
        return GetExportedChatInvitesRequest(
            peer=kwargs["peer"],
            admin_id=kwargs["admin_id"],
            limit=int(kwargs["limit"]),  # type: ignore[call-overload]
            revoked=bool(kwargs.get("revoked", False)),
        )
    raise ValueError(f"Unknown admin request op: {op}")


def _build_admin_rights(flags: dict[str, bool]) -> object:
    """Construct a real Telethon ``ChatAdminRights`` from a flag mapping.

    Telethon is imported lazily here. Every key in ``flags`` is a verified
    ``ChatAdminRights`` field name; unspecified fields default to ``False``.
    """
    from telethon.tl.types import ChatAdminRights

    return ChatAdminRights(
        change_info=flags.get("change_info", False),
        post_messages=flags.get("post_messages", False),
        edit_messages=flags.get("edit_messages", False),
        delete_messages=flags.get("delete_messages", False),
        ban_users=flags.get("ban_users", False),
        invite_users=flags.get("invite_users", False),
        pin_messages=flags.get("pin_messages", False),
        add_admins=flags.get("add_admins", False),
        manage_call=flags.get("manage_call", False),
        anonymous=flags.get("anonymous", False),
    )


def _build_banned_rights(
    flags: dict[str, bool], until_date: int | None
) -> object:
    """Construct a real Telethon ``ChatBannedRights`` from a flag mapping.

    Telethon is imported lazily here. ``flags`` expresses *restrictions*: a
    ``True`` value means the action is barred. ``until_date`` is a Unix
    timestamp after which the restriction lifts (``0`` / ``None`` = forever).
    Every key is a verified ``ChatBannedRights`` field name.
    """
    from telethon.tl.types import ChatBannedRights

    return ChatBannedRights(
        until_date=until_date or 0,
        view_messages=flags.get("view_messages", False),
        send_messages=flags.get("send_messages", False),
        send_media=flags.get("send_media", False),
        send_stickers=flags.get("send_stickers", False),
        send_gifs=flags.get("send_gifs", False),
        send_games=flags.get("send_games", False),
        send_inline=flags.get("send_inline", False),
        embed_links=flags.get("embed_links", False),
        send_polls=flags.get("send_polls", False),
        change_info=flags.get("change_info", False),
        invite_users=flags.get("invite_users", False),
        pin_messages=flags.get("pin_messages", False),
    )


def _build_profile_request(op: str, **kwargs: object) -> object:
    """Construct a real raw Telethon request for a profile/folder/draft op.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``op`` selects the request; the keyword arguments carry the already-
    resolved entities and validated parameters. Every request class and field
    name used below was verified against the installed Telethon: Telethon's
    high-level client has no convenience method for these operations, so each
    goes through a raw ``functions.account.*`` / ``functions.photos.*`` /
    ``functions.messages.*`` request.

    Supported ``op`` values and the Telethon request each builds:

    * ``update_profile`` — ``account.UpdateProfileRequest`` (name and bio).
    * ``get_full_user`` — ``users.GetFullUserRequest``. Fetches the full user
      record; only the full record carries the ``about``/bio text, which a
      plain ``get_me`` ``User`` never has.
    * ``update_username`` — ``account.UpdateUsernameRequest``.
    * ``upload_profile_photo`` — ``photos.UploadProfilePhotoRequest``.
    * ``delete_photos`` — ``photos.DeletePhotosRequest``.
    * ``get_global_privacy`` — ``account.GetGlobalPrivacySettingsRequest``.
    * ``get_dialog_filters`` — ``messages.GetDialogFiltersRequest``.
    * ``update_dialog_filter`` — ``messages.UpdateDialogFilterRequest``. When
      ``delete`` is true the request carries no ``filter`` (Telegram deletes
      the folder); otherwise a real ``DialogFilter`` is built here from the
      supplied title, resolved include/exclude peers, and flag mapping so the
      manager never constructs a Telethon type directly.
    * ``reorder_dialog_filters`` — ``messages.UpdateDialogFiltersOrderRequest``.
    * ``get_all_drafts`` — ``messages.GetAllDraftsRequest``.
    * ``save_draft`` — ``messages.SaveDraftRequest``.
    """
    from telethon.tl.functions.account import (
        GetGlobalPrivacySettingsRequest,
        UpdateProfileRequest,
        UpdateUsernameRequest,
    )
    from telethon.tl.functions.messages import (
        GetAllDraftsRequest,
        GetDialogFiltersRequest,
        SaveDraftRequest,
        UpdateDialogFilterRequest,
        UpdateDialogFiltersOrderRequest,
    )
    from telethon.tl.functions.photos import (
        DeletePhotosRequest,
        UploadProfilePhotoRequest,
    )
    from telethon.tl.functions.users import GetFullUserRequest

    if op == "update_profile":
        # Only the fields explicitly supplied are forwarded; an omitted field
        # stays ``None`` so Telegram leaves the current value untouched.
        profile_kwargs: dict[str, object] = {}
        for key in ("first_name", "last_name", "about"):
            if kwargs.get(key) is not None:
                profile_kwargs[key] = kwargs[key]
        return UpdateProfileRequest(**profile_kwargs)  # type: ignore[arg-type]
    if op == "get_full_user":
        # The full-user record is the only place the account's ``about``/bio
        # text lives; a plain ``get_me`` ``User`` never carries it. ``id`` is
        # the resolved ``InputUser`` for the account (``"me"`` resolves to the
        # account's own input self).
        return GetFullUserRequest(id=kwargs["id"])
    if op == "update_username":
        return UpdateUsernameRequest(username=str(kwargs["username"]))
    if op == "upload_profile_photo":
        return UploadProfilePhotoRequest(file=kwargs["file"])
    if op == "delete_photos":
        return DeletePhotosRequest(id=list(kwargs["photos"]))  # type: ignore[arg-type]
    if op == "get_global_privacy":
        return GetGlobalPrivacySettingsRequest()
    if op == "get_dialog_filters":
        return GetDialogFiltersRequest()
    if op == "update_dialog_filter":
        folder_id = int(kwargs["id"])  # type: ignore[call-overload]
        if kwargs.get("delete"):
            # No ``filter`` deletes the folder; the id alone identifies it.
            return UpdateDialogFilterRequest(id=folder_id, filter=None)
        dialog_filter = _build_dialog_filter(
            folder_id=folder_id,
            title=str(kwargs.get("title") or ""),
            include_peers=list(kwargs.get("include_peers") or []),  # type: ignore[arg-type]
            exclude_peers=list(kwargs.get("exclude_peers") or []),  # type: ignore[arg-type]
            flags=dict(kwargs.get("flags") or {}),  # type: ignore[arg-type]
        )
        return UpdateDialogFilterRequest(id=folder_id, filter=dialog_filter)
    if op == "reorder_dialog_filters":
        return UpdateDialogFiltersOrderRequest(
            order=list(kwargs["order"])  # type: ignore[arg-type]
        )
    if op == "get_all_drafts":
        return GetAllDraftsRequest()
    if op == "save_draft":
        draft_kwargs: dict[str, object] = {
            "peer": kwargs["peer"],
            "message": str(kwargs["message"]),
        }
        if kwargs.get("reply_to") is not None:
            draft_kwargs["reply_to"] = kwargs["reply_to"]
        return SaveDraftRequest(**draft_kwargs)  # type: ignore[arg-type]
    raise ValueError(f"Unknown profile request op: {op}")


def _build_dialog_filter(
    *,
    folder_id: int,
    title: str,
    include_peers: list[object],
    exclude_peers: list[object],
    flags: dict[str, bool],
) -> object:
    """Construct a real Telethon ``DialogFilter`` for a folder create/edit.

    Telethon is imported lazily here. The folder ``title`` is wrapped in a
    ``TextWithEntities`` because newer Telethon versions model
    ``DialogFilter.title`` as a styled-text object rather than a bare string.
    ``pinned_peers`` is always empty for an API-created folder; the inclusion
    and exclusion peer lists carry the already-resolved ``InputPeer`` objects.
    Every flag key is a verified ``DialogFilter`` field name.
    """
    from telethon.tl.types import DialogFilter, TextWithEntities

    return DialogFilter(
        id=folder_id,
        title=TextWithEntities(text=title, entities=[]),
        pinned_peers=[],
        include_peers=list(include_peers),
        exclude_peers=list(exclude_peers),
        contacts=flags.get("contacts", False),
        non_contacts=flags.get("non_contacts", False),
        groups=flags.get("groups", False),
        broadcasts=flags.get("broadcasts", False),
        bots=flags.get("bots", False),
        exclude_muted=flags.get("exclude_muted", False),
        exclude_read=flags.get("exclude_read", False),
        exclude_archived=flags.get("exclude_archived", False),
    )


def _build_telethon_client(cfg: Settings) -> TelegramClient:
    """Construct a real Telethon client from validated settings.

    Telethon is imported here (not at module import time) so that the module —
    and therefore the rest of the app — stays importable in environments where
    only the lifecycle logic is exercised. ``app_id``/``api_hash`` are
    guaranteed non-null by the caller, which checks configuration first.
    """
    from telethon import TelegramClient as _RealTelegramClient
    from telethon.sessions import StringSession

    assert cfg.app_id is not None and cfg.api_hash is not None  # checked upstream

    if cfg.session_string:
        session: object = StringSession(cfg.session_string)
    else:
        # File-backed session under the data directory. Telethon appends the
        # ``.session`` suffix itself; ``session_path`` is the bare base path.
        session = cfg.session_path

    return _RealTelegramClient(session, cfg.app_id, cfg.api_hash)


def _is_missing_message(message: object) -> bool:
    """Return whether a fetched-by-id message represents a missing message.

    Telethon's ``get_messages(ids=...)`` returns ``None`` for a message id that
    never existed, but a ``MessageEmpty`` object for a message that was deleted.
    Both mean "no message to show". ``MessageEmpty`` is matched structurally by
    class name so this module need not import Telethon's type just to check it.
    """
    return message is None or type(message).__name__ == "MessageEmpty"


class _AccountClient:
    """Lazily-created Telethon client plus a lock guarding its lifecycle.

    One instance per configured account. The lock serializes connect/
    disconnect so concurrent requests cannot race the underlying client.
    """

    def __init__(self, account: str) -> None:
        self.account = account
        self.client: TelegramClient | None = None
        self.lock = asyncio.Lock()


class TelegramClientManager:
    """Reusable, per-account Telethon client lifecycle manager.

    The manager is created once at application startup and shared across
    requests. It does not connect eagerly: clients are built and connected on
    demand, reused across requests, and disconnected on application shutdown.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client_factory: ClientFactory = _build_telethon_client,
        common_chats_request: CommonChatsRequestFactory = (
            _build_common_chats_request
        ),
        reaction_request: ReactionRequestFactory = _build_reaction_request,
        get_contacts_request: GetContactsRequestFactory = (
            _build_get_contacts_request
        ),
        search_contacts_request: SearchContactsRequestFactory = (
            _build_search_contacts_request
        ),
        contact_request: ContactRequestFactory = _build_contact_request,
        block_request: BlockRequestFactory = _build_block_request,
        admin_request: AdminRequestFactory = _build_admin_request,
        profile_request: ProfileRequestFactory = _build_profile_request,
    ) -> None:
        # ``client_factory`` is injectable so the offline test suite can
        # substitute a mock without importing or contacting Telethon.
        # ``common_chats_request``, ``reaction_request``,
        # ``get_contacts_request``, ``search_contacts_request``,
        # ``contact_request``, and ``block_request`` are likewise injectable so
        # common-chats, reaction, contacts-listing/search, and contact-mutation
        # tests need not construct real Telethon request objects.
        self._settings = settings if settings is not None else default_settings
        self._client_factory = client_factory
        self._common_chats_request = common_chats_request
        self._reaction_request = reaction_request
        self._get_contacts_request = get_contacts_request
        self._search_contacts_request = search_contacts_request
        self._contact_request = contact_request
        self._block_request = block_request
        # ``admin_request`` builds the raw ``functions.channels.*`` /
        # ``functions.messages.*`` requests the group/channel administration
        # surface needs; it is injectable so every admin write stays offline-
        # testable without constructing real Telethon request objects.
        self._admin_request = admin_request
        # ``profile_request`` builds the raw ``functions.account.*`` /
        # ``functions.photos.*`` / ``functions.messages.*`` requests the
        # profile/folders/drafts surface needs; it is injectable so every
        # profile/folder/draft write stays offline-testable without
        # constructing real Telethon request objects.
        self._profile_request = profile_request
        self._accounts: dict[str, _AccountClient] = {}

    # --- account routing ---------------------------------------------------

    def known_accounts(self) -> list[str]:
        """Return the labels of every configured account.

        v1 always reports exactly the single ``default`` account.
        """
        return [DEFAULT_ACCOUNT]

    def _require_known_account(self, account: str) -> str:
        """Validate an account label, raising a safe 404 when unknown."""
        if account not in self.known_accounts():
            raise ApiError(
                ErrorCode.not_found,
                f"Unknown account label '{account}'.",
                status_code=404,
                details={"known_accounts": self.known_accounts()},
            )
        return account

    def session_mode(self, account: str = DEFAULT_ACCOUNT) -> str:
        """Return the session backend ('file' or 'string') for an account.

        A pure configuration property: validates the account label but opens
        no connection. Lets handlers read ``session_mode`` without the
        round-trips of ``account_summary``.
        """
        account = self._require_known_account(account)
        return self._settings.session_mode

    def _slot(self, account: str) -> _AccountClient:
        """Return (creating if needed) the per-account client slot."""
        slot = self._accounts.get(account)
        if slot is None:
            slot = _AccountClient(account)
            self._accounts[account] = slot
        return slot

    # --- configuration guards ---------------------------------------------

    def _require_usable_config(self) -> None:
        """Refuse to run when configuration is invalid or incomplete.

        Endpoints that need Telegram must call this first. The errors are the
        same secret-free ones surfaced by ``/health``.
        """
        cfg = self._settings
        if not cfg.is_valid:
            raise config_invalid_error(list(cfg.errors))
        if not cfg.credentials_configured:
            raise credentials_missing_error()

    # --- lifecycle ---------------------------------------------------------

    async def connect(self, account: str = DEFAULT_ACCOUNT) -> TelegramClient:
        """Connect (or reuse an existing connection for) an account's client.

        Builds the client on first use, then connects it. Safe to call when
        already connected: it becomes a no-op and returns the live client.
        Raises a safe :class:`ApiError` on configuration or transport faults.
        """
        account = self._require_known_account(account)
        self._require_usable_config()
        slot = self._slot(account)

        async with slot.lock:
            if slot.client is None:
                try:
                    slot.client = self._client_factory(self._settings)
                except ApiError:
                    raise
                except Exception as exc:  # noqa: BLE001 - mapped to safe error
                    logger.exception(
                        "Failed to build Telethon client for account %s",
                        account,
                    )
                    raise _safe_telegram_error(exc) from None

            if not slot.client.is_connected():
                try:
                    await slot.client.connect()
                except ApiError:
                    raise
                except Exception as exc:  # noqa: BLE001 - mapped to safe error
                    logger.exception(
                        "Failed to connect Telethon client for account %s",
                        account,
                    )
                    raise _safe_telegram_error(exc) from None

            return slot.client

    async def disconnect(self, account: str = DEFAULT_ACCOUNT) -> None:
        """Disconnect an account's client if one exists.

        Idempotent: disconnecting an account with no client, or an already
        disconnected client, is a successful no-op.
        """
        account = self._require_known_account(account)
        slot = self._accounts.get(account)
        if slot is None or slot.client is None:
            return

        async with slot.lock:
            client = slot.client
            if client is None or not client.is_connected():
                return
            try:
                result = client.disconnect()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 - shutdown must not raise
                # A failed disconnect must never propagate; the client is
                # being torn down regardless.
                logger.exception(
                    "Error while disconnecting account %s", account
                )

    async def reconnect(self, account: str = DEFAULT_ACCOUNT) -> TelegramClient:
        """Disconnect then connect an account's client.

        Used to recover a stale session or transport. Returns the freshly
        connected client.
        """
        await self.disconnect(account)
        return await self.connect(account)

    async def shutdown(self) -> None:
        """Disconnect every client. Called from the application lifespan."""
        for account in list(self._accounts):
            await self.disconnect(account)

    # --- status ------------------------------------------------------------

    def is_connected(self, account: str = DEFAULT_ACCOUNT) -> bool:
        """Return whether an account's client currently holds a connection."""
        slot = self._accounts.get(account)
        if slot is None or slot.client is None:
            return False
        return slot.client.is_connected()

    async def is_authorized(self, account: str = DEFAULT_ACCOUNT) -> bool:
        """Return whether an account's session is authenticated.

        Connects on demand so the answer is accurate even before the first
        explicit connect call. Returns ``False`` (never raises) when the
        configuration is unusable, so status endpoints stay informative.
        """
        try:
            client = await self.connect(account)
        except ApiError:
            # Unusable config / unreachable Telegram: not authorized, but the
            # caller decides whether that is an error for its endpoint.
            return False
        try:
            return bool(await client.is_user_authorized())
        except Exception as exc:  # noqa: BLE001 - mapped to safe error
            logger.exception(
                "Failed to read authorization for account %s", account
            )
            raise _safe_telegram_error(exc) from None

    async def require_authorized(
        self, account: str = DEFAULT_ACCOUNT
    ) -> TelegramClient:
        """Return a connected, authenticated client or raise a safe error.

        This is the gate every Telegram-touching endpoint should use. When the
        session exists but is not logged in, it raises ``telegram_auth_required``
        with a message safe to surface to an agent — no codes, no phone data.
        """
        account = self._require_known_account(account)
        client = await self.connect(account)
        try:
            authorized = bool(await client.is_user_authorized())
        except Exception as exc:  # noqa: BLE001 - mapped to safe error
            logger.exception(
                "Failed to check authorization for account %s", account
            )
            raise _safe_telegram_error(exc) from None

        if not authorized:
            raise ApiError(
                ErrorCode.telegram_auth_required,
                "Telegram account is not authenticated. Authenticate the "
                "session before using account-scoped endpoints.",
                status_code=401,
                details={"account": account},
            )
        return client

    async def account_summary(
        self, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Build a secret-free status summary for one account.

        Used by ``GET /accounts``. This is strictly side-effect-free: it never
        builds or connects a client, so listing accounts cannot silently open
        a socket. ``connected`` reflects the live client only if one already
        exists; ``authorized`` is reported only when the client is already
        connected — otherwise it is ``False`` because the answer is not yet
        knowable without connecting. Never raises for the not-authenticated or
        not-configured states: it reports them as flags so the listing stays
        useful before login.
        """
        account = self._require_known_account(account)
        cfg = self._settings
        connected = self.is_connected(account)
        authorized = False
        if connected:
            # A client is already connected; reading authorization adds no
            # socket. Map any transient Telegram fault to not-authorized so the
            # listing as a whole still succeeds.
            slot = self._accounts.get(account)
            client = slot.client if slot is not None else None
            if client is not None:
                try:
                    authorized = bool(await client.is_user_authorized())
                except Exception:  # noqa: BLE001 - listing must not fail
                    logger.exception(
                        "Failed to read authorization for account %s", account
                    )
                    authorized = False
        return {
            "account": account,
            "session_mode": cfg.session_mode,
            "credentials_configured": cfg.credentials_configured,
            "connected": connected,
            "authorized": authorized,
        }

    async def get_me(self, account: str = DEFAULT_ACCOUNT) -> dict[str, object]:
        """Return the authenticated account's own user as a safe dict.

        Requires an authenticated session; raises ``telegram_auth_required``
        otherwise.
        """
        client = await self.require_authorized(account)
        try:
            me = await client.get_me()
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to safe error
            logger.exception("Failed to fetch own user for account %s", account)
            raise _safe_telegram_error(exc) from None
        if me is None:
            raise ApiError(
                ErrorCode.telegram_auth_required,
                "Telegram account is not authenticated.",
                status_code=401,
                details={"account": account},
            )
        return me_to_safe_dict(me)

    # --- chat discovery and message reads ----------------------------------
    #
    # Every method below requires an authenticated session (the `require_
    # authorized` gate) and maps any Telethon/transport fault to a safe
    # `ApiError` via `_run_telegram`. They never echo a raw exception, a phone
    # number, or session data. Pagination is page-based: callers pass `limit`
    # and `offset` and the manager fetches one extra item to compute
    # `has_more` without a second round-trip.

    @staticmethod
    async def _run_telegram(account: str, what: str, coro: Awaitable[object]):
        """Await a Telethon coroutine, mapping any failure to a safe error.

        ``ApiError`` raised inside (for example by ``resolve_entity``) passes
        through unchanged; every other exception is logged server-side and
        re-raised as a secret-free :class:`ApiError`.
        """
        try:
            return await coro
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - mapped to a safe error
            logger.exception("Telegram %s failed for account %s", what, account)
            raise _safe_telegram_error(exc) from None

    async def list_chats(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, object]], bool]:
        """List the account's dialogs as normalized chat dicts.

        Returns the page of chats plus a ``has_more`` flag. One extra dialog
        beyond ``limit`` is fetched to determine ``has_more`` without a second
        request; the extra item is dropped before returning.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            # Fetch offset + limit + 1 so we can both skip the offset and know
            # whether a further page exists. ``iter_dialogs`` is an async
            # generator on the real client.
            #
            # Known v1 limitation: this re-fetches the offset prefix on every
            # request (O(offset) work per page). Acceptable at v1 dialog
            # counts; a cursor-based scheme would remove the re-fetch later.
            want = offset + limit + 1
            dialogs: list[object] = []
            async for dialog in client.iter_dialogs(limit=want):
                dialogs.append(dialog)
            return dialogs

        dialogs = await self._run_telegram(account, "list chats", _fetch())
        window = dialogs[offset : offset + limit + 1]
        has_more = len(window) > limit
        page = window[:limit]
        chats: list[dict[str, object]] = []
        for dialog in page:
            # A ``Dialog`` carries the peer on ``.entity``; tolerate a bare
            # entity too so the offline doubles can stay minimal.
            entity = getattr(dialog, "entity", dialog)
            serialized = chat_to_dict(entity)
            if serialized is not None:
                chats.append(serialized)
        return chats, has_more

    async def get_chat(
        self, chat_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Resolve a ``chat_ref`` and return its normalized metadata."""
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        chat = chat_to_dict(entity)
        if chat is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram entity could not be found.",
                status_code=404,
            )
        return chat

    async def list_messages(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, object]], bool]:
        """List recent messages in a chat, newest first.

        ``offset`` skips that many of the most recent messages
        (``add_offset`` in Telethon terms). One extra message is fetched to
        compute ``has_more``.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> list[object]:
            return list(
                await client.get_messages(
                    entity, limit=limit + 1, add_offset=offset
                )
            )

        messages = await self._run_telegram(account, "list messages", _fetch())
        has_more = len(messages) > limit
        page = messages[:limit]
        return [m for m in (message_to_dict(x) for x in page) if m], has_more

    async def search_messages(
        self,
        chat_ref: str,
        query: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, object]], bool]:
        """Search a chat's messages for ``query``, newest match first."""
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> list[object]:
            return list(
                await client.get_messages(
                    entity,
                    limit=limit + 1,
                    add_offset=offset,
                    search=query,
                )
            )

        messages = await self._run_telegram(
            account, "search messages", _fetch()
        )
        has_more = len(messages) > limit
        page = messages[:limit]
        return [m for m in (message_to_dict(x) for x in page) if m], has_more

    async def get_message(
        self, chat_ref: str, message_id: int, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Fetch a single message by id from a chat."""
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> object:
            return await client.get_messages(entity, ids=message_id)

        message = await self._run_telegram(account, "get message", _fetch())
        # ``get_messages(ids=...)`` returns ``None`` (or a list with ``None``)
        # for a missing message, and a ``MessageEmpty`` object for a deleted
        # one. ``_is_missing_message`` collapses both to the not-found case so a
        # deleted message never serializes into a bogus "success" payload.
        if isinstance(message, list):
            message = message[0] if message else None
        if _is_missing_message(message):
            message = None
        result = message_to_dict(message)
        if result is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        return result

    async def get_message_context(
        self,
        chat_ref: str,
        message_id: int,
        account: str = DEFAULT_ACCOUNT,
        *,
        radius: int = 5,
    ) -> dict[str, object]:
        """Fetch a target message and the messages immediately around it.

        Returns a dict with ``target`` and a ``messages`` list (oldest first):
        a best-effort window of up to ``radius`` messages on each side of the
        target. Near the start or end of a chat the window is asymmetric
        (fewer messages on the side closer to the boundary) but never wider
        than requested.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> list[object]:
            # Center the window on the target id. ``offset_id`` is exclusive,
            # so request from ``message_id + radius + 1`` with a window wide
            # enough to include the target and ``radius`` on each side.
            return list(
                await client.get_messages(
                    entity,
                    limit=2 * radius + 1,
                    offset_id=message_id + radius + 1,
                )
            )

        messages = await self._run_telegram(
            account, "get message context", _fetch()
        )
        # Drop any deleted/empty messages (``MessageEmpty``) the window may
        # surface before serializing, so the slice never carries bogus entries.
        messages = [m for m in messages if not _is_missing_message(m)]
        serialized = [m for m in (message_to_dict(x) for x in messages) if m]
        # Telethon returns newest-first; present context oldest-first so it
        # reads naturally as a conversation slice.
        serialized.sort(key=lambda m: m.get("id") or 0)
        target = next(
            (m for m in serialized if m.get("id") == message_id), None
        )
        if target is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        return {"target": target, "messages": serialized}

    async def message_link(
        self, chat_ref: str, message_id: int, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return a shareable t.me link to a message when one is available.

        A public-username chat yields ``t.me/<username>/<id>``. A private chat
        has no stable public link, so ``link`` is ``null`` while the resolved
        ``chat_id`` and ``message_id`` are still returned.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        chat = chat_to_dict(entity)
        chat_id = chat.get("id") if chat is not None else None
        username = chat.get("username") if chat is not None else None
        link: str | None = None
        if isinstance(username, str) and username:
            link = f"https://t.me/{username}/{message_id}"
        return {
            "chat_id": chat_id,
            "message_id": message_id,
            "link": link,
        }

    async def mark_read(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        max_id: int | None = None,
    ) -> dict[str, object]:
        """Mark a chat's messages as read up to ``max_id`` (or all when None).

        This is a read-receipt operation: it does not modify message content
        or membership, only the account's own unread marker.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _ack() -> object:
            if max_id is not None:
                return await client.send_read_acknowledge(
                    entity, max_id=max_id
                )
            return await client.send_read_acknowledge(entity)

        result = await self._run_telegram(account, "mark read", _ack())
        chat = chat_to_dict(entity)
        return {
            "chat_id": chat.get("id") if chat is not None else None,
            "marked_read": bool(result),
            "max_id": max_id,
        }

    # --- message writes and reactions --------------------------------------
    #
    # Every method below performs an externally visible Telegram action. They
    # all require an authenticated session, resolve the target through the
    # shared `resolve_entity` helper, sanitize any agent-supplied text before
    # it crosses the trust boundary, and map every Telethon/transport fault to
    # a safe `ApiError`. The returned dict always names the action it
    # performed so the CLI/skill confirmation flow can present it clearly.

    async def send_message(
        self,
        chat_ref: str,
        text: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        parse_mode: str | None = None,
        silent: bool = False,
        reply_to: int | None = None,
    ) -> dict[str, object]:
        """Send a message to a chat, optionally as a reply.

        ``text`` is the agent-supplied body; it is sanitized as multi-line free
        text before being handed to Telethon so a hostile payload cannot
        smuggle control characters into the outgoing message. ``parse_mode``
        selects optional formatting; ``silent`` suppresses the recipient's
        notification; ``reply_to`` threads the message under an existing one.

        Returns a normalized result naming the action, the resolved chat id,
        the new message id, and a serialized copy of the created message so the
        caller can confirm the externally visible effect.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        # Sanitize the outgoing body: this is the one place agent-supplied text
        # crosses into a real Telegram action, so it gets the same treatment as
        # inbound user content. An empty result after cleaning is rejected so a
        # control-character-only payload cannot send a blank message.
        clean = sanitize_text(text, multiline=True)
        if not clean:
            raise ApiError(
                ErrorCode.validation_error,
                "Message text is empty after sanitization.",
                status_code=400,
            )

        async def _send() -> object:
            return await client.send_message(
                entity,
                clean,
                parse_mode=parse_mode,
                silent=silent,
                reply_to=reply_to,
            )

        what = "reply to message" if reply_to is not None else "send message"
        sent = await self._run_telegram(account, what, _send())
        message = message_to_dict(sent)
        return {
            "action": "message_sent",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message.get("id") if message is not None else None,
            "reply_to_message_id": reply_to,
            "message": message,
        }

    async def delete_message(
        self,
        chat_ref: str,
        message_id: int,
        account: str = DEFAULT_ACCOUNT,
        *,
        revoke: bool = True,
    ) -> dict[str, object]:
        """Delete a message from a chat.

        ``revoke`` deletes the message for everyone (the default); when false
        only the account's own copy is removed. Returns a normalized result
        naming the action so the CLI/skill can confirm the destructive effect.

        Note on ``deleted``: Telegram's delete API does not error on an unknown
        message id — it returns a truthy ``AffectedMessages`` regardless. So
        ``deleted`` reports that Telegram *accepted* the delete request, not
        that a message was definitely removed; deleting a non-existent id still
        yields ``deleted: true``.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _delete() -> object:
            return await client.delete_messages(
                entity, [message_id], revoke=revoke
            )

        result = await self._run_telegram(
            account, "delete message", _delete()
        )
        return {
            "action": "message_deleted",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "deleted": bool(result),
            "revoke": revoke,
        }

    async def set_reaction(
        self,
        chat_ref: str,
        message_id: int,
        emoji: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        big: bool = False,
    ) -> dict[str, object]:
        """Set a single emoji reaction on a message.

        ``emoji`` is the agent-supplied reaction; it is sanitized as a short
        identity field before being sent. The Telethon request is built by the
        injectable :func:`_build_reaction_request` factory so reaction tests
        stay fully offline. Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        clean = sanitize_text(emoji)
        if not clean:
            raise ApiError(
                ErrorCode.validation_error,
                "Reaction emoji is empty after sanitization.",
                status_code=400,
            )

        async def _react() -> object:
            request = self._reaction_request(entity, message_id, clean, big)
            return await client(request)

        await self._run_telegram(account, "set reaction", _react())
        return {
            "action": "reaction_set",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "emoji": clean,
        }

    async def clear_reaction(
        self,
        chat_ref: str,
        message_id: int,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Clear any reaction the account placed on a message.

        Issues an empty-reaction request (``emoji=None``) through the
        injectable reaction-request factory. Returns a normalized result
        naming the action; ``emoji`` is ``null`` because nothing remains set.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _clear() -> object:
            request = self._reaction_request(entity, message_id, None, False)
            return await client(request)

        await self._run_telegram(account, "clear reaction", _clear())
        return {
            "action": "reaction_cleared",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "emoji": None,
        }

    async def common_chats(
        self,
        user_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List chats the account has in common with another user.

        Resolves ``user_ref`` to a user entity, then issues Telethon's
        ``messages.GetCommonChats`` request through the callable client. The
        request object is built by the injectable
        :func:`_common_chats_request` factory so the offline test suite can
        substitute a sentinel without importing Telethon. A resolution or
        permission fault maps to a safe error.

        v1 scope: the underlying request uses ``max_id=0``, so only the first
        page of common chats (up to ``limit``) is returned and there is no
        ``has_more`` cursor. Sufficient for typical contact overlap.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)

        async def _fetch() -> list[object]:
            request = self._common_chats_request(entity, limit)
            result = await client(request)
            # The real response is a ``messages.Chats`` carrying ``.chats``;
            # tolerate a bare list so the test double can stay minimal.
            chats = getattr(result, "chats", result)
            return list(chats or [])

        chats = await self._run_telegram(account, "common chats", _fetch())
        return [c for c in (chat_to_dict(x) for x in chats) if c]

    # --- contacts and direct chats -----------------------------------------
    #
    # The contacts surface lists/searches the account's contacts, adds and
    # deletes a contact, blocks/unblocks a user, inspects the direct chat with
    # a contact, and lists recent direct-contact interactions. Every method
    # requires an authenticated session and maps Telethon/transport faults to
    # safe `ApiError`s. The mutations resolve their target through the shared
    # `resolve_entity` helper, sanitize any agent-supplied name before it
    # crosses into the action, and return a dict that names the action and
    # carries the stable user id so a CLI/skill confirmation flow can use it.

    @staticmethod
    def _user_dict_or_404(entity: object) -> dict[str, object]:
        """Serialize an entity as a user, raising a safe 404 when it is not one.

        Contacts endpoints operate on user peers only. A reference that
        resolves to a chat or channel — anything :func:`looks_like_user`
        rejects — is surfaced as ``telegram_entity_not_found`` rather than a
        confusing partial payload, since there is no contact relationship,
        block state, or direct chat for a non-user peer.
        """
        user = user_to_dict(entity) if looks_like_user(entity) else None
        if user is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram user could not be found.",
                status_code=404,
            )
        return user

    async def list_contacts(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, object]], bool]:
        """List the account's contacts as normalized user dicts.

        Telethon's high-level ``TelegramClient`` has no ``get_contacts``
        helper, so the saved-contact list is fetched through the raw
        ``contacts.GetContacts`` request, built by the injectable
        :func:`_get_contacts_request` factory so the offline test suite can
        substitute a sentinel without importing Telethon. That request returns
        the full contact list in one call (Telegram has no server-side contact
        pagination), so pagination is applied client-side here: the page is
        sliced from the full list and ``has_more`` reflects whether more
        contacts exist beyond it.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            request = self._get_contacts_request()
            result = await client(request)
            # The real response is a ``contacts.Contacts`` carrying ``.users``;
            # tolerate a bare list so the test double can stay minimal.
            users = getattr(result, "users", result)
            return list(users or [])

        contacts = await self._run_telegram(
            account, "list contacts", _fetch()
        )
        window = contacts[offset : offset + limit + 1]
        has_more = len(window) > limit
        page = window[:limit]
        return [u for u in (user_to_dict(c) for c in page) if u], has_more

    async def search_contacts(
        self,
        query: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """Search known contacts and users for ``query``.

        Issues Telethon's raw ``contacts.Search`` people-search request,
        which returns users the account already knows (contacts and prior
        correspondents) that match the query. The request object is built by
        the injectable :func:`_search_contacts_request` factory so the offline
        test suite can substitute a sentinel without importing Telethon.
        ``limit`` is passed upstream so Telegram returns a bounded result set
        rather than over-fetching and slicing client-side. Only user peers are
        kept; chats/channels surfaced by the search are dropped so the
        contacts surface stays user-only.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            request = self._search_contacts_request(query, limit)
            result = await client(request)
            # The real ``contacts.Search`` response is a ``contacts.Found``
            # carrying ``.users``; tolerate a bare list so the offline double
            # can stay minimal.
            users = getattr(result, "users", result)
            return list(users or [])

        found = await self._run_telegram(
            account, "search contacts", _fetch()
        )
        # Telegram already bounds the result by ``limit``; the trailing slice
        # is a defensive cap in case the upstream returns extras.
        serialized = [u for u in (user_to_dict(x) for x in found) if u]
        return serialized[:limit]

    async def add_contact(
        self,
        user_ref: str,
        first_name: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        last_name: str | None = None,
    ) -> dict[str, object]:
        """Add a user to the account's contacts.

        ``user_ref`` is resolved to a user entity; ``first_name`` /
        ``last_name`` are agent-supplied and sanitized as short identity
        fields before they cross into the Telegram action. A non-user
        reference is rejected as ``telegram_entity_not_found``. Returns a
        normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)
        clean_first = sanitize_text(first_name) or ""
        if not clean_first:
            raise ApiError(
                ErrorCode.validation_error,
                "Contact first name is empty after sanitization.",
                status_code=400,
            )
        clean_last = sanitize_text(last_name) or "" if last_name else ""

        async def _add() -> object:
            request = self._contact_request(
                "add",
                entity,
                first_name=clean_first,
                last_name=clean_last,
            )
            return await client(request)

        await self._run_telegram(account, "add contact", _add())
        return {
            "action": "contact_added",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def delete_contact(
        self, user_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Remove a user from the account's contacts.

        ``user_ref`` is resolved to a user entity; a non-user reference is
        rejected as ``telegram_entity_not_found``. This does not block the
        user or delete any conversation — it only removes the contact entry.
        Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)

        async def _delete() -> object:
            request = self._contact_request("delete", entity)
            return await client(request)

        await self._run_telegram(account, "delete contact", _delete())
        return {
            "action": "contact_deleted",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def set_block(
        self,
        user_ref: str,
        block: bool,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Block or unblock a user.

        ``user_ref`` is resolved to a user entity; a non-user reference is
        rejected as ``telegram_entity_not_found``. ``block`` selects the
        direction. Returns a normalized result naming the action
        (``user_blocked`` / ``user_unblocked``).
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)

        async def _set() -> object:
            request = self._block_request(entity, block)
            return await client(request)

        what = "block user" if block else "unblock user"
        await self._run_telegram(account, what, _set())
        return {
            "action": "user_blocked" if block else "user_unblocked",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def direct_chat(
        self, user_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return metadata for the direct chat with a user.

        The one-to-one chat between the account and a user *is* that user
        peer, so this resolves ``user_ref`` to a user entity and returns its
        normalized form. A non-user reference is rejected as
        ``telegram_entity_not_found``. ``is_contact`` reflects whether
        Telethon marked the resolved user as a saved contact.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        user = self._user_dict_or_404(entity)
        return {
            "user_id": user.get("id"),
            "chat": user,
            "is_contact": bool(getattr(entity, "contact", False)),
        }

    async def recent_interactions(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List the account's most recent one-to-one direct-chat interactions.

        Walks the account's dialogs newest-first and keeps only the private
        (user-peer) ones, up to ``limit``. Group, supergroup, and channel
        dialogs are skipped so the result is the recent direct-contact
        conversations only. The async iteration stops as soon as ``limit``
        direct chats have been collected, so the whole dialog list is never
        drained — and ``iter_dialogs`` is also given a bounded ceiling
        (``_RECENT_DIALOG_SCAN_CAP``) so a chat list that is overwhelmingly
        non-private cannot make the scan unbounded either.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[dict[str, object]]:
            # Filter while iterating and stop early: do NOT collect every
            # dialog before filtering. The iter_dialogs ceiling is a generous
            # multiple of ``limit`` so a page can still be filled when many
            # dialogs are groups/channels, but caps a pathological scan.
            scan_cap = min(limit * 10, _RECENT_DIALOG_SCAN_CAP)
            interactions: list[dict[str, object]] = []
            async for dialog in client.iter_dialogs(limit=scan_cap):
                entity = getattr(dialog, "entity", dialog)
                # Keep only private (user-peer) dialogs; chats/channels skip.
                if not looks_like_user(entity):
                    continue
                user = user_to_dict(entity)
                if user is None:
                    continue
                interactions.append(user)
                if len(interactions) >= limit:
                    break
            return interactions

        return await self._run_telegram(
            account, "recent interactions", _fetch()
        )

    # --- media: upload, send, inspect, download ----------------------------
    #
    # The media methods deal with the host filesystem as well as Telegram.
    # Every caller-supplied path is resolved and confined inside the
    # configured data directory by `confine_to_data_dir` before any IO, so a
    # path cannot escape `/data` via an absolute prefix or `..` traversal.
    # Filenames are reduced to a path-free basename with `sanitize_filename`.
    # Filesystem faults raise a structured `file_error`; downloaded files are
    # never opened or executed.

    @property
    def _data_dir(self) -> str:
        """The data directory paths are confined to (``/data`` by default)."""
        return self._settings.data_dir

    def _resolve_upload_path(self, raw_path: object) -> str:
        """Resolve and validate a caller-supplied upload file path.

        The path is confined inside the data directory, then checked to exist
        and to be a regular, readable file. Each failure raises a distinct,
        secret-free :func:`file_error` so the CLI/agent can tell a missing
        file apart from an unreadable or non-regular one. The host path is
        never echoed in the error.
        """
        resolved = confine_to_data_dir(raw_path, self._data_dir)
        if not os.path.exists(resolved):
            raise file_error(
                "The requested file does not exist in the data directory.",
                status_code=404,
            )
        if not os.path.isfile(resolved):
            raise file_error(
                "The requested path is not a regular file."
            )
        if not os.access(resolved, os.R_OK):
            raise file_error(
                "The requested file is not readable by the API process."
            )
        return resolved

    def _file_metadata(self, resolved_path: str) -> dict[str, object]:
        """Return safe metadata for a confined, existing file path.

        ``size`` comes from ``os.stat``; ``filename`` is the path-free
        sanitized basename; ``mime_type`` is guessed from the extension only.
        """
        try:
            size: int | None = os.path.getsize(resolved_path)
        except OSError:
            size = None
        filename = sanitize_filename(os.path.basename(resolved_path))
        return {
            "filename": filename,
            "size": size,
            "mime_type": guess_mime_type(filename),
        }

    def register_upload(self, path: str) -> dict[str, object]:
        """Validate a local file and return a reusable upload reference.

        This performs no Telegram action: it only confines and validates the
        path inside the data directory and returns the file's metadata. The
        ``upload_ref`` is the data-directory-relative path, which a later
        :meth:`send_media` call re-validates before sending — so a stale or
        tampered reference cannot escape the data directory.

        ``upload_ref`` carries no integrity guarantee and is not a capability
        token: it is purely an ergonomic alias for ``path``. A caller could
        forge or alter it, but :meth:`send_media` re-confines it inside the
        data directory exactly like a raw ``path``, so forgery grants no extra
        reach.
        """
        self._require_usable_config()
        resolved = self._resolve_upload_path(path)
        meta = self._file_metadata(resolved)
        # The reference is the relative path inside the data dir; it is
        # re-confined on use, so it never grants access outside `/data`.
        rel = os.path.relpath(resolved, os.path.realpath(self._data_dir))
        return {
            "upload_ref": rel,
            "filename": meta["filename"],
            "size": meta["size"],
            "mime_type": meta["mime_type"],
        }

    async def send_media(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        upload_ref: str | None = None,
        path: str | None = None,
        caption: str | None = None,
        parse_mode: str | None = None,
        silent: bool = False,
    ) -> dict[str, object]:
        """Send a local file as media to a chat.

        Exactly one of ``upload_ref`` (from :meth:`register_upload`) or
        ``path`` identifies the file; both or neither raises a
        ``validation_error``. The chosen path is re-confined and re-validated
        inside the data directory before the send, so an upload reference
        cannot be replayed to read an arbitrary host file. The caption is
        sanitized as free text before it crosses into the outgoing action.
        Returns a normalized result naming the action.
        """
        if (upload_ref is None) == (path is None):
            raise ApiError(
                ErrorCode.validation_error,
                "Provide exactly one of 'upload_ref' or 'path'.",
                status_code=400,
            )
        # Re-validate the file regardless of which reference was supplied: an
        # upload_ref is just a relative path and is re-confined here too.
        resolved = self._resolve_upload_path(
            upload_ref if upload_ref is not None else path
        )
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        # Sanitize the agent-supplied caption as free text; an empty caption
        # (or one empty after cleaning) is sent as no caption at all.
        #
        # Deliberate divergence from ``send_message``: that method *rejects* a
        # body that is empty after sanitization, because a message with no body
        # is meaningless. A caption is optional metadata on a media message, so
        # an empty caption is valid — it is silently dropped to ``None`` rather
        # than raising. Do not "fix" this to match ``send_message``.
        clean_caption = (
            sanitize_text(caption, multiline=True) if caption else None
        )

        async def _send() -> object:
            return await client.send_file(
                entity,
                resolved,
                caption=clean_caption,
                parse_mode=parse_mode,
                silent=silent,
            )

        sent = await self._run_telegram(account, "send media", _send())
        message = message_to_dict(sent)
        return {
            "action": "media_sent",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message.get("id") if message is not None else None,
            "message": message,
        }

    async def inspect_media(
        self, chat_ref: str, message_id: int, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return the media metadata for a single message.

        Resolves the chat, fetches the message by id, and serializes its media
        through :func:`media_to_dict`. A missing or deleted message yields
        ``telegram_entity_not_found``; a message that exists but carries no
        media yields ``not_found`` so the caller can distinguish the two.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> object:
            return await client.get_messages(entity, ids=message_id)

        message = await self._run_telegram(
            account, "inspect media", _fetch()
        )
        if isinstance(message, list):
            message = message[0] if message else None
        if _is_missing_message(message):
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        media = media_to_dict(getattr(message, "media", None))
        if media is None:
            raise ApiError(
                ErrorCode.not_found,
                "The requested message has no attached media.",
                status_code=404,
            )
        return {
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "media": media,
        }

    async def download_media(
        self,
        chat_ref: str,
        message_id: int,
        account: str = DEFAULT_ACCOUNT,
        *,
        filename: str | None = None,
    ) -> dict[str, object]:
        """Download a message's media into the data directory's downloads folder.

        The file is written under ``<data_dir>/downloads``; the folder is
        created if missing. An optional ``filename`` overrides the destination
        name and is reduced to a path-free basename so it cannot redirect the
        write elsewhere. A message without media yields ``not_found``. The
        downloaded file is never opened or executed — only its path and
        metadata are returned.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> object:
            return await client.get_messages(entity, ids=message_id)

        message = await self._run_telegram(
            account, "download media (fetch)", _fetch()
        )
        if isinstance(message, list):
            message = message[0] if message else None
        if _is_missing_message(message):
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        if getattr(message, "media", None) is None:
            raise ApiError(
                ErrorCode.not_found,
                "The requested message has no attached media.",
                status_code=404,
            )

        # Resolve the downloads directory inside the data dir and create it.
        downloads_dir = confine_to_data_dir("", self._data_dir, subdir="downloads")
        try:
            os.makedirs(downloads_dir, exist_ok=True)
        except OSError:
            raise file_error(
                "The downloads directory could not be created.",
                status_code=500,
            ) from None
        if not os.access(downloads_dir, os.W_OK):
            raise file_error(
                "The downloads directory is not writable by the API process.",
                status_code=500,
            )

        # A caller-supplied filename is reduced to a safe basename and confined
        # to the downloads folder; otherwise Telethon picks the name itself.
        target: str = downloads_dir
        if filename is not None:
            safe_name = sanitize_filename(filename)
            if not safe_name:
                raise file_error(
                    "The requested download filename is not valid."
                )
            target = confine_to_data_dir(
                safe_name, self._data_dir, subdir="downloads"
            )

        async def _download() -> object:
            return await client.download_media(message, target)

        written = await self._run_telegram(
            account, "download media", _download()
        )
        if not written or not isinstance(written, str):
            # Telethon returns the written path on success and ``None`` when a
            # message turned out to have no downloadable media.
            raise file_error(
                "The message media could not be downloaded.",
                status_code=502,
            )
        # The path Telethon returns must still sit inside the data directory.
        final_path = confine_to_data_dir(written, self._data_dir)
        meta = self._file_metadata(final_path)
        media = media_to_dict(getattr(message, "media", None))
        # Prefer the media's declared MIME type over an extension guess.
        mime_type = meta["mime_type"]
        if media is not None and media.get("mime_type"):
            mime_type = media["mime_type"]
        return {
            "action": "media_downloaded",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "path": final_path,
            "filename": meta["filename"],
            "size": meta["size"],
            "mime_type": mime_type,
            "opened": False,
        }

    # --- group and channel administration ----------------------------------
    #
    # The administration surface creates groups/channels, joins/leaves chats,
    # lists members, invites users, manages admin rights, bans/restricts/
    # unbans users, sets default permissions and slow mode, and manages forum
    # topics and invite links. Every method requires an authenticated session
    # and maps Telethon/transport faults to a safe `ApiError`. The mutations
    # resolve their targets through the shared `resolve_entity` helper, sanitize
    # any agent-supplied text before it crosses into the action, and return a
    # dict that names the action and carries the stable ids so a CLI/skill can
    # drive a human confirmation flow before a destructive or visible action.
    #
    # Telethon API note: a few of these use Telethon's real high-level helpers
    # (`get_participants`); the rest go through raw `functions.channels.*` /
    # `functions.messages.*` requests built by the injectable `_admin_request`
    # factory, because Telethon's high-level client has no convenience method
    # for them. Every request class was verified against the installed Telethon.

    @staticmethod
    def _is_basic_group(entity: object) -> bool:
        """Return whether a resolved entity is a Telethon basic ``Chat``.

        A basic group is a legacy ``Chat`` (not a ``Channel``): it has neither
        the ``broadcast`` nor the ``megagroup`` flag, and it is not a user.
        Basic groups use the ``messages.*`` admin requests; supergroups and
        channels use the ``channels.*`` ones, so handlers branch on this.

        The ``broadcast``/``megagroup`` flags are the reliable discriminator:
        every Telethon ``Channel`` carries exactly one of them, and a basic
        ``Chat`` carries neither. A user peer is never a group.
        """
        if looks_like_user(entity):
            return False
        is_channel = bool(getattr(entity, "broadcast", False))
        is_megagroup = bool(getattr(entity, "megagroup", False))
        return not (is_channel or is_megagroup)

    @staticmethod
    def _require_not_user(entity: object) -> None:
        """Raise a safe 404 when an admin operation targets a user peer.

        Group/channel administration operates on chats only. A reference that
        resolves to a user has no members, admins, topics, or invite links, so
        it is surfaced as ``telegram_entity_not_found`` rather than a confusing
        partial result.
        """
        if looks_like_user(entity):
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram group or channel could not be found.",
                status_code=404,
            )

    async def create_chat(
        self,
        title: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        chat_type: str = "group",
        about: str | None = None,
        member_refs: list[str] | None = None,
    ) -> dict[str, object]:
        """Create a new basic group, supergroup, or broadcast channel.

        ``title`` is agent-supplied and sanitized as a short identity field
        before it crosses into the action; ``about`` (used for a supergroup or
        channel) is sanitized as free text. ``member_refs`` are resolved to
        user entities and seeded into the chat. A basic group requires at least
        one member, so an empty ``member_refs`` for ``chat_type='group'`` is
        rejected with ``validation_error``.

        Returns a normalized result naming the action and carrying the new
        chat's metadata.
        """
        client = await self.require_authorized(account)
        clean_title = sanitize_text(title)
        if not clean_title:
            raise ApiError(
                ErrorCode.validation_error,
                "Chat title is empty after sanitization.",
                status_code=400,
            )
        clean_about = sanitize_text(about, multiline=True) if about else None
        # Resolve every seed member up front so an unresolvable reference fails
        # before the chat is created.
        members: list[object] = []
        for ref in member_refs or []:
            members.append(await resolve_entity(client, ref))

        async def _create() -> object:
            if chat_type == "group":
                if not members:
                    raise ApiError(
                        ErrorCode.validation_error,
                        "Creating a basic group requires at least one member.",
                        status_code=400,
                    )
                request = self._admin_request(
                    "create_chat", users=members, title=clean_title
                )
            else:
                request = self._admin_request(
                    "create_channel",
                    title=clean_title,
                    about=clean_about or "",
                    broadcast=chat_type == "channel",
                    megagroup=chat_type == "supergroup",
                )
            return await client(request)

        result = await self._run_telegram(account, "create chat", _create())
        # ``CreateChat``/``CreateChannel`` resolve to an ``Updates`` object
        # carrying the new peer on ``.chats``; take the first chat.
        chats = getattr(result, "chats", None) or []
        new_chat = chats[0] if chats else None
        chat = chat_to_dict(new_chat)
        return {"action": "chat_created", "chat": chat}

    async def join_chat(
        self, chat_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Join a group or channel by username or invite link.

        A public ``chat_ref`` (username / public link) is resolved and joined
        with ``channels.JoinChannel``; a private ``+hash`` / ``joinchat`` invite
        link is joined with ``messages.ImportChatInvite`` using the link's
        hash, since a private invite cannot be resolved to an entity before
        joining. Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        ref = parse_entity_ref(chat_ref)

        if ref.kind is EntityRefKind.invite_link:
            invite_hash = self._invite_hash(ref.value)

            async def _join_private() -> object:
                request = self._admin_request("import_invite", hash=invite_hash)
                return await client(request)

            result = await self._run_telegram(
                account, "join chat", _join_private()
            )
            chats = getattr(result, "chats", None) or []
            chat_id = _safe_int(getattr(chats[0], "id", None)) if chats else None
            return {"action": "chat_joined", "chat_id": chat_id}

        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)

        async def _join_public() -> object:
            request = self._admin_request("join", channel=entity)
            return await client(request)

        await self._run_telegram(account, "join chat", _join_public())
        return {
            "action": "chat_joined",
            "chat_id": _safe_int(getattr(entity, "id", None)),
        }

    @staticmethod
    def _invite_hash(invite_ref: str) -> str:
        """Extract the bare invite hash from a private invite link/token.

        Accepts a full ``t.me/+hash`` / ``t.me/joinchat/hash`` URL or a bare
        ``+hash`` token (the forms ``parse_entity_ref`` classifies as an
        invite link) and returns just the hash that ``ImportChatInvite`` needs.
        """
        token = invite_ref.strip()
        # Drop a t.me host prefix if present.
        match = _TME_HOST_RE.match(token)
        if match:
            token = match.group(1).strip().strip("/")
        if token.lower().startswith("joinchat/"):
            token = token.split("/", 1)[1]
        return token.lstrip("+")

    async def leave_chat(
        self, chat_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Leave a group or channel.

        A basic group is left with ``messages.DeleteChatUser`` (removing the
        account itself); a supergroup/channel with ``channels.LeaveChannel``.
        Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _leave() -> object:
            if self._is_basic_group(entity):
                me = await client.get_me()
                request = self._admin_request(
                    "delete_chat_user",
                    chat_id=chat_id,
                    user_id=me,
                )
            else:
                request = self._admin_request("leave", channel=entity)
            return await client(request)

        await self._run_telegram(account, "leave chat", _leave())
        return {"action": "chat_left", "chat_id": chat_id}

    async def list_members(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
        search: str | None = None,
    ) -> tuple[list[dict[str, object]], bool]:
        """List the members of a group or channel as normalized member dicts.

        Uses Telethon's real high-level ``get_participants`` helper (verified
        to exist on ``telethon.TelegramClient``), which yields ``User`` objects
        each carrying the underlying ``ChannelParticipant`` on ``.participant``.
        One extra participant beyond ``limit`` is fetched to compute
        ``has_more`` without a second round-trip. ``search`` filters by name.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)

        async def _fetch() -> list[object]:
            kwargs: dict[str, object] = {
                "limit": offset + limit + 1,
            }
            if search:
                kwargs["search"] = search
            participants = await client.get_participants(entity, **kwargs)
            return list(participants)

        members = await self._run_telegram(account, "list members", _fetch())
        window = members[offset : offset + limit + 1]
        has_more = len(window) > limit
        page = window[:limit]
        serialized = [
            m for m in (participant_to_dict(p) for p in page) if m
        ]
        return serialized, has_more

    async def invite_members(
        self,
        chat_ref: str,
        user_refs: list[str],
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Invite one or more users into a group or channel.

        Each ``user_ref`` is resolved to a user entity up front; an
        unresolvable reference fails before any invite is sent. A basic group
        uses ``messages.AddChatUser`` per user; a supergroup/channel uses a
        single ``channels.InviteToChannel`` for the batch. Returns a normalized
        result naming the action and the invited user ids.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        users: list[object] = []
        for ref in user_refs:
            users.append(await resolve_entity(client, ref))
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _invite() -> object:
            if self._is_basic_group(entity):
                for user in users:
                    request = self._admin_request(
                        "add_chat_user", chat_id=chat_id, user_id=user
                    )
                    await client(request)
                return True
            request = self._admin_request(
                "invite", channel=entity, users=users
            )
            return await client(request)

        await self._run_telegram(account, "invite members", _invite())
        invited_ids = [
            uid
            for uid in (_safe_int(getattr(u, "id", None)) for u in users)
            if uid is not None
        ]
        return {
            "action": "users_invited",
            "chat_id": chat_id,
            "invited_user_ids": invited_ids,
        }

    async def set_admin(
        self,
        chat_ref: str,
        user_ref: str,
        rights: dict[str, bool],
        account: str = DEFAULT_ACCOUNT,
        *,
        rank: str | None = None,
    ) -> dict[str, object]:
        """Promote a user to administrator or update their admin rights.

        ``rights`` is a plain flag dict of ``ChatAdminRights`` capabilities;
        the Telethon rights object is built inside the injectable
        ``_admin_request`` factory so this method never constructs a Telethon
        type. ``rank`` is an optional custom admin title, sanitized first. A
        basic group has no granular admin rights, so it uses
        ``messages.EditChatAdmin`` (a plain promote); a supergroup/channel uses
        ``channels.EditAdmin`` with the full rights set.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        user = await resolve_entity(client, user_ref)
        user_dict = self._user_dict_or_404(user)
        clean_rank = sanitize_text(rank) if rank else None
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _promote() -> object:
            if self._is_basic_group(entity):
                request = self._admin_request(
                    "edit_chat_admin",
                    chat_id=chat_id,
                    user_id=user,
                    is_admin=True,
                )
            else:
                request = self._admin_request(
                    "edit_admin",
                    channel=entity,
                    user_id=user,
                    admin_rights=dict(rights),
                    rank=clean_rank or "",
                )
            return await client(request)

        await self._run_telegram(account, "set admin", _promote())
        return {
            "action": "admin_granted",
            "chat_id": chat_id,
            "user_id": user_dict.get("id"),
            "user": user_dict,
        }

    async def remove_admin(
        self,
        chat_ref: str,
        user_ref: str,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Remove a user's administrator rights.

        A basic group uses ``messages.EditChatAdmin`` with ``is_admin=False``;
        a supergroup/channel uses ``channels.EditAdmin`` with an all-false
        rights set, which Telegram interprets as a demotion. Returns a
        normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        user = await resolve_entity(client, user_ref)
        user_dict = self._user_dict_or_404(user)
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _demote() -> object:
            if self._is_basic_group(entity):
                request = self._admin_request(
                    "edit_chat_admin",
                    chat_id=chat_id,
                    user_id=user,
                    is_admin=False,
                )
            else:
                # An all-false admin-rights set demotes the user.
                request = self._admin_request(
                    "edit_admin",
                    channel=entity,
                    user_id=user,
                    admin_rights={},
                    rank="",
                )
            return await client(request)

        await self._run_telegram(account, "remove admin", _demote())
        return {
            "action": "admin_removed",
            "chat_id": chat_id,
            "user_id": user_dict.get("id"),
            "user": user_dict,
        }

    async def ban_user(
        self,
        chat_ref: str,
        user_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        restrict: bool = False,
        permissions: dict[str, bool] | None = None,
        until_date: int | None = None,
    ) -> dict[str, object]:
        """Ban or restrict a user in a supergroup or channel.

        When ``restrict`` is false the user is fully banned: ``view_messages``
        is barred, removing them and barring rejoining. When ``restrict`` is
        true the user stays but the permissions in ``permissions`` (positive
        flags: ``true`` = allowed) are applied — any flag set to ``false``
        becomes a restriction. ``until_date`` makes the action temporary.

        ``permissions`` is a plain flag dict; the Telethon ``ChatBannedRights``
        is built inside the injectable ``_admin_request`` factory so this
        method never constructs a Telethon type. Banning is a
        ``channels.*``-only operation; a basic group is rejected with
        ``validation_error`` since it has no per-user ban API.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        if self._is_basic_group(entity):
            raise ApiError(
                ErrorCode.validation_error,
                "Banning is only supported in supergroups and channels, not "
                "basic groups.",
                status_code=400,
            )
        user = await resolve_entity(client, user_ref)
        user_dict = self._user_dict_or_404(user)
        chat_id = _safe_int(getattr(entity, "id", None))
        # Telethon ``ChatBannedRights`` flags are *restrictions*: true = barred.
        # A full ban bars viewing (and everything else); a restriction inverts
        # the supplied positive permission flags.
        if restrict:
            allowed = permissions or {}
            # The ``ChatBannedRights`` *request* type carries dedicated
            # ``send_gifs``/``send_games``/``send_inline`` restriction flags,
            # but our positive-permission model exposes no separate keys for
            # them (Telethon's ``ChatPermissions`` collapses them too). They
            # are therefore intentionally derived from the closest equivalent
            # the model does expose: ``send_gifs`` <- ``send_stickers`` and
            # ``send_games``/``send_inline`` <- ``send_media``. This is a
            # deliberate best-effort collapse, not a typo.
            banned_flags = {
                "send_messages": not allowed.get("send_messages", True),
                "send_media": not allowed.get("send_media", True),
                "send_stickers": not allowed.get("send_stickers", True),
                "send_gifs": not allowed.get("send_stickers", True),
                "send_games": not allowed.get("send_media", True),
                "send_inline": not allowed.get("send_media", True),
                "send_polls": not allowed.get("send_polls", True),
                "embed_links": not allowed.get("embed_links", True),
                "change_info": not allowed.get("change_info", True),
                "invite_users": not allowed.get("invite_users", True),
                "pin_messages": not allowed.get("pin_messages", True),
                "view_messages": False,
            }
        else:
            banned_flags = {
                "view_messages": True,
                "send_messages": True,
                "send_media": True,
                "send_stickers": True,
                "send_gifs": True,
                "send_games": True,
                "send_inline": True,
                "send_polls": True,
                "embed_links": True,
                "change_info": True,
                "invite_users": True,
                "pin_messages": True,
            }

        async def _ban() -> object:
            request = self._admin_request(
                "edit_banned",
                channel=entity,
                participant=user,
                banned_rights=banned_flags,
                until_date=until_date,
            )
            return await client(request)

        what = "restrict user" if restrict else "ban user"
        await self._run_telegram(account, what, _ban())
        return {
            "action": "user_restricted" if restrict else "user_banned",
            "chat_id": chat_id,
            "user_id": user_dict.get("id"),
            "user": user_dict,
        }

    async def unban_user(
        self,
        chat_ref: str,
        user_ref: str,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Unban or unrestrict a user in a supergroup or channel.

        Issues a ``channels.EditBanned`` with an all-false (empty-restriction)
        rights set, which lifts every ban/restriction. A basic group is
        rejected since it has no per-user ban API. Returns a normalized result
        naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        if self._is_basic_group(entity):
            raise ApiError(
                ErrorCode.validation_error,
                "Unbanning is only supported in supergroups and channels, not "
                "basic groups.",
                status_code=400,
            )
        user = await resolve_entity(client, user_ref)
        user_dict = self._user_dict_or_404(user)
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _unban() -> object:
            # An all-false ``ChatBannedRights`` lifts every restriction.
            request = self._admin_request(
                "edit_banned",
                channel=entity,
                participant=user,
                banned_rights={},
                until_date=None,
            )
            return await client(request)

        await self._run_telegram(account, "unban user", _unban())
        return {
            "action": "user_unbanned",
            "chat_id": chat_id,
            "user_id": user_dict.get("id"),
            "user": user_dict,
        }

    async def set_default_permissions(
        self,
        chat_ref: str,
        permissions: dict[str, bool],
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Set a group's default member permissions.

        ``permissions`` is a plain flag dict of positive permissions (``true``
        = allowed); it is inverted into a ``ChatBannedRights`` restriction set
        inside the injectable ``_admin_request`` factory. Applies to both basic
        groups and supergroups via ``messages.EditChatDefaultBannedRights``.
        Returns a normalized result naming the action and the permissions now
        in effect.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        chat_id = _safe_int(getattr(entity, "id", None))
        # Invert positive permissions into restriction flags for Telegram.
        # The ``ChatBannedRights`` request type has dedicated
        # ``send_gifs``/``send_games``/``send_inline`` flags with no separate
        # key in our positive-permission model, so they are intentionally
        # derived from the closest equivalent: ``send_gifs`` <-
        # ``send_stickers`` and ``send_games``/``send_inline`` <-
        # ``send_media``. Deliberate best-effort collapse, not a typo.
        banned_flags = {
            "send_messages": not permissions.get("send_messages", True),
            "send_media": not permissions.get("send_media", True),
            "send_stickers": not permissions.get("send_stickers", True),
            "send_gifs": not permissions.get("send_stickers", True),
            "send_games": not permissions.get("send_media", True),
            "send_inline": not permissions.get("send_media", True),
            "send_polls": not permissions.get("send_polls", True),
            "embed_links": not permissions.get("embed_links", True),
            "change_info": not permissions.get("change_info", True),
            "invite_users": not permissions.get("invite_users", True),
            "pin_messages": not permissions.get("pin_messages", True),
        }

        async def _set() -> object:
            request = self._admin_request(
                "default_permissions",
                peer=entity,
                banned_rights=banned_flags,
            )
            return await client(request)

        await self._run_telegram(
            account, "set default permissions", _set()
        )
        return {
            "action": "permissions_updated",
            "chat_id": chat_id,
            "permissions": permissions,
        }

    async def set_slow_mode(
        self,
        chat_ref: str,
        seconds: int,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Set a supergroup's slow-mode delay.

        ``seconds`` is the per-user delay between messages; ``0`` disables slow
        mode. Slow mode is a supergroup feature, so a basic group is rejected
        with ``validation_error``. Returns a normalized result naming the
        action and the delay now in effect.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        if self._is_basic_group(entity):
            raise ApiError(
                ErrorCode.validation_error,
                "Slow mode is only supported in supergroups, not basic groups.",
                status_code=400,
            )
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _set() -> object:
            request = self._admin_request(
                "slow_mode", channel=entity, seconds=seconds
            )
            return await client(request)

        await self._run_telegram(account, "set slow mode", _set())
        return {
            "action": "slow_mode_updated",
            "chat_id": chat_id,
            "seconds": seconds,
        }

    async def list_topics(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List the forum topics of a forum-enabled supergroup.

        Issues ``messages.GetForumTopics``. Only forum-enabled supergroups have
        topics; for a non-forum chat Telegram raises an error which maps to a
        safe ``ApiError`` so the caller learns topics are unavailable rather
        than receiving a misleading empty list.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)

        async def _fetch() -> list[object]:
            request = self._admin_request(
                "get_topics", peer=entity, limit=limit
            )
            result = await client(request)
            # ``messages.ForumTopics`` carries the topics on ``.topics``;
            # tolerate a bare list so the offline double can stay minimal.
            topics = getattr(result, "topics", result)
            return list(topics or [])

        topics = await self._run_telegram(account, "list topics", _fetch())
        return [t for t in (topic_to_dict(x) for x in topics) if t]

    @staticmethod
    def _extract_created_topic_id(
        result: object, random_id: int
    ) -> int | None:
        """Pull the new forum topic's id out of a ``CreateForumTopic`` result.

        ``messages.CreateForumTopic`` resolves to an ``Updates`` object with
        no top-level id. A forum topic's id is the id of the service message
        that opens it; Telegram reports that id inside ``Updates.updates`` as
        an ``UpdateMessageID`` whose ``random_id`` equals the one we sent.
        Matching on ``random_id`` ties the returned id to this exact request
        (a generic "first id" scan could pick up an unrelated update). Returns
        ``None`` only when no matching update is present.
        """
        updates = getattr(result, "updates", None)
        if not isinstance(updates, (list, tuple)):
            return None
        for update in updates:
            if (
                getattr(update, "random_id", None) == random_id
                and getattr(update, "id", None) is not None
            ):
                return _safe_int(getattr(update, "id", None))
        return None

    async def create_topic(
        self,
        chat_ref: str,
        title: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        icon_color: int | None = None,
    ) -> dict[str, object]:
        """Create a forum topic in a forum-enabled supergroup.

        ``title`` is agent-supplied and sanitized as a short identity field
        before it crosses into the action. A fresh ``random_id`` is generated
        per call (Telegram requires one for deduplication). Returns a
        normalized result naming the action and the new topic's metadata.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        clean_title = sanitize_text(title)
        if not clean_title:
            raise ApiError(
                ErrorCode.validation_error,
                "Topic title is empty after sanitization.",
                status_code=400,
            )
        chat_id = _safe_int(getattr(entity, "id", None))
        # Telegram requires a client-generated random id for deduplication;
        # ``secrets`` gives a cryptographically strong 63-bit value.
        random_id = secrets.randbits(63)

        async def _create() -> object:
            request = self._admin_request(
                "create_topic",
                peer=entity,
                title=clean_title,
                icon_color=icon_color,
                random_id=random_id,
            )
            return await client(request)

        result = await self._run_telegram(
            account, "create topic", _create()
        )
        # ``CreateForumTopic`` resolves to an ``Updates`` object that has no
        # top-level ``.id``. The new topic's id IS the id of the service
        # message that creates it, which Telegram echoes back inside the
        # ``Updates.updates`` list as an ``UpdateMessageID`` whose
        # ``random_id`` matches the one we sent. Match on that ``random_id``
        # so the id is tied unambiguously to this request.
        topic_id = self._extract_created_topic_id(result, random_id)
        topic = {
            "id": topic_id,
            "title": clean_title,
            "closed": False,
            "sanitized": True,
        }
        return {
            "action": "topic_created",
            "chat_id": chat_id,
            "topic": topic,
        }

    async def list_invite_links(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List the invite links of a group or channel created by the account.

        Issues ``messages.GetExportedChatInvites`` for the account's own user
        as the ``admin_id``. Listing invite links requires admin permission; a
        permission fault maps to a safe ``ApiError``.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)

        async def _fetch() -> list[object]:
            me = await client.get_me()
            request = self._admin_request(
                "get_invites", peer=entity, admin_id=me, limit=limit
            )
            result = await client(request)
            # ``messages.ExportedChatInvites`` carries ``.invites``; tolerate a
            # bare list so the offline double can stay minimal.
            invites = getattr(result, "invites", result)
            return list(invites or [])

        invites = await self._run_telegram(
            account, "list invite links", _fetch()
        )
        return [i for i in (invite_link_to_dict(x) for x in invites) if i]

    async def create_invite_link(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        expire_date: int | None = None,
        usage_limit: int | None = None,
        title: str | None = None,
    ) -> dict[str, object]:
        """Create a new invite link for a group or channel.

        Issues ``messages.ExportChatInvite``. ``title`` is an optional
        admin-facing label, sanitized first; ``expire_date`` and
        ``usage_limit`` bound the link. Returns a normalized result naming the
        action and the new link.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        self._require_not_user(entity)
        clean_title = sanitize_text(title) if title else None
        chat_id = _safe_int(getattr(entity, "id", None))

        async def _create() -> object:
            request = self._admin_request(
                "export_invite",
                peer=entity,
                expire_date=expire_date,
                usage_limit=usage_limit,
                title=clean_title,
            )
            return await client(request)

        result = await self._run_telegram(
            account, "create invite link", _create()
        )
        return {
            "action": "invite_link_created",
            "chat_id": chat_id,
            "invite_link": invite_link_to_dict(result),
        }


    # --- profile, folders, and drafts --------------------------------------
    #
    # The profile/folders/drafts surface reads and updates the account's own
    # profile (name, bio, username) and profile photo, manages Telegram dialog
    # folders (list/create/update/reorder/delete), and manages message drafts
    # (list/save/clear). Every method requires an authenticated session and
    # maps Telethon/transport faults to a safe `ApiError`. The mutations
    # sanitize any agent-supplied text before it crosses into the action and
    # return a dict that names the action.
    #
    # Telethon API note: the high-level client exposes no convenience method
    # for these operations, so each goes through a raw `functions.account.*` /
    # `functions.photos.*` / `functions.messages.*` request built by the
    # injectable `_profile_request` factory. Every request class was verified
    # against the installed Telethon. `get_me`, `get_profile_photos`, and
    # `upload_file` are genuine high-level helpers and are used directly.

    # Reserved id range for folders. Telegram's own folder ids start at 2
    # (0 = "All chats", 1 = "Archive"); a newly created folder picks the
    # lowest free id at or above this floor so it never collides with the
    # reserved ones or an existing folder.
    _FOLDER_ID_FLOOR = 2
    _FOLDER_ID_CEILING = 255

    async def get_profile(
        self, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return the authenticated account's own profile as a safe dict.

        Fetches the own user with ``get_me`` for the identity fields, then
        issues ``users.GetFullUser`` for the ``about``/bio text — a plain
        ``get_me`` ``User`` never carries the bio, so without the full-user
        fetch the ``bio`` field would always be ``null``. The two results are
        merged and normalized through :func:`me_to_safe_dict`. The phone
        number is never read or returned. Requires an authenticated session.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> object:
            return await client.get_me()

        me = await self._run_telegram(account, "get profile", _fetch())
        if me is None:
            raise ApiError(
                ErrorCode.telegram_auth_required,
                "Telegram account is not authenticated.",
                status_code=401,
                details={"account": account},
            )

        about = await self._fetch_own_about(client, account)
        return me_to_safe_dict(me, about=about)

    async def _fetch_own_about(
        self, client: TelegramClient, account: str
    ) -> str | None:
        """Fetch the account's own ``about``/bio text via ``users.GetFullUser``.

        The bio is not present on the ``User`` object ``get_me`` returns; it
        lives only on the full-user record. ``users.GetFullUser`` resolves to a
        ``users.UserFull`` carrying the full record on ``.full_user``, whose
        ``.about`` holds the bio. A bare object exposing ``.about`` is also
        tolerated so the offline double can stay minimal. Returns ``None`` when
        the bio is unset; a transient fetch failure is mapped to a safe error
        like every other Telegram call.
        """

        async def _fetch() -> str | None:
            request = self._profile_request("get_full_user", id="me")
            result = await client(request)
            # ``users.GetFullUser`` resolves to a ``users.UserFull`` carrying
            # the full record on ``.full_user``; tolerate a bare object that
            # exposes ``.about`` directly so the test double can stay minimal.
            full_user = getattr(result, "full_user", result)
            return getattr(full_user, "about", None)

        return await self._run_telegram(account, "get profile bio", _fetch())

    async def update_profile(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        bio: str | None = None,
    ) -> dict[str, object]:
        """Update the account's own profile name and/or bio.

        Only the fields explicitly supplied are changed; an omitted field
        (``None``) leaves the current value untouched. ``first_name`` /
        ``last_name`` / ``bio`` are agent-supplied and sanitized before they
        cross into the Telegram action — an empty string clears a name field.
        At least one field must be supplied. Returns a normalized result
        naming the action and the profile after the change.
        """
        client = await self.require_authorized(account)
        if first_name is None and last_name is None and bio is None:
            raise ApiError(
                ErrorCode.validation_error,
                "Provide at least one profile field to update.",
                status_code=400,
            )
        # Sanitize each supplied field. A supplied empty/blank name is a
        # deliberate clear, so an empty string is preserved (not dropped to
        # ``None``); ``sanitize_text`` returns ``None`` for empty input, so an
        # empty-string clear is rebuilt explicitly.
        update_kwargs: dict[str, object] = {}
        if first_name is not None:
            update_kwargs["first_name"] = sanitize_text(first_name) or ""
        if last_name is not None:
            update_kwargs["last_name"] = sanitize_text(last_name) or ""
        if bio is not None:
            update_kwargs["about"] = sanitize_text(bio, multiline=True) or ""

        async def _update() -> object:
            request = self._profile_request("update_profile", **update_kwargs)
            return await client(request)

        await self._run_telegram(account, "update profile", _update())
        profile = await self.get_profile(account)
        return {"action": "profile_updated", "profile": profile}

    async def set_username(
        self, username: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Set or clear the account's public username.

        ``username`` is the agent-supplied new username; an empty string
        clears the current username. A non-empty value is sanitized as a short
        identity field before it crosses into the action. Returns a normalized
        result naming the action and the profile after the change.
        """
        client = await self.require_authorized(account)
        # An empty username is a deliberate clear; a non-empty one is
        # sanitized. ``sanitize_text`` drops empty input to ``None``, so the
        # clear case is rebuilt explicitly as an empty string.
        clean = sanitize_text(username) or "" if username else ""

        async def _update() -> object:
            request = self._profile_request(
                "update_username", username=clean
            )
            return await client(request)

        await self._run_telegram(account, "set username", _update())
        profile = await self.get_profile(account)
        return {"action": "username_updated", "profile": profile}

    async def set_profile_photo(
        self, path: object, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Set the account's profile photo from a local image file.

        The path is resolved and confined inside the data directory exactly
        like the media-upload surface, then uploaded with the high-level
        ``upload_file`` helper and applied with a raw
        ``photos.UploadProfilePhoto`` request. Returns a normalized result
        naming the action and the profile after the change.
        """
        resolved = self._resolve_upload_path(path)
        client = await self.require_authorized(account)

        async def _set() -> object:
            uploaded = await client.upload_file(resolved)
            request = self._profile_request(
                "upload_profile_photo", file=uploaded
            )
            return await client(request)

        await self._run_telegram(account, "set profile photo", _set())
        profile = await self.get_profile(account)
        return {"action": "profile_photo_updated", "profile": profile}

    async def delete_profile_photo(
        self, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Delete the account's current profile photo.

        Fetches the account's own profile photos and deletes the most recent
        one with a raw ``photos.DeletePhotos`` request. When the account has
        no profile photo the call is a no-op reported with ``deleted: false``.
        Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)

        async def _delete() -> bool:
            photos = await client.get_profile_photos("me")
            photo_list = list(photos or [])
            if not photo_list:
                return False
            # ``get_profile_photos`` yields the photos newest-first; the
            # current profile photo is the first entry.
            request = self._profile_request(
                "delete_photos", photos=[photo_list[0]]
            )
            await client(request)
            return True

        deleted = await self._run_telegram(
            account, "delete profile photo", _delete()
        )
        return {"action": "profile_photo_deleted", "deleted": bool(deleted)}

    async def get_privacy(
        self, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return the account's global privacy settings as a safe dict.

        A privacy-facing read helper: issues ``account.GetGlobalPrivacySettings``
        and exposes only the account-wide privacy flags. No secrets are
        involved. Requires an authenticated session.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> object:
            request = self._profile_request("get_global_privacy")
            return await client(request)

        settings = await self._run_telegram(
            account, "get privacy", _fetch()
        )
        return {
            "archive_and_mute_new_noncontact_peers": bool(
                getattr(
                    settings,
                    "archive_and_mute_new_noncontact_peers",
                    False,
                )
            ),
            "keep_archived_unmuted": bool(
                getattr(settings, "keep_archived_unmuted", False)
            ),
            "keep_archived_folders": bool(
                getattr(settings, "keep_archived_folders", False)
            ),
            "sanitized": True,
        }

    async def _fetch_dialog_filters(
        self, client: TelegramClient, account: str
    ) -> list[object]:
        """Fetch the raw list of the account's dialog filters (folders).

        Issues ``messages.GetDialogFilters``; the response is a
        ``messages.DialogFilters`` carrying ``.filters`` (newer Telethon) — a
        bare list is tolerated so the offline double can stay minimal.
        """

        async def _fetch() -> list[object]:
            request = self._profile_request("get_dialog_filters")
            result = await client(request)
            filters = getattr(result, "filters", result)
            return list(filters or [])

        return await self._run_telegram(
            account, "list folders", _fetch()
        )

    async def list_folders(
        self, account: str = DEFAULT_ACCOUNT
    ) -> list[dict[str, object]]:
        """List the account's Telegram dialog folders as normalized dicts.

        Issues ``messages.GetDialogFilters`` and serializes each folder
        through :func:`folder_to_dict`. The implicit "All chats" folder is
        included with id 0. Requires an authenticated session.
        """
        client = await self.require_authorized(account)
        filters = await self._fetch_dialog_filters(client, account)
        return [f for f in (folder_to_dict(x) for x in filters) if f]

    @staticmethod
    def _real_folder_ids(filters: list[object]) -> list[int]:
        """Return the integer ids of the real (non-default) folders.

        The implicit ``DialogFilterDefault`` carries no id; it is skipped so
        the returned ids are only those of editable/deletable folders.
        """
        ids: list[int] = []
        for flt in filters:
            if type(flt).__name__ == "DialogFilterDefault":
                continue
            fid = _safe_int(getattr(flt, "id", None))
            if fid is not None:
                ids.append(fid)
        return ids

    def _next_folder_id(self, existing_ids: list[int]) -> int:
        """Pick the lowest free folder id at or above the reserved floor.

        Telegram reserves ids 0/1 for "All chats"/"Archive"; a new folder
        takes the smallest id from the floor upward that no existing folder
        uses, so create is deterministic and never collides.
        """
        used = set(existing_ids)
        candidate = self._FOLDER_ID_FLOOR
        while candidate in used:
            candidate += 1
        if candidate > self._FOLDER_ID_CEILING:
            raise ApiError(
                ErrorCode.validation_error,
                "The account has reached the maximum number of folders.",
                status_code=400,
            )
        return candidate

    async def _resolve_input_peers(
        self, client: TelegramClient, refs: list[str]
    ) -> list[object]:
        """Resolve a list of chat references to Telethon input peers.

        Folder membership is expressed as ``InputPeer`` objects, so each
        reference is resolved with the high-level ``get_input_entity`` helper.
        An unresolvable reference raises a safe ``telegram_entity_not_found``.
        """
        peers: list[object] = []
        for ref in refs:
            # Validate/classify the reference first so an empty or malformed
            # token fails with ``validation_error`` rather than a Telethon
            # exception; then resolve it to an input peer.
            parsed = parse_entity_ref(ref)
            lookup: object = (
                parsed.as_int
                if parsed.kind is EntityRefKind.id
                else parsed.value
            )
            try:
                peer = await client.get_input_entity(lookup)
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - mapped to a safe error
                logger.info(
                    "Folder peer resolution failed for a %s reference",
                    parsed.kind.value,
                )
                name = type(exc).__name__
                if name in {
                    "UsernameNotOccupiedError",
                    "UsernameInvalidError",
                    "PeerIdInvalidError",
                    "ChannelPrivateError",
                    "ValueError",
                    "TypeError",
                }:
                    raise ApiError(
                        ErrorCode.telegram_entity_not_found,
                        "A chat referenced by the folder could not be found.",
                        status_code=404,
                        details={"ref_kind": parsed.kind.value},
                    ) from None
                raise _safe_telegram_error(exc) from None
            peers.append(peer)
        return peers

    async def create_folder(
        self,
        title: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        flags: dict[str, bool] | None = None,
    ) -> dict[str, object]:
        """Create a new Telegram dialog folder.

        ``title`` is agent-supplied and sanitized as a short identity field
        before it crosses into the action. ``include`` / ``exclude`` are chat
        references resolved to input peers; ``flags`` carries the structural
        dialog-filter flags. A fresh, collision-free folder id is chosen from
        the current folder list. Returns a normalized result naming the action
        and the new folder's metadata.
        """
        client = await self.require_authorized(account)
        clean_title = sanitize_text(title)
        if not clean_title:
            raise ApiError(
                ErrorCode.validation_error,
                "Folder title is empty after sanitization.",
                status_code=400,
            )
        existing = await self._fetch_dialog_filters(client, account)
        # Benign TOCTOU: the free id is chosen from the folder list fetched
        # here, then the create is a separate request. A concurrent client
        # could claim the same id in between. Acceptable for the single-account
        # v1 surface; if it ever matters, Telegram itself rejects a duplicate
        # filter id, so the create would surface a safe error rather than
        # silently corrupt state.
        folder_id = self._next_folder_id(self._real_folder_ids(existing))
        include_peers = await self._resolve_input_peers(
            client, include or []
        )
        exclude_peers = await self._resolve_input_peers(
            client, exclude or []
        )

        async def _create() -> object:
            request = self._profile_request(
                "update_dialog_filter",
                id=folder_id,
                title=clean_title,
                include_peers=include_peers,
                exclude_peers=exclude_peers,
                flags=flags or {},
            )
            return await client(request)

        await self._run_telegram(account, "create folder", _create())
        folder = {
            "id": folder_id,
            "title": clean_title,
            "is_default": False,
            "sanitized": True,
        }
        return {
            "action": "folder_created",
            "folder_id": folder_id,
            "folder": folder,
        }

    @staticmethod
    def _find_folder(
        filters: list[object], folder_id: int
    ) -> object | None:
        """Return the dialog filter with ``folder_id``, or ``None`` if absent.

        The implicit ``DialogFilterDefault`` is skipped: it has no id and is
        never an editable/deletable target.
        """
        for flt in filters:
            if type(flt).__name__ == "DialogFilterDefault":
                continue
            if _safe_int(getattr(flt, "id", None)) == folder_id:
                return flt
        return None

    @staticmethod
    def _folder_flags(folder: object) -> dict[str, bool]:
        """Extract the structural dialog-filter flags from an existing folder.

        Used when an update leaves the flags untouched: the current values are
        carried forward so an edit does not silently reset them.
        """
        keys = (
            "contacts",
            "non_contacts",
            "groups",
            "broadcasts",
            "bots",
            "exclude_muted",
            "exclude_read",
            "exclude_archived",
        )
        return {k: bool(getattr(folder, k, False)) for k in keys}

    async def update_folder(
        self,
        folder_id: int,
        account: str = DEFAULT_ACCOUNT,
        *,
        title: str | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> dict[str, object]:
        """Update an existing Telegram dialog folder.

        Only the supplied fields change: an omitted ``title`` keeps the current
        title, and an omitted ``include`` / ``exclude`` keeps the current peer
        set. ``title`` is sanitized before it crosses into the action. The
        folder must already exist; an unknown id raises
        ``telegram_entity_not_found``. The default "All chats" folder cannot
        be edited. Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        if folder_id <= 0:
            raise ApiError(
                ErrorCode.validation_error,
                "The default folder cannot be edited.",
                status_code=400,
            )
        existing = await self._fetch_dialog_filters(client, account)
        current = self._find_folder(existing, folder_id)
        if current is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested folder could not be found.",
                status_code=404,
                details={"folder_id": folder_id},
            )
        # Carry the current title forward when none is supplied; sanitize a
        # supplied one and reject an empty result.
        if title is not None:
            clean_title = sanitize_text(title)
            if not clean_title:
                raise ApiError(
                    ErrorCode.validation_error,
                    "Folder title is empty after sanitization.",
                    status_code=400,
                )
        else:
            clean_title = folder_title_text(
                getattr(current, "title", None)
            ) or ""

        # Resolve a supplied include/exclude set; otherwise carry the current
        # peers forward unchanged.
        if include is not None:
            include_peers = await self._resolve_input_peers(client, include)
        else:
            include_peers = list(getattr(current, "include_peers", None) or [])
        if exclude is not None:
            exclude_peers = await self._resolve_input_peers(client, exclude)
        else:
            exclude_peers = list(getattr(current, "exclude_peers", None) or [])

        async def _update() -> object:
            request = self._profile_request(
                "update_dialog_filter",
                id=folder_id,
                title=clean_title,
                include_peers=include_peers,
                exclude_peers=exclude_peers,
                flags=self._folder_flags(current),
            )
            return await client(request)

        await self._run_telegram(account, "update folder", _update())
        folder = {
            "id": folder_id,
            "title": clean_title or None,
            "is_default": False,
            "sanitized": True,
        }
        return {
            "action": "folder_updated",
            "folder_id": folder_id,
            "folder": folder,
        }

    async def reorder_folders(
        self, order: list[int], account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Reorder the account's Telegram dialog folders.

        ``order`` is the complete list of folder ids in their new display
        order. Every id must name an existing folder; an unknown id raises
        ``telegram_entity_not_found``. Returns a normalized result naming the
        action and the order now in effect.
        """
        client = await self.require_authorized(account)
        existing = await self._fetch_dialog_filters(client, account)
        known = set(self._real_folder_ids(existing))
        unknown = [fid for fid in order if fid not in known]
        if unknown:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "One or more folder ids in the order do not exist.",
                status_code=404,
                details={"unknown_folder_ids": unknown},
            )

        async def _reorder() -> object:
            request = self._profile_request(
                "reorder_dialog_filters", order=list(order)
            )
            return await client(request)

        await self._run_telegram(account, "reorder folders", _reorder())
        return {"action": "folders_reordered", "order": list(order)}

    async def delete_folder(
        self, folder_id: int, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Delete a Telegram dialog folder.

        The folder must already exist; an unknown id raises
        ``telegram_entity_not_found``. The default "All chats" folder cannot
        be deleted. Issues ``messages.UpdateDialogFilter`` with no filter,
        which Telegram interprets as a deletion. Returns a normalized result
        naming the action.
        """
        client = await self.require_authorized(account)
        if folder_id <= 0:
            raise ApiError(
                ErrorCode.validation_error,
                "The default folder cannot be deleted.",
                status_code=400,
            )
        existing = await self._fetch_dialog_filters(client, account)
        if self._find_folder(existing, folder_id) is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested folder could not be found.",
                status_code=404,
                details={"folder_id": folder_id},
            )

        async def _delete() -> object:
            request = self._profile_request(
                "update_dialog_filter", id=folder_id, delete=True
            )
            return await client(request)

        await self._run_telegram(account, "delete folder", _delete())
        return {"action": "folder_deleted", "folder_id": folder_id}

    @staticmethod
    def _peer_id(peer: object) -> int | None:
        """Resolve a Telethon ``Peer`` / entity to its stable chat id.

        ``GetAllDrafts`` pairs each draft with a ``Peer`` (``PeerUser`` /
        ``PeerChat`` / ``PeerChannel``); the concrete id lives on a different
        attribute per type. This reads whichever is present so the draft's
        ``chat_id`` is stable. A bare ``id`` attribute is also honored so the
        offline double can stay minimal.
        """
        for attr in ("user_id", "chat_id", "channel_id", "id"):
            value = _safe_int(getattr(peer, attr, None))
            if value is not None:
                return value
        return None

    async def list_drafts(
        self, account: str = DEFAULT_ACCOUNT
    ) -> list[dict[str, object]]:
        """List the account's saved message drafts as normalized dicts.

        Issues ``messages.GetAllDrafts``; the response is an ``Updates`` object
        whose ``.updates`` list carries ``UpdateDraftMessage`` items, each
        pairing a peer with a draft. Each draft is serialized through
        :func:`draft_to_dict`; empty drafts are dropped. Requires an
        authenticated session.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            request = self._profile_request("get_all_drafts")
            result = await client(request)
            # ``GetAllDrafts`` resolves to an ``Updates`` carrying the drafts
            # on ``.updates``; tolerate a bare list so the double stays minimal.
            updates = getattr(result, "updates", result)
            return list(updates or [])

        updates = await self._run_telegram(account, "list drafts", _fetch())
        drafts: list[dict[str, object]] = []
        for update in updates:
            # Each ``UpdateDraftMessage`` carries ``.peer`` and ``.draft``.
            peer_id = self._peer_id(getattr(update, "peer", None))
            serialized = draft_to_dict(
                peer_id, getattr(update, "draft", None)
            )
            if serialized is not None:
                drafts.append(serialized)
        return drafts

    async def save_draft(
        self,
        chat_ref: str,
        text: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        reply_to: int | None = None,
    ) -> dict[str, object]:
        """Save a message draft in a chat.

        ``text`` is the agent-supplied draft body, sanitized as multi-line
        free text before it crosses into the action; an empty result after
        cleaning is rejected. ``reply_to`` optionally threads the draft under
        an existing message. Returns a normalized result naming the action and
        the saved draft.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        clean = sanitize_text(text, multiline=True)
        if not clean:
            raise ApiError(
                ErrorCode.validation_error,
                "Draft text is empty after sanitization.",
                status_code=400,
            )

        async def _save() -> object:
            request = self._profile_request(
                "save_draft",
                peer=entity,
                message=clean,
                reply_to=reply_to,
            )
            return await client(request)

        await self._run_telegram(account, "save draft", _save())
        chat_id = _safe_int(getattr(entity, "id", None))
        return {
            "action": "draft_saved",
            "chat_id": chat_id,
            "draft": {
                "chat_id": chat_id,
                "text": clean,
                "reply_to_message_id": reply_to,
                "sanitized": True,
            },
        }

    async def clear_draft(
        self, chat_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Clear any saved message draft in a chat.

        Issues ``messages.SaveDraft`` with an empty body, which Telegram
        interprets as removing the draft. Returns a normalized result naming
        the action; ``draft`` is ``null`` because nothing remains saved.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _clear() -> object:
            request = self._profile_request(
                "save_draft", peer=entity, message="", reply_to=None
            )
            return await client(request)

        await self._run_telegram(account, "clear draft", _clear())
        return {
            "action": "draft_cleared",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "draft": None,
        }


# A process-wide manager built from the import-time settings. Endpoints depend
# on this via FastAPI's dependency injection so tests can override it.
manager = TelegramClientManager()
