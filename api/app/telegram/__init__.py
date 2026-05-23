"""Telethon client lifecycle management for the Telegram Client API.

This package owns Telegram connectivity. It re-exports the names actually
imported by in-repo callers and tests (``TelegramClientManager``, the
``manager`` singleton, ``DEFAULT_ACCOUNT``, the factory protocols, and the
``sanitize_text`` / ``me_to_safe_dict`` / ``_safe_telegram_error`` aliases
that previously lived on ``app.telegram``) while splitting the implementation
across focused modules. Private internals that were module-level in the old
single-file ``app.telegram`` (``_AccountClient``, ``_RECENT_DIALOG_SCAN_CAP``,
the module-level ``logger``) now live inside their submodules and are no
longer reachable via ``from app.telegram import ...``.
"""

from __future__ import annotations

from app.normalize import map_telegram_error as _safe_telegram_error
from app.normalize import me_to_safe_dict, sanitize_text

from .manager import TelegramClientManager, manager
from .request_builders import (
    _build_admin_request,
    _build_admin_rights,
    _build_banned_rights,
    _build_block_request,
    _build_common_chats_request,
    _build_contact_request,
    _build_dialog_filter,
    _build_get_contacts_request,
    _build_profile_request,
    _build_reaction_request,
    _build_search_contacts_request,
    _build_telethon_client,
    _is_missing_message,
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
)

# Re-exported so existing call sites and tests can keep importing these names
# from ``app.telegram``; normalization implementations live in ``app.normalize``.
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
