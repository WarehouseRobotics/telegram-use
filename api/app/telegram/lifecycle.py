"""Lifecycle and account-status behavior for the Telegram client manager."""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable

from app.config import Settings, settings as default_settings
from app.errors import (
    ApiError,
    ErrorCode,
    config_invalid_error,
    credentials_missing_error,
)
from app.normalize import map_telegram_error as _safe_telegram_error
from app.normalize import me_to_safe_dict

from .request_builders import (
    _build_admin_request,
    _build_block_request,
    _build_common_chats_request,
    _build_contact_request,
    _build_get_contacts_request,
    _build_profile_request,
    _build_reaction_request,
    _build_search_contacts_request,
    _build_telethon_client,
)
from .types import (
    DEFAULT_ACCOUNT,
    AdminRequestFactory,
    BlockRequestFactory,
    ClientFactory,
    CommonChatsRequestFactory,
    ContactRequestFactory,
    GetContactsRequestFactory,
    ProfileRequestFactory,
    ReactionRequestFactory,
    SearchContactsRequestFactory,
    TelegramClient,
    _AccountClient,
)

logger = logging.getLogger("telegram_client_api.telegram")


class TelegramClientLifecycle:
    """Reusable, per-account Telethon client lifecycle base."""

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
