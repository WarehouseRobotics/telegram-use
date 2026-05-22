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


class FakeTelethonClient:
    """In-memory Telethon client double.

    Records lifecycle calls and lets each test script the connect/auth/get_me
    behavior, including transient failures, without any network access.
    """

    def __init__(
        self,
        *,
        authorized: bool = True,
        me: FakeUser | None = None,
        connect_error: BaseException | None = None,
        authorized_error: BaseException | None = None,
        get_me_error: BaseException | None = None,
    ) -> None:
        self._authorized = authorized
        self._me = me if me is not None else FakeUser()
        self._connected = False
        self._connect_error = connect_error
        self._authorized_error = authorized_error
        self._get_me_error = get_me_error
        # Call counters for lifecycle assertions.
        self.connect_calls = 0
        self.disconnect_calls = 0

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


@pytest.fixture()
def valid_settings():
    """Settings built from a syntactically valid fake credential pair."""
    return load_settings(env=dict(VALID_ENV))


@pytest.fixture()
def client() -> TestClient:
    """A FastAPI TestClient bound to a freshly built application."""
    return TestClient(create_app())
