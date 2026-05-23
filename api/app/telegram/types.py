"""Shared types and constants for Telegram client management."""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Protocol

from app.config import Settings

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


class _AccountClient:
    """Lazily-created Telethon client plus a lock guarding its lifecycle.

    One instance per configured account. The lock serializes connect/
    disconnect so concurrent requests cannot race the underlying client.
    """

    def __init__(self, account: str) -> None:
        self.account = account
        self.client: TelegramClient | None = None
        self.lock = asyncio.Lock()
