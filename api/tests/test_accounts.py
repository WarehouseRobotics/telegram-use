"""Tests for the account lifecycle and identity endpoints.

These exercise ``GET /accounts``, ``GET /accounts/{account}/me``,
``POST /accounts/{account}/connect`` and ``POST /accounts/{account}/disconnect``
through the FastAPI TestClient with a mocked Telethon client manager injected
via ``app.dependency_overrides``. The suite stays fully offline.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.accounts import get_manager
from app.config import load_settings
from app.errors import ErrorCode
from app.main import create_app
from app.telegram import TelegramClientManager
from tests.conftest import FakeTelethonClient, FakeUser, VALID_ENV


def _client_with_manager(manager: TelegramClientManager) -> TestClient:
    """Build a TestClient whose account routes use the given manager."""
    app = create_app()
    app.dependency_overrides[get_manager] = lambda: manager
    return TestClient(app)


def _manager(settings_env=None, **client_kwargs) -> TelegramClientManager:
    """Build a manager whose factory yields a scripted fake client."""
    env = dict(VALID_ENV) if settings_env is None else dict(settings_env)
    settings = load_settings(env=env)

    def factory(_cfg) -> FakeTelethonClient:
        return FakeTelethonClient(**client_kwargs)

    return TelegramClientManager(settings, client_factory=factory)


# --- GET /accounts ----------------------------------------------------------


def test_list_accounts_returns_envelope() -> None:
    client = _client_with_manager(_manager(authorized=True))
    resp = client.get("/accounts")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert isinstance(body["data"], list)
    assert body["data"][0]["account"] == "default"
    assert body["meta"]["count"] == 1


def test_list_accounts_reports_authentication_status() -> None:
    client = _client_with_manager(_manager(authorized=True))
    entry = client.get("/accounts").json()["data"][0]
    # GET /accounts is side-effect-free: it never opens a connection, so before
    # any explicit connect the account reports not-connected / not-authorized
    # even for an authorized session. Config-derived fields are still accurate.
    assert entry["connected"] is False
    assert entry["authorized"] is False
    assert entry["credentials_configured"] is True
    assert entry["session_mode"] == "file"


def test_list_accounts_reflects_existing_connection() -> None:
    """After an explicit connect, the listing reports the live, authorized
    state without itself opening a new connection."""
    manager = _manager(authorized=True)
    client = _client_with_manager(manager)
    # Explicitly connect first; the listing must then reflect that state.
    client.post("/accounts/default/connect")
    entry = client.get("/accounts").json()["data"][0]
    assert entry["connected"] is True
    assert entry["authorized"] is True


def test_list_accounts_does_not_open_a_connection() -> None:
    """Listing accounts must never build or connect a client."""
    built: list[FakeTelethonClient] = []

    def factory(_cfg) -> FakeTelethonClient:
        fake = FakeTelethonClient(authorized=True)
        built.append(fake)
        return fake

    manager = TelegramClientManager(
        load_settings(env=dict(VALID_ENV)), client_factory=factory
    )
    client = _client_with_manager(manager)
    resp = client.get("/accounts")
    assert resp.status_code == 200
    # No client was constructed and no socket opened by the listing.
    assert built == []


def test_list_accounts_safe_before_credentials() -> None:
    """The listing works and reports not-configured before .env is set."""
    client = _client_with_manager(_manager(settings_env={}))
    resp = client.get("/accounts")
    assert resp.status_code == 200
    entry = resp.json()["data"][0]
    assert entry["credentials_configured"] is False
    assert entry["authorized"] is False


def test_list_accounts_string_session_mode() -> None:
    env = dict(VALID_ENV, TELEGRAM_SESSION="fake-string-session-token")
    client = _client_with_manager(_manager(settings_env=env, authorized=True))
    entry = client.get("/accounts").json()["data"][0]
    assert entry["session_mode"] == "string"


# --- GET /accounts/{account}/me --------------------------------------------


def test_get_me_returns_own_user() -> None:
    me = FakeUser(user_id=777, username="owner", first_name="Owner")
    client = _client_with_manager(_manager(authorized=True, me=me))
    resp = client.get("/accounts/default/me")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["id"] == 777
    assert data["username"] == "owner"
    assert data["sanitized"] is True


def test_get_me_auth_required_when_not_logged_in() -> None:
    client = _client_with_manager(_manager(authorized=False))
    resp = client.get("/accounts/default/me")
    assert resp.status_code == 401
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == ErrorCode.telegram_auth_required.value


def test_get_me_unknown_account_returns_404() -> None:
    client = _client_with_manager(_manager(authorized=True))
    resp = client.get("/accounts/nope/me")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == ErrorCode.not_found.value


def test_get_me_never_leaks_phone_number() -> None:
    me = FakeUser(phone="15555550123")
    client = _client_with_manager(_manager(authorized=True, me=me))
    raw = client.get("/accounts/default/me").text
    assert "15555550123" not in raw


# --- POST /accounts/{account}/connect --------------------------------------


def test_connect_returns_connection_state() -> None:
    client = _client_with_manager(_manager(authorized=True))
    resp = client.post("/accounts/default/connect")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["account"] == "default"
    assert data["connected"] is True
    assert data["authorized"] is True
    assert data["session_mode"] == "file"


def test_connect_reports_unauthorized_session() -> None:
    client = _client_with_manager(_manager(authorized=False))
    data = client.post("/accounts/default/connect").json()["data"]
    assert data["connected"] is True
    assert data["authorized"] is False


def test_connect_fails_safely_without_credentials() -> None:
    client = _client_with_manager(_manager(settings_env={}))
    resp = client.post("/accounts/default/connect")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == ErrorCode.credentials_missing.value


def test_connect_maps_transport_failure_to_safe_error() -> None:
    manager = _manager(connect_error=ConnectionError("socket boom"))
    client = _client_with_manager(manager)
    resp = client.post("/accounts/default/connect")
    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == ErrorCode.telegram_error.value
    # Raw transport text must not leak into the response.
    assert "socket boom" not in resp.text


def test_connect_unknown_account_returns_404() -> None:
    client = _client_with_manager(_manager(authorized=True))
    resp = client.post("/accounts/missing/connect")
    assert resp.status_code == 404


# --- POST /accounts/{account}/disconnect -----------------------------------


def test_disconnect_is_idempotent() -> None:
    client = _client_with_manager(_manager(authorized=True))
    # Disconnect with no prior connect must still succeed.
    resp = client.post("/accounts/default/disconnect")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["connected"] is False
    assert data["authorized"] is False


def test_connect_then_disconnect_cycle() -> None:
    manager = _manager(authorized=True)
    client = _client_with_manager(manager)
    assert client.post("/accounts/default/connect").json()["data"]["connected"]
    assert (
        client.post("/accounts/default/disconnect").json()["data"]["connected"]
        is False
    )
    # Reconnect after a disconnect must work.
    assert client.post("/accounts/default/connect").json()["data"]["connected"]


def test_disconnect_unknown_account_returns_404() -> None:
    client = _client_with_manager(_manager(authorized=True))
    resp = client.post("/accounts/missing/disconnect")
    assert resp.status_code == 404


# --- secret safety across the whole surface --------------------------------


def test_account_responses_expose_no_secret_field_names() -> None:
    env = dict(VALID_ENV, TELEGRAM_SESSION="super-secret-session-token")
    client = _client_with_manager(_manager(settings_env=env, authorized=True))
    for path, method in (
        ("/accounts", "get"),
        ("/accounts/default/me", "get"),
        ("/accounts/default/connect", "post"),
        ("/accounts/default/disconnect", "post"),
    ):
        raw = getattr(client, method)(path).text.lower()
        for forbidden in (
            "super-secret-session-token",
            VALID_ENV["TELEGRAM_API_HASH"],
            "api_hash",
            "session_string",
        ):
            assert forbidden.lower() not in raw, f"{forbidden} leaked via {path}"


# --- OpenAPI discoverability -----------------------------------------------


def test_account_routes_in_openapi_with_typed_models() -> None:
    spec = TestClient(create_app()).get("/openapi.json").json()
    paths = spec["paths"]
    for path in (
        "/accounts",
        "/accounts/{account}/me",
        "/accounts/{account}/connect",
        "/accounts/{account}/disconnect",
    ):
        assert path in paths, f"{path} missing from OpenAPI"
    # The account routes advertise the common error responses.
    me_get = paths["/accounts/{account}/me"]["get"]
    for status in ("422", "500", "503"):
        assert status in me_get["responses"]
