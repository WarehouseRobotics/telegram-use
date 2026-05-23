"""Chat discovery, message, and reaction methods for the manager."""

from __future__ import annotations

from app.errors import ApiError, ErrorCode
from app.normalize import (
    _safe_int,
    chat_to_dict,
    message_to_dict,
    resolve_entity,
    sanitize_text,
)

from .request_builders import _is_missing_message
from .types import DEFAULT_ACCOUNT


class ChatMethodsMixin:
    # --- chat discovery and message reads ----------------------------------
    #
    # Every method below requires an authenticated session (the `require_
    # authorized` gate) and maps any Telethon/transport fault to a safe
    # `ApiError` via `_run_telegram`. They never echo a raw exception, a phone
    # number, or session data. Pagination is page-based: callers pass `limit`
    # and `offset` and the manager fetches one extra item to compute
    # `has_more` without a second round-trip.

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
