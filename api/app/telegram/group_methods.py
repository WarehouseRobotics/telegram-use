"""Group and channel administration methods for the manager."""

from __future__ import annotations

import secrets

from app.errors import ApiError, ErrorCode
from app.normalize import (
    EntityRefKind,
    _TME_HOST_RE,
    _safe_int,
    chat_to_dict,
    invite_link_to_dict,
    looks_like_user,
    parse_entity_ref,
    participant_to_dict,
    resolve_entity,
    sanitize_text,
    topic_to_dict,
)

from .types import DEFAULT_ACCOUNT


class GroupMethodsMixin:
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

