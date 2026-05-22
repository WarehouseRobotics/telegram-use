"""Shared pytest fixtures for the Telegram Client API test suite.

Tests run fully offline: no live Telegram account and no network. The
Telethon client is not exercised here; the foundation slice only covers
config, the envelope contract, ``/health``, and OpenAPI.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client() -> TestClient:
    """A FastAPI TestClient bound to a freshly built application."""
    return TestClient(create_app())
