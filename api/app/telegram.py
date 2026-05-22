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
from typing import Awaitable, Callable, Protocol

from app.config import Settings, settings as default_settings
from app.errors import (
    ApiError,
    ErrorCode,
    config_invalid_error,
    credentials_missing_error,
)
from app.normalize import (
    chat_to_dict,
    confine_to_data_dir,
    file_error,
    guess_mime_type,
    media_to_dict,
    message_to_dict,
    resolve_entity,
    sanitize_filename,
)
from app.normalize import _safe_int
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
    "manager",
    "sanitize_text",
    "me_to_safe_dict",
]

logger = logging.getLogger("telegram_client_api.telegram")

# v1 single-account label. Kept as a constant so callers and tests share one
# source of truth and multi-account routing can key off it later.
DEFAULT_ACCOUNT = "default"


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

# A factory builds the Telethon ``messages.SendReaction`` request for a
# resolved chat entity, message id, and optional emoji (``None`` clears the
# reaction). The real factory imports Telethon lazily; the offline test suite
# injects a sentinel so reaction tests never need Telethon's request classes.
ReactionRequestFactory = Callable[[object, int, str | None, bool], object]


def _build_common_chats_request(user: object, limit: int) -> object:
    """Construct a real Telethon ``GetCommonChatsRequest``.

    Telethon is imported here, not at module import time, so the module stays
    importable in environments where only the lifecycle logic is exercised.
    ``max_id=0`` requests the first page of common chats.
    """
    from telethon.tl.functions.messages import GetCommonChatsRequest

    return GetCommonChatsRequest(user_id=user, max_id=0, limit=limit)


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
    ) -> None:
        # ``client_factory`` is injectable so the offline test suite can
        # substitute a mock without importing or contacting Telethon.
        # ``common_chats_request`` and ``reaction_request`` are likewise
        # injectable so common-chats and reaction tests need not construct real
        # Telethon request objects.
        self._settings = settings if settings is not None else default_settings
        self._client_factory = client_factory
        self._common_chats_request = common_chats_request
        self._reaction_request = reaction_request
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


# A process-wide manager built from the import-time settings. Endpoints depend
# on this via FastAPI's dependency injection so tests can override it.
manager = TelegramClientManager()
