"""Shared pytest fixtures for the Telegram Client API test suite.

Tests run fully offline: no live Telegram account and no network. Telegram
connectivity is exercised through :class:`FakeTelethonClient`, an in-memory
stand-in that satisfies the structural interface
:class:`app.telegram.TelegramClient` without importing Telethon's transport.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app

# A syntactically valid (but entirely fake) credential pair. Not a real
# Telegram app; safe to keep in the test source.
VALID_ENV = {
    "TELEGRAM_APP_ID": "1234567",
    "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
}


class FakeUser:
    """A minimal stand-in for a Telethon ``User`` object (own account)."""

    def __init__(
        self,
        *,
        user_id: int = 42,
        username: str | None = "tester",
        first_name: str | None = "Test",
        last_name: str | None = "User",
        bot: bool = False,
        premium: bool = False,
        phone: str | None = "15555550123",
    ) -> None:
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.last_name = last_name
        self.bot = bot
        self.premium = premium
        # Present on real Telethon users; the adapter must never read or
        # surface it. Kept here so tests can prove it does not leak.
        self.phone = phone


class FakeChat:
    """A minimal stand-in for a Telethon ``Chat``/``Channel`` object."""

    def __init__(
        self,
        *,
        chat_id: int = -100123,
        title: str | None = "Test Group",
        username: str | None = None,
        broadcast: bool = False,
        megagroup: bool = True,
        verified: bool = False,
        participants_count: int | None = 12,
    ) -> None:
        self.id = chat_id
        self.title = title
        self.username = username
        self.broadcast = broadcast
        self.megagroup = megagroup
        self.verified = verified
        self.participants_count = participants_count


class FakeForwardHeader:
    """A minimal stand-in for a Telethon ``MessageFwdHeader``."""

    def __init__(
        self,
        *,
        from_name: str | None = None,
        post_author: str | None = None,
        channel_post: int | None = None,
    ) -> None:
        self.date = None
        self.from_id = None
        self.from_name = from_name
        self.post_author = post_author
        self.channel_post = channel_post


class FakeMessage:
    """A minimal stand-in for a Telethon ``Message`` object."""

    def __init__(
        self,
        *,
        message_id: int = 555,
        message: str | None = "hello",
        out: bool = False,
        sender: FakeUser | None = None,
        media: object | None = None,
        fwd_from: FakeForwardHeader | None = None,
    ) -> None:
        self.id = message_id
        self.message = message
        self.text = message
        self.out = out
        self.date = None
        self.from_id = None
        self.reply_to = None
        self.sender = sender
        self.media = media
        self.fwd_from = fwd_from


class MessageEmpty:
    """A stand-in for Telethon's ``MessageEmpty``.

    Telethon returns a ``MessageEmpty`` instance (NOT ``None``) from
    ``get_messages(ids=...)`` when the requested message was deleted. The class
    name is deliberately exactly ``MessageEmpty`` so the manager's structural
    ``type(...).__name__ == "MessageEmpty"`` check fires against the double the
    same way it does against the real Telethon type. A real ``MessageEmpty``
    carries only ``id`` (and ``peer_id``); it has no text, sender, or media.
    """

    def __init__(self, *, message_id: int = 555) -> None:
        self.id = message_id


# Descriptive alias used by tests so call sites read clearly while the class
# name stays exactly ``MessageEmpty`` for the structural check above.
FakeMessageEmpty = MessageEmpty


class FakeDialog:
    """A minimal stand-in for a Telethon ``Dialog`` object.

    A real ``Dialog`` carries the peer entity on ``.entity``; the chat-listing
    code reads that attribute (and tolerates a bare entity too).
    """

    def __init__(self, entity: object, *, unread_count: int = 0) -> None:
        self.entity = entity
        self.unread_count = unread_count


class FakeCommonChats:
    """A minimal stand-in for a Telethon ``messages.Chats`` response.

    The real ``messages.GetCommonChats`` request resolves to an object that
    carries the result on ``.chats``; the manager reads that attribute.
    """

    def __init__(self, chats: list[object]) -> None:
        self.chats = chats


class FakeTelethonClient:
    """In-memory Telethon client double.

    Records lifecycle calls and lets each test script the connect/auth/get_me
    behavior, including transient failures, without any network access.
    ``get_entity`` resolves against an injected map of references to entities
    so entity-resolution tests stay fully offline.
    """

    def __init__(
        self,
        *,
        authorized: bool = True,
        me: FakeUser | None = None,
        connect_error: BaseException | None = None,
        authorized_error: BaseException | None = None,
        get_me_error: BaseException | None = None,
        entities: dict[object, object] | None = None,
        get_entity_error: BaseException | None = None,
        dialogs: list[object] | None = None,
        messages: list[object] | None = None,
        common_chats: list[object] | None = None,
        get_messages_error: BaseException | None = None,
        iter_dialogs_error: BaseException | None = None,
        read_error: BaseException | None = None,
        common_chats_error: BaseException | None = None,
    ) -> None:
        self._authorized = authorized
        self._me = me if me is not None else FakeUser()
        self._connected = False
        self._connect_error = connect_error
        self._authorized_error = authorized_error
        self._get_me_error = get_me_error
        # ``get_entity`` looks references up here; missing keys raise a
        # Telethon-style ``ValueError`` (which Telethon itself does).
        self._entities = entities or {}
        self._get_entity_error = get_entity_error
        # Chat-discovery / message-read fixtures. ``messages`` is treated as a
        # newest-first list, mirroring how Telethon orders ``get_messages``.
        self._dialogs = dialogs or []
        self._messages = messages or []
        self._common_chats = common_chats or []
        self._get_messages_error = get_messages_error
        self._iter_dialogs_error = iter_dialogs_error
        self._read_error = read_error
        self._common_chats_error = common_chats_error
        # Call counters / argument captures for assertions.
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.get_entity_calls: list[object] = []
        self.get_messages_calls: list[dict[str, object]] = []
        self.read_calls: list[dict[str, object]] = []
        self.request_calls: list[object] = []

    async def connect(self) -> None:
        self.connect_calls += 1
        if self._connect_error is not None:
            raise self._connect_error
        self._connected = True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    async def is_user_authorized(self) -> bool:
        if self._authorized_error is not None:
            raise self._authorized_error
        return self._authorized

    async def get_me(self) -> FakeUser | None:
        if self._get_me_error is not None:
            raise self._get_me_error
        return self._me if self._authorized else None

    async def get_entity(self, ref: object) -> object:
        self.get_entity_calls.append(ref)
        if self._get_entity_error is not None:
            raise self._get_entity_error
        if ref in self._entities:
            return self._entities[ref]
        # Telethon raises a plain ``ValueError`` when it cannot resolve a
        # reference offline; mirror that so the resolver's mapping is exercised.
        raise ValueError("Cannot find any entity corresponding to the reference")

    async def iter_dialogs(self, *, limit: int | None = None):
        """Async-generator stand-in for Telethon's ``iter_dialogs``."""
        if self._iter_dialogs_error is not None:
            raise self._iter_dialogs_error
        count = 0
        for dialog in self._dialogs:
            if limit is not None and count >= limit:
                break
            count += 1
            yield dialog

    async def get_messages(
        self,
        entity: object,
        *,
        limit: int | None = None,
        add_offset: int = 0,
        offset_id: int = 0,
        search: str | None = None,
        ids: object | None = None,
    ) -> object:
        """Stand-in for Telethon's ``get_messages``.

        Mirrors the relevant Telethon behaviors used by the manager: ``ids``
        fetches one message by id (returning ``None`` when absent), ``search``
        filters by substring, ``offset_id`` returns messages strictly older
        than that id, and ``add_offset``/``limit`` page a newest-first list.
        """
        self.get_messages_calls.append(
            {
                "entity": entity,
                "limit": limit,
                "add_offset": add_offset,
                "offset_id": offset_id,
                "search": search,
                "ids": ids,
            }
        )
        if self._get_messages_error is not None:
            raise self._get_messages_error
        if ids is not None:
            match = next(
                (m for m in self._messages if getattr(m, "id", None) == ids),
                None,
            )
            return match
        # Newest-first ordering: the fixture list is taken as already sorted
        # newest-first.
        pool = list(self._messages)
        if search is not None:
            needle = search.lower()
            pool = [
                m
                for m in pool
                if needle in str(getattr(m, "message", "") or "").lower()
            ]
        if offset_id:
            pool = [
                m for m in pool if (getattr(m, "id", 0) or 0) < offset_id
            ]
        if add_offset:
            pool = pool[add_offset:]
        if limit is not None:
            pool = pool[:limit]
        return pool

    async def send_read_acknowledge(
        self, entity: object, *, max_id: int | None = None
    ) -> bool:
        """Stand-in for Telethon's ``send_read_acknowledge``."""
        self.read_calls.append({"entity": entity, "max_id": max_id})
        if self._read_error is not None:
            raise self._read_error
        return True

    async def __call__(self, request: object) -> object:
        """Stand-in for invoking a raw Telethon request (common chats)."""
        self.request_calls.append(request)
        if self._common_chats_error is not None:
            raise self._common_chats_error
        return FakeCommonChats(list(self._common_chats))


@pytest.fixture()
def valid_settings():
    """Settings built from a syntactically valid fake credential pair."""
    return load_settings(env=dict(VALID_ENV))


@pytest.fixture()
def client() -> TestClient:
    """A FastAPI TestClient bound to a freshly built application."""
    return TestClient(create_app())
