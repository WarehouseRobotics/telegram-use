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
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Protocol

from app.config import Settings, settings as default_settings
from app.errors import (
    ApiError,
    ErrorCode,
    config_invalid_error,
    credentials_missing_error,
)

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


# A factory builds a fresh client for an account from validated settings. The
# real factory imports Telethon lazily; tests pass a stub factory instead.
ClientFactory = Callable[[Settings], TelegramClient]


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


def _safe_telegram_error(exc: BaseException) -> ApiError:
    """Map an arbitrary Telethon/transport exception to a safe ``ApiError``.

    The original exception is never surfaced to the caller because Telethon
    messages can embed phone numbers, session details, or request payloads.
    The exception type name is used to choose a stable code; the human message
    is fixed text. Callers log the original separately if needed.
    """
    name = type(exc).__name__

    # FloodWaitError carries a numeric `.seconds` cooldown — safe to surface.
    if name == "FloodWaitError":
        seconds = getattr(exc, "seconds", None)
        details: dict[str, object] = {}
        # Telethon reports `seconds` as an int, but accept any numeric value so
        # a float cooldown is not silently dropped. `bool` is excluded since it
        # is a numeric subclass but never a meaningful cooldown.
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
            details["retry_after_seconds"] = seconds
        return ApiError(
            ErrorCode.telegram_flood_wait,
            "Telegram rate limit hit. Retry after the cooldown in details.",
            status_code=429,
            details=details,
        )

    # Unauthorized / auth-key problems: the session is not (or no longer) valid.
    if name in {
        "AuthKeyError",
        "AuthKeyUnregisteredError",
        "AuthKeyDuplicatedError",
        "SessionRevokedError",
        "SessionExpiredError",
        "UnauthorizedError",
    }:
        return ApiError(
            ErrorCode.telegram_unauthorized,
            "Telegram rejected the session. Re-authenticate the account.",
            status_code=401,
        )

    # Permission problems on an operation.
    if name in {"ChatAdminRequiredError", "ChatWriteForbiddenError"}:
        return ApiError(
            ErrorCode.telegram_permission_denied,
            "The account lacks permission for this Telegram operation.",
            status_code=403,
        )

    # Unresolvable entity: an unknown username or an invalid peer/username.
    if name in {
        "UsernameNotOccupiedError",
        "UsernameInvalidError",
        "PeerIdInvalidError",
    }:
        return ApiError(
            ErrorCode.telegram_entity_not_found,
            "The requested Telegram entity could not be found.",
            status_code=404,
        )

    # Connection/transport failures — keep generic, no transport detail leaked.
    if isinstance(exc, (ConnectionError, OSError, asyncio.TimeoutError)):
        return ApiError(
            ErrorCode.telegram_error,
            "Could not reach Telegram. The connection failed; try again.",
            status_code=502,
        )

    # Anything else: a generic, non-leaking Telegram error.
    return ApiError(
        ErrorCode.telegram_error,
        "A Telegram operation failed.",
        status_code=502,
    )


def sanitize_text(value: object) -> str | None:
    """Return Telegram user-controlled text in a form safe for an LLM tool.

    Display names, usernames and similar fields are attacker-controlled. This
    neutralizes obvious prompt-injection framing while keeping the content
    readable: control characters are stripped and the value is length-capped.
    The trust boundary is made explicit by the ``sanitized`` flag on the model
    that carries the result.
    """
    if value is None:
        return None
    text = str(value)
    # Drop control characters (including newlines) that could be used to forge
    # tool/assistant turns; keep ordinary printable text.
    cleaned = "".join(ch for ch in text if ch == " " or ch.isprintable())
    cleaned = cleaned.strip()
    if len(cleaned) > 256:
        cleaned = cleaned[:256] + "..."
    return cleaned or None


def me_to_safe_dict(me: object) -> dict[str, object]:
    """Normalize a Telethon ``User`` (own account) into a safe dict.

    Only non-sensitive identity fields are kept. The phone number is
    intentionally never read or returned. Text fields are sanitized.
    """
    user_id = getattr(me, "id", None)
    if not isinstance(user_id, int):
        # A client that reports authorized must yield a real user; treat a
        # malformed object as a Telegram-side failure rather than crashing.
        raise ApiError(
            ErrorCode.telegram_error,
            "Telegram returned an unexpected account object.",
            status_code=502,
        )
    return {
        "id": user_id,
        "username": sanitize_text(getattr(me, "username", None)),
        "first_name": sanitize_text(getattr(me, "first_name", None)),
        "last_name": sanitize_text(getattr(me, "last_name", None)),
        "is_bot": bool(getattr(me, "bot", False)),
        "is_premium": bool(getattr(me, "premium", False)),
        "sanitized": True,
    }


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
    ) -> None:
        # ``client_factory`` is injectable so the offline test suite can
        # substitute a mock without importing or contacting Telethon.
        self._settings = settings if settings is not None else default_settings
        self._client_factory = client_factory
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


# A process-wide manager built from the import-time settings. Endpoints depend
# on this via FastAPI's dependency injection so tests can override it.
manager = TelegramClientManager()
