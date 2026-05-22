"""Tests for the /health endpoint contract and secret safety."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health_returns_success_envelope(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["account"] == "default"
    assert "data" in body and "meta" in body


def test_health_data_has_expected_fields(client: TestClient) -> None:
    data = client.get("/health").json()["data"]
    assert data["status"] == "ok"
    assert isinstance(data["credentials_configured"], bool)
    assert data["session_mode"] in ("file", "string")
    assert isinstance(data["config_valid"], bool)
    assert isinstance(data["config_errors"], list)
    assert data["api_version"]


def test_health_exposes_no_secret_field_names(client: TestClient) -> None:
    """The response must not surface secret-bearing keys."""
    body = client.get("/health").text.lower()
    for forbidden in ("api_hash", "api hash", "session_string", "app_id"):
        assert forbidden not in body
