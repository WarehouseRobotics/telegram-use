"""Account lifecycle and identity endpoints for the Telegram Client API.

This router exposes the account-scoped surface defined in
``docs/api-spec.md``:

- ``GET /accounts`` — configured accounts and their authentication status.
- ``GET /accounts/{account}/me`` — the authenticated account's own user.
- ``POST /accounts/{account}/connect`` — connect or reconnect the client.
- ``POST /accounts/{account}/disconnect`` — disconnect the client.

Every handler delegates Telegram connectivity to
:class:`~app.telegram.TelegramClientManager`, which is supplied through the
``get_manager`` dependency so tests can override it with a mocked manager.
Responses use the shared success envelope; failures raise
:class:`~app.errors.ApiError` and are rendered as the error envelope by the
handlers registered in :mod:`app.main`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.models import (
    AccountSummary,
    AccountUser,
    ConnectionState,
    SuccessEnvelope,
    success,
)
from app.telegram import TelegramClientManager
from app.telegram import manager as _default_manager

router = APIRouter(prefix="/accounts", tags=["accounts"])


def get_manager() -> TelegramClientManager:
    """Dependency returning the process-wide Telethon client manager.

    Tests override this with ``app.dependency_overrides`` to inject a manager
    built around a mocked Telethon client, keeping the suite fully offline.
    """
    return _default_manager


@router.get(
    "",
    summary="List configured accounts and authentication status",
    description=(
        "Returns every configured account label with a secrets-free status "
        "summary: session mode, whether credentials are configured, whether "
        "the client is connected, and whether the session is authenticated. "
        "Safe to call before login; never returns session strings, hashes, "
        "or phone numbers."
    ),
    response_model=SuccessEnvelope[list[AccountSummary]],
)
async def list_accounts(
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    summaries = [
        await manager.account_summary(account)
        for account in manager.known_accounts()
    ]
    return success(summaries, meta={"count": len(summaries)})


@router.get(
    "/{account}/me",
    summary="Authenticated account's own Telegram user",
    description=(
        "Returns the signed-in account's own identity: id, username, and "
        "display name with user-controlled text sanitized. The phone number "
        "is never included. Fails with `telegram_auth_required` when the "
        "session is not authenticated. This is the account-lifecycle view of "
        "the signed-in user; for the richer profile surface (including the "
        "bio), use `GET /me` instead."
    ),
    response_model=SuccessEnvelope[AccountUser],
)
async def get_account_me(
    account: str,
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    me = await manager.get_me(account)
    return success(me, account=account)


@router.post(
    "/{account}/connect",
    summary="Connect or reconnect the Telethon client",
    description=(
        "Connects the account's Telethon client, building it on first use. "
        "Reuses an existing connection when already connected. Reports the "
        "resulting connection and authentication state. Does not perform an "
        "interactive login."
    ),
    response_model=SuccessEnvelope[ConnectionState],
)
async def connect_account(
    account: str,
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    await manager.connect(account)
    # The client is connected here, so `is_authorized` reuses the live
    # connection rather than opening a new one. `session_mode` is a pure config
    # property exposed by the manager — no extra lifecycle round-trip needed.
    authorized = await manager.is_authorized(account)
    state = {
        "account": account,
        "connected": manager.is_connected(account),
        "authorized": authorized,
        "session_mode": manager.session_mode(account),
    }
    return success(state, account=account)


@router.post(
    "/{account}/disconnect",
    summary="Disconnect the Telethon client",
    description=(
        "Disconnects the account's Telethon client. Idempotent: disconnecting "
        "an account with no active client succeeds as a no-op."
    ),
    response_model=SuccessEnvelope[ConnectionState],
)
async def disconnect_account(
    account: str,
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    # `disconnect` validates the account label and raises the standard 404 for
    # an unknown account, so no separate lookup is needed. `session_mode` is a
    # pure config property read directly from the manager.
    await manager.disconnect(account)
    state = {
        "account": account,
        "connected": manager.is_connected(account),
        "authorized": False,
        "session_mode": manager.session_mode(account),
    }
    return success(state, account=account)
