"""Tests for environment-derived configuration and its safe summary."""

from __future__ import annotations

from app.config import load_settings

# A syntactically valid (but fake) credential pair. Not a real Telegram app.
_VALID_ENV = {
    "TELEGRAM_APP_ID": "1234567",
    "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
}


def test_missing_credentials_is_safe_not_fatal() -> None:
    """An empty environment yields valid, not-configured settings."""
    settings = load_settings(env={})
    assert settings.is_valid is True
    assert settings.credentials_configured is False
    assert settings.errors == ()


def test_valid_credentials_are_detected() -> None:
    settings = load_settings(env=dict(_VALID_ENV))
    assert settings.is_valid is True
    assert settings.credentials_configured is True
    assert settings.app_id == 1234567


def test_invalid_app_id_produces_clear_error() -> None:
    """A non-numeric TELEGRAM_APP_ID is reported, not crashed on."""
    env = dict(_VALID_ENV, TELEGRAM_APP_ID="not-a-number")
    settings = load_settings(env=env)
    assert settings.is_valid is False
    assert settings.credentials_configured is False
    assert any("TELEGRAM_APP_ID" in e for e in settings.errors)


def test_negative_app_id_is_rejected() -> None:
    env = dict(_VALID_ENV, TELEGRAM_APP_ID="-5")
    settings = load_settings(env=env)
    assert settings.is_valid is False
    assert any("positive" in e for e in settings.errors)


def test_partial_credentials_are_flagged() -> None:
    """Setting only one of id/hash is a configuration mistake."""
    settings = load_settings(env={"TELEGRAM_APP_ID": "1234567"})
    assert settings.is_valid is False
    assert any("TELEGRAM_API_HASH" in e for e in settings.errors)


def test_file_session_mode_is_default() -> None:
    settings = load_settings(env=dict(_VALID_ENV))
    assert settings.session_mode == "file"


def test_string_session_mode_is_detected() -> None:
    env = dict(_VALID_ENV, TELEGRAM_SESSION="some-string-session-token")
    settings = load_settings(env=env)
    assert settings.session_mode == "string"


def test_session_name_path_traversal_is_rejected() -> None:
    env = dict(_VALID_ENV, TELEGRAM_SESSION_NAME="../escape")
    settings = load_settings(env=env)
    assert settings.is_valid is False
    assert settings.session_name == "telegram"  # falls back to a safe default


def test_safe_summary_contains_no_secrets() -> None:
    """The /health summary must never echo the hash or session string."""
    env = dict(
        _VALID_ENV,
        TELEGRAM_SESSION="super-secret-session-token",
        API_KEY="local-secret-api-key",
    )
    settings = load_settings(env=env)
    summary = settings.safe_summary()
    serialized = repr(summary)
    assert _VALID_ENV["TELEGRAM_API_HASH"] not in serialized
    assert "super-secret-session-token" not in serialized
    assert "local-secret-api-key" not in serialized
    assert set(summary.keys()) == {
        "credentials_configured",
        "session_mode",
        "config_valid",
        "config_errors",
    }


def test_api_key_is_optional_and_trimmed() -> None:
    settings = load_settings(env=dict(_VALID_ENV, API_KEY="  local-key  "))
    assert settings.api_key == "local-key"

    blank = load_settings(env=dict(_VALID_ENV, API_KEY="   "))
    assert blank.api_key is None
