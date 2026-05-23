"""Profile, folder, and draft methods for the manager."""

from __future__ import annotations

import logging

from app.errors import ApiError, ErrorCode
from app.normalize import (
    EntityRefKind,
    _safe_int,
    draft_to_dict,
    folder_title_text,
    folder_to_dict,
    me_to_safe_dict,
    parse_entity_ref,
    resolve_entity,
    sanitize_text,
)
from app.normalize import map_telegram_error as _safe_telegram_error

from .types import DEFAULT_ACCOUNT, TelegramClient

logger = logging.getLogger("telegram_client_api.telegram")


class ProfileMethodsMixin:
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
