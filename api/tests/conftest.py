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
        # Call counters for lifecycle assertions.
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.get_entity_calls: list[object] = []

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


@pytest.fixture()
def valid_settings():
    """Settings built from a syntactically valid fake credential pair."""
    return load_settings(env=dict(VALID_ENV))


@pytest.fixture()
def client() -> TestClient:
    """A FastAPI TestClient bound to a freshly built application."""
    return TestClient(create_app())
