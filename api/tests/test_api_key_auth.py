"""Tests for optional local API key protection."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import load_settings
import app.main as main_module


def _client(monkeypatch, *, api_key: str | None = None) -> TestClient:
    env: dict[str, str] = {}
    if api_key is not None:
        env["API_KEY"] = api_key
    monkeypatch.setattr(main_module, "settings", load_settings(env=env))
    return TestClient(main_module.create_app())


def test_api_key_missing_disables_auth(monkeypatch) -> None:
    client = _client(monkeypatch)
    assert client.get("/health").status_code == 200
    assert client.get("/docs").status_code == 200


def test_blank_api_key_disables_auth(monkeypatch) -> None:
    client = _client(monkeypatch, api_key="   ")
    assert client.get("/health").status_code == 200


def test_api_key_required_for_every_surface(monkeypatch) -> None:
    client = _client(monkeypatch, api_key="local-secret")

    paths = ("/health", "/docs", "/openapi.json", "/accounts")
    for path in paths:
        resp = client.get(path)
        assert resp.status_code == 401
        body = resp.json()
        assert body["ok"] is False
        assert body["error"]["code"] == "api_key_required"


def test_api_key_accepts_correct_header(monkeypatch) -> None:
    client = _client(monkeypatch, api_key="local-secret")
    resp = client.get("/health", headers={"X-API-Key": "local-secret"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_api_key_error_does_not_echo_secret_values(monkeypatch) -> None:
    client = _client(monkeypatch, api_key="local-secret")
    resp = client.get("/health", headers={"X-API-Key": "wrong-secret"})
    assert resp.status_code == 401
    assert "local-secret" not in resp.text
    assert "wrong-secret" not in resp.text
