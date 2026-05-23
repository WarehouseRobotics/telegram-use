"""Outgoing Telegram parse-mode validation helpers."""

from __future__ import annotations

# Telegram parse modes Telethon accepts for outgoing message formatting. ``None``
# (the default) sends text verbatim with no entity parsing.
_PARSE_MODES = ("markdown", "md", "html")


def normalize_parse_mode(value: str | None) -> str | None:
    """Normalize and validate ``parse_mode`` against the supported set."""
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized not in _PARSE_MODES:
        raise ValueError("parse_mode must be one of: " + ", ".join(_PARSE_MODES))
    return normalized
