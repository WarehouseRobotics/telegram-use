"""Lazy Telethon client and request builders."""

from __future__ import annotations

from app.config import Settings

from .types import TelegramClient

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


