"""Environment-derived settings for the Telegram Client API.

Configuration is read once at import time. Validation is intentionally
non-fatal at import: a malformed value is recorded as a safe, secret-free
string in ``Settings.errors`` instead of crashing the process, so ``/health``
can still report a safe, actionable status. Endpoints that actually need
Telegram credentials are responsible for refusing to run when configuration
is invalid.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    """Resolved, validated application settings.

    ``errors`` collects human-readable, secret-free descriptions of every
    invalid configuration value found while loading. When non-empty the
    configuration is considered invalid.
    """

    app_id: int | None
    api_hash: str | None
    session_string: str | None
    session_name: str
    data_dir: str
    api_key: str | None
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def session_path(self) -> str:
        """Filesystem path for a file-backed Telethon session."""
        return os.path.join(self.data_dir, self.session_name)

    @property
    def credentials_configured(self) -> bool:
        """True when both API id and hash are present and config is valid."""
        return self.is_valid and bool(self.app_id and self.api_hash)

    @property
    def session_mode(self) -> str:
        """``"string"`` when a StringSession is supplied, else ``"file"``."""
        return "string" if self.session_string else "file"

    @property
    def is_valid(self) -> bool:
        """True when no configuration errors were recorded."""
        return not self.errors

    def safe_summary(self) -> dict[str, object]:
        """Return a secrets-free view of configuration for ``/health``.

        Never includes the API hash, string session, session file path, or
        any other value that could leak credentials.
        """
        return {
            "credentials_configured": self.credentials_configured,
            "session_mode": self.session_mode,
            "config_valid": self.is_valid,
            "config_errors": list(self.errors),
        }


def _parse_app_id(raw: str | None, errors: list[str]) -> int | None:
    """Parse ``TELEGRAM_APP_ID`` into an int, recording a safe error if bad."""
    if raw is None or raw.strip() == "":
        return None
    value = raw.strip()
    try:
        app_id = int(value)
    except ValueError:
        errors.append(
            "TELEGRAM_APP_ID must be an integer "
            "(received a non-numeric value)."
        )
        return None
    if app_id <= 0:
        errors.append("TELEGRAM_APP_ID must be a positive integer.")
        return None
    return app_id


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build :class:`Settings` from a mapping (defaults to ``os.environ``).

    Accepting an explicit mapping keeps the function pure and testable; tests
    pass a dict instead of mutating the process environment.
    """
    source = os.environ if env is None else env
    errors: list[str] = []

    app_id = _parse_app_id(source.get("TELEGRAM_APP_ID"), errors)
    api_hash = (source.get("TELEGRAM_API_HASH") or "").strip() or None
    session_string = (source.get("TELEGRAM_SESSION") or "").strip() or None

    session_name = (source.get("TELEGRAM_SESSION_NAME") or "").strip() or "telegram"
    if "/" in session_name or "\\" in session_name or session_name in (".", ".."):
        errors.append(
            "TELEGRAM_SESSION_NAME must be a plain file name without path "
            "separators."
        )
        session_name = "telegram"

    data_dir = (source.get("DATA_DIR") or "").strip() or "/data"
    api_key = (source.get("API_KEY") or "").strip() or None

    # Partial credentials are a configuration mistake worth flagging, but only
    # when exactly one of the pair is present (both-empty is a valid
    # not-yet-configured state).
    if (app_id is not None) != (api_hash is not None):
        missing = "TELEGRAM_API_HASH" if app_id is not None else "TELEGRAM_APP_ID"
        errors.append(
            f"Incomplete Telegram credentials: {missing} is not set."
        )

    return Settings(
        app_id=app_id,
        api_hash=api_hash,
        session_string=session_string,
        session_name=session_name,
        data_dir=data_dir,
        api_key=api_key,
        errors=tuple(errors),
    )


settings = load_settings()
