"""Shared Telegram normalization, entity resolution, and sanitization.

This module is the single source of truth for turning Telethon objects and
user-controlled references into the safe, JSON-serializable shapes the API
returns. Every later slice (chats, messages, media, contacts, ...) imports
from here so the trust boundary and serialization contract stay consistent.

It provides three groups of helpers:

* **Sanitization** — :func:`sanitize_text` and :func:`sanitize_filename`
  neutralize prompt-injection framing in attacker-controlled text. All
  Telegram user-controlled content (message text, captions, names, titles,
  bios, usernames, filenames, forwarded headers, poll labels) must pass
  through these before reaching a response.
* **Entity resolution** — :func:`parse_entity_ref` classifies a ``chat_ref`` /
  ``user_ref`` string into an :class:`EntityRef` (numeric id, username, invite
  link, phone number, or the ``me`` self-reference), and
  :func:`resolve_entity` resolves it against a Telethon client, mapping every
  failure to a stable, secret-free :class:`~app.errors.ApiError`.
* **Serialization** — :func:`user_to_dict`, :func:`chat_to_dict`,
  :func:`message_to_dict`, :func:`media_to_dict`, and
  :func:`forward_to_dict` normalize Telethon entities into safe dicts with a
  ``sanitized: true`` marker.

Safety contract: this module never returns, logs, or embeds the API hash, a
session string, an authorization code, a password, or a phone number in any
response payload. Phone numbers present on Telethon ``User`` objects are
intentionally never read into a serialized result.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from app.errors import ApiError, ErrorCode

logger = logging.getLogger("telegram_client_api.normalize")

# --- length caps ------------------------------------------------------------
# Short identity fields (usernames, names, titles) get a tight cap; longer
# free-text fields (message bodies, captions, bios) get a roomier one so
# useful content survives while still bounding the payload.
_SHORT_TEXT_CAP = 256
_LONG_TEXT_CAP = 4096
_FILENAME_CAP = 255
_ELLIPSIS = "..."


# ---------------------------------------------------------------------------
# Sanitization
# ---------------------------------------------------------------------------


def _strip_control_chars(text: str, *, keep_newlines: bool) -> str:
    """Remove control characters that could forge tool/assistant turns.

    Ordinary printable text is preserved. When ``keep_newlines`` is set a
    single ``\\n`` is kept (collapsed from any run of vertical whitespace) so
    multi-line message bodies stay readable; otherwise every control character
    including newlines is dropped.
    """
    out: list[str] = []
    for ch in text:
        if ch == " " or ch.isprintable():
            out.append(ch)
        elif keep_newlines and ch in "\r\n":
            out.append("\n")
        # else: drop the control character entirely.
    cleaned = "".join(out)
    if keep_newlines:
        # Collapse runs of newlines so a flood of blank lines cannot be used to
        # visually push framing; keep at most two consecutive newlines.
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        # Trim trailing spaces on each line without touching interior content.
        cleaned = "\n".join(line.rstrip() for line in cleaned.split("\n"))
    return cleaned


def _cap(text: str, limit: int) -> str:
    """Length-cap ``text``, appending an ellipsis when truncated."""
    if len(text) > limit:
        return text[:limit] + _ELLIPSIS
    return text


def sanitize_text(
    value: object,
    *,
    multiline: bool = False,
    limit: int | None = None,
) -> str | None:
    """Return Telegram user-controlled text in a form safe for an LLM tool.

    Names, usernames, titles, message bodies and similar fields are
    attacker-controlled. This neutralizes obvious prompt-injection framing
    while keeping the content readable: control characters are stripped and
    the value is length-capped. The trust boundary is made explicit by the
    ``sanitized`` flag on the model/dict that carries the result.

    By default the value is treated as a short single-line field (newlines
    removed, capped at 256 chars). Pass ``multiline=True`` for free-text
    fields such as message bodies, captions, and bios: newlines are preserved
    but normalized, and the cap is raised to 4096 chars. ``limit`` overrides
    the cap explicitly.

    Returns ``None`` for a ``None`` input or for text that is empty after
    cleaning, so callers can keep a clear ``null`` for unset fields.
    """
    if value is None:
        return None
    text = str(value)
    cleaned = _strip_control_chars(text, keep_newlines=multiline)
    cleaned = cleaned.strip()
    cap = limit if limit is not None else (_LONG_TEXT_CAP if multiline else _SHORT_TEXT_CAP)
    cleaned = _cap(cleaned, cap)
    return cleaned or None


def sanitize_filename(value: object) -> str | None:
    """Return a Telegram-supplied filename in a safe, path-free form.

    Document filenames are attacker-controlled and may contain path
    separators, parent-directory components, control characters, or
    prompt-injection framing. This reduces the value to a bare basename:
    directory components and ``..`` are stripped, control characters are
    removed, and the result is length-capped. It never produces an absolute
    path or a path that escapes a directory. Returns ``None`` when nothing
    safe remains (callers should fall back to a generated name).
    """
    if value is None:
        return None
    text = str(value)
    # Take the basename: drop everything up to the last separator of either
    # platform so a Windows-style path cannot smuggle directories through.
    base = re.split(r"[\\/]", text)[-1]
    base = _strip_control_chars(base, keep_newlines=False).strip()
    # Reject pure-traversal / empty names outright.
    if base in ("", ".", ".."):
        return None
    base = _cap(base, _FILENAME_CAP)
    return base or None


# ---------------------------------------------------------------------------
# Local file-path handling for the media surface
# ---------------------------------------------------------------------------
#
# Media upload/download deal with the host filesystem. To keep file IO
# contained, every caller-supplied path is resolved and confined inside the
# API's data directory (``/data`` in the container). A path that escapes the
# data directory — via an absolute path elsewhere or ``..`` traversal — is
# rejected with a structured, secret-free error instead of being followed.


def file_error(message: str, *, status_code: int = 400) -> ApiError:
    """Build a structured, secret-free error for a local-file problem.

    Used by the media endpoints for missing files, paths that escape the data
    directory, unwritable destinations, and similar filesystem faults. The
    code is ``validation_error`` so the CLI wrapper maps it to its dedicated
    file-error exit code; the message is fixed, agent-safe text and never
    echoes an absolute host path.
    """
    return ApiError(
        ErrorCode.validation_error,
        message,
        status_code=status_code,
    )


def confine_to_data_dir(
    raw_path: object, data_dir: str, *, subdir: str | None = None
) -> str:
    """Resolve ``raw_path`` to an absolute path confined inside ``data_dir``.

    The caller-supplied path is interpreted relative to ``data_dir`` (or to
    ``data_dir/subdir`` when ``subdir`` is given) and normalized. An absolute
    path is also accepted, but only when it still lands inside ``data_dir``
    after normalization. Any path that — through ``..`` components or an
    absolute prefix — would escape the data directory is rejected with a
    :func:`file_error`. The returned path is absolute and guaranteed to be
    ``data_dir`` itself or a descendant of it.

    An empty ``raw_path`` resolves to the confinement root itself (``data_dir``
    or ``data_dir/subdir``), so callers can use this helper to obtain the
    confined root directory as well as a confined file path.

    This performs no filesystem access beyond ``realpath``/``abspath``; it is
    purely a path-confinement gate. The raw path is never echoed back because
    it is caller-controlled and could be misleading.
    """
    base = os.path.realpath(os.path.abspath(data_dir))
    root = base if subdir is None else os.path.join(base, subdir)
    text = "" if raw_path is None else str(raw_path).strip()
    # An absolute path is resolved as given; a relative path is joined onto the
    # confinement root. ``realpath`` collapses ``..`` and symlinks so the
    # containment check below cannot be fooled by traversal components.
    candidate = text if os.path.isabs(text) else os.path.join(root, text)
    resolved = os.path.realpath(os.path.abspath(candidate))
    # Containment: the resolved path must be ``base`` itself or sit beneath it.
    # ``commonpath`` raises ``ValueError`` for paths on different drives; treat
    # that as an escape too.
    try:
        within = os.path.commonpath([base, resolved]) == base
    except ValueError:
        within = False
    if not within:
        raise file_error(
            "The file path must stay inside the API data directory."
        )
    return resolved


def guess_mime_type(filename: object) -> str | None:
    """Best-effort MIME type for a filename, or ``None`` when unknown.

    Uses only the filename extension via :mod:`mimetypes`; the file contents
    are never read. Returns ``None`` rather than a guessed default so callers
    can keep an explicit ``null``.
    """
    if filename is None:
        return None
    guessed, _ = mimetypes.guess_type(str(filename))
    return guessed


# ---------------------------------------------------------------------------
# Entity reference parsing and resolution
# ---------------------------------------------------------------------------


class EntityRefKind(str, Enum):
    """Classification of a user-supplied ``chat_ref`` / ``user_ref`` token."""

    id = "id"
    username = "username"
    invite_link = "invite_link"
    phone = "phone"
    me = "me"


@dataclass(frozen=True)
class EntityRef:
    """A parsed, classified reference to a Telegram entity.

    ``kind`` records how the raw token was interpreted; ``value`` is the
    normalized form to hand to Telethon. For ``id`` the value is a string of
    the integer; for ``username`` it is the bare username without ``@``; for
    ``invite_link`` it is the full ``t.me`` URL; for ``phone`` it is the
    digits with a leading ``+``; for ``me`` the value is ``"me"``.
    """

    kind: EntityRefKind
    value: str
    raw: str

    @property
    def as_int(self) -> int | None:
        """Return the numeric id when ``kind`` is :attr:`EntityRefKind.id`."""
        if self.kind is EntityRefKind.id:
            try:
                return int(self.value)
            except ValueError:  # pragma: no cover - value is validated on parse
                return None
        return None


# A username: 5-32 chars, letters/digits/underscore, must start with a letter.
# Telegram's own rule; applied after stripping a leading ``@``.
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")

# An invite-link / public-link host. ``t.me`` and the legacy ``telegram.me``
# / ``telegram.dog`` hosts, with or without a scheme and ``www.`` prefix.
_TME_HOST_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t(?:elegram)?\.me|telegram\.dog)/(.+)$",
    re.IGNORECASE,
)

# A phone number: optional leading ``+``, then 7-15 digits (E.164 bound).
_PHONE_RE = re.compile(r"^\+?\d{7,15}$")


def parse_entity_ref(raw: object) -> EntityRef:
    """Classify a raw ``chat_ref`` / ``user_ref`` token into an :class:`EntityRef`.

    Recognizes, in order:

    * the literal ``me`` / ``self`` self-reference;
    * a numeric id (optionally negative, for channels/supergroups);
    * a ``t.me`` invite link (``+hash`` / ``joinchat/hash``) or public link;
    * an ``@username`` or bare username;
    * a phone number.

    Raises :class:`~app.errors.ApiError` (``validation_error``, 400) when the
    token is empty or matches none of the supported forms. The raw token is
    not echoed in the error message because a phone number could appear there.
    """
    if raw is None:
        raise ApiError(
            ErrorCode.validation_error,
            "An entity reference is required.",
            status_code=400,
        )
    token = str(raw).strip()
    if not token:
        raise ApiError(
            ErrorCode.validation_error,
            "An entity reference must not be empty.",
            status_code=400,
        )

    lowered = token.lower()
    if lowered in ("me", "self"):
        return EntityRef(EntityRefKind.me, "me", token)

    # Numeric id (channels/supergroups can be negative).
    if re.fullmatch(r"-?\d+", token):
        return EntityRef(EntityRefKind.id, token, token)

    # t.me / telegram.me link. Distinguish a private invite link (``+hash`` or
    # ``joinchat/hash``) from a plain public-username link.
    host_match = _TME_HOST_RE.match(token)
    if host_match:
        path = host_match.group(1).strip().strip("/")
        if not path:
            raise ApiError(
                ErrorCode.validation_error,
                "The Telegram link is missing a username or invite hash.",
                status_code=400,
            )
        if path.startswith("+") or path.lower().startswith("joinchat/"):
            return EntityRef(EntityRefKind.invite_link, token, token)
        # A public link like ``t.me/username`` — resolve as the username so
        # callers get the same behavior as passing ``@username`` directly.
        candidate = path.split("/", 1)[0]
        if _USERNAME_RE.match(candidate):
            return EntityRef(EntityRefKind.username, candidate, token)
        # Anything else under a t.me host (deep links, ``t.me/+...`` handled
        # above) is treated as an invite link and left for Telethon to resolve.
        return EntityRef(EntityRefKind.invite_link, token, token)

    # A bare ``+hash`` private invite hash without the host. Require the token
    # to look hash-like (``+`` followed by URL-safe chars) and to contain at
    # least one non-digit, so a digits-only ``+`` token that failed the phone
    # regex (e.g. too long) is rejected rather than treated as an invite link.
    if (
        token.startswith("+")
        and not _PHONE_RE.match(token)
        and re.fullmatch(r"\+[A-Za-z0-9_-]+", token)
        and not token[1:].isdigit()
    ):
        return EntityRef(EntityRefKind.invite_link, token, token)

    # Username with or without a leading ``@``.
    username = token[1:] if token.startswith("@") else token
    if _USERNAME_RE.match(username):
        return EntityRef(EntityRefKind.username, username, token)

    # Phone number (E.164-ish). Normalize to a leading ``+``.
    if _PHONE_RE.match(token):
        digits = token.lstrip("+")
        return EntityRef(EntityRefKind.phone, "+" + digits, token)

    raise ApiError(
        ErrorCode.validation_error,
        "Unrecognized Telegram entity reference. Use a numeric id, an "
        "@username, a t.me link, or a phone number.",
        status_code=400,
    )


class _EntityResolver(Protocol):
    """Structural interface for the bit of a Telethon client we resolve with.

    Declared as a ``Protocol`` so the offline test suite can supply a stub
    without importing Telethon. The real ``telethon.TelegramClient`` satisfies
    it via its ``get_entity`` coroutine.
    """

    async def get_entity(self, ref: object) -> object: ...


async def resolve_entity(client: _EntityResolver, raw: object) -> object:
    """Resolve a raw ``chat_ref`` / ``user_ref`` to a Telethon entity.

    The token is first classified with :func:`parse_entity_ref` (raising
    ``validation_error`` for an unparseable token), then handed to the
    client's ``get_entity``. Telethon raises for unknown usernames, invalid
    peers, and dead invite links; every such failure is mapped to a stable,
    secret-free :class:`~app.errors.ApiError` — a ``telegram_entity_not_found``
    (404) for resolution failures, other Telegram faults via
    :func:`map_telegram_error`. The raw reference is never echoed back.

    ``get_entity`` is called with the *normalized* value: an ``int`` for a
    numeric id (so Telethon treats it as a peer id, not a string), and the
    cleaned string otherwise.
    """
    ref = parse_entity_ref(raw)
    lookup: object = ref.as_int if ref.kind is EntityRefKind.id else ref.value
    try:
        entity = await client.get_entity(lookup)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - mapped to a safe error below
        logger.info("Entity resolution failed for a %s reference", ref.kind.value)
        name = type(exc).__name__
        if name in {
            "UsernameNotOccupiedError",
            "UsernameInvalidError",
            "PeerIdInvalidError",
            "ChannelPrivateError",
            "InviteHashInvalidError",
            "InviteHashExpiredError",
            "InviteHashEmptyError",
            "ValueError",
            "TypeError",
        }:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram entity could not be found.",
                status_code=404,
                details={"ref_kind": ref.kind.value},
            ) from None
        raise map_telegram_error(exc) from None
    if entity is None:
        raise ApiError(
            ErrorCode.telegram_entity_not_found,
            "The requested Telegram entity could not be found.",
            status_code=404,
            details={"ref_kind": ref.kind.value},
        )
    return entity


# ---------------------------------------------------------------------------
# Telethon exception mapping
# ---------------------------------------------------------------------------


def map_telegram_error(exc: BaseException) -> ApiError:
    """Map an arbitrary Telethon/transport exception to a safe :class:`ApiError`.

    The original exception is never surfaced to the caller because Telethon
    messages can embed phone numbers, session details, or request payloads.
    The exception *type name* selects a stable code; the human message is
    fixed text. Callers log the original exception separately if needed.

    This is the shared implementation; ``app.telegram._safe_telegram_error``
    is kept as a thin alias so existing call sites and tests are unaffected.
    """
    name = type(exc).__name__

    # FloodWaitError carries a numeric `.seconds` cooldown — safe to surface.
    if name == "FloodWaitError":
        seconds = getattr(exc, "seconds", None)
        details: dict[str, object] = {}
        # Accept any numeric cooldown so a float value is not silently dropped.
        # `bool` is excluded since it is a numeric subclass but never a real
        # cooldown.
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
            details["retry_after_seconds"] = seconds
        return ApiError(
            ErrorCode.telegram_flood_wait,
            "Telegram rate limit hit. Retry after the cooldown in details.",
            status_code=429,
            details=details,
        )

    # Unauthorized / auth-key problems: the session is not (or no longer) valid.
    if name in {
        "AuthKeyError",
        "AuthKeyUnregisteredError",
        "AuthKeyDuplicatedError",
        "SessionRevokedError",
        "SessionExpiredError",
        "UnauthorizedError",
    }:
        return ApiError(
            ErrorCode.telegram_unauthorized,
            "Telegram rejected the session. Re-authenticate the account.",
            status_code=401,
        )

    # Permission problems on an operation.
    if name in {
        "ChatAdminRequiredError",
        "ChatWriteForbiddenError",
        "UserPrivacyRestrictedError",
        "ChatForbiddenError",
        "MessageAuthorRequiredError",
    }:
        return ApiError(
            ErrorCode.telegram_permission_denied,
            "The account lacks permission for this Telegram operation.",
            status_code=403,
        )

    # Unresolvable entity: an unknown username, invalid peer, or dead invite.
    if name in {
        "UsernameNotOccupiedError",
        "UsernameInvalidError",
        "PeerIdInvalidError",
        "ChannelPrivateError",
        "InviteHashInvalidError",
        "InviteHashExpiredError",
        "InviteHashEmptyError",
        "MessageIdInvalidError",
        "MsgIdInvalidError",
    }:
        return ApiError(
            ErrorCode.telegram_entity_not_found,
            "The requested Telegram entity could not be found.",
            status_code=404,
        )

    # Connection/transport failures — keep generic, no transport detail leaked.
    if isinstance(exc, (ConnectionError, OSError, asyncio.TimeoutError)):
        return ApiError(
            ErrorCode.telegram_error,
            "Could not reach Telegram. The connection failed; try again.",
            status_code=502,
        )

    # Anything else: a generic, non-leaking Telegram error.
    return ApiError(
        ErrorCode.telegram_error,
        "A Telegram operation failed.",
        status_code=502,
    )


# ---------------------------------------------------------------------------
# Entity serialization
# ---------------------------------------------------------------------------


def _safe_int(value: object) -> int | None:
    """Return ``value`` only when it is a real ``int`` (excluding ``bool``)."""
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _isoformat(value: object) -> str | None:
    """Render a datetime-like value as an ISO 8601 string, else ``None``.

    Telethon dates are ``datetime`` objects; anything else (or ``None``) is
    dropped rather than guessed at.
    """
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return str(iso())
        except Exception:  # noqa: BLE001 - never let a bad date break a payload
            return None
    return None


def _display_name(entity: object) -> str | None:
    """Build a sanitized display name from first/last name or a chat title."""
    title = getattr(entity, "title", None)
    if title is not None:
        return sanitize_text(title)
    first = sanitize_text(getattr(entity, "first_name", None))
    last = sanitize_text(getattr(entity, "last_name", None))
    parts = [p for p in (first, last) if p]
    return " ".join(parts) if parts else None


def user_to_dict(user: object) -> dict[str, object] | None:
    """Normalize a Telethon ``User`` into a safe, JSON-serializable dict.

    Only non-sensitive identity fields are kept. The phone number is
    intentionally never read or returned, even when present on the object.
    All user-controlled text (username, names, bio) is sanitized and the
    result carries ``sanitized: true`` to mark the trust boundary.

    Returns ``None`` when ``user`` is ``None`` so callers can serialize an
    absent sender/forward origin without a branch.
    """
    if user is None:
        return None
    user_id = _safe_int(getattr(user, "id", None))
    return {
        "type": "user",
        "id": user_id,
        "username": sanitize_text(getattr(user, "username", None)),
        "first_name": sanitize_text(getattr(user, "first_name", None)),
        "last_name": sanitize_text(getattr(user, "last_name", None)),
        "display_name": _display_name(user),
        # ``about``/bio is only present on a full-user fetch; sanitize as
        # free text when Telethon attached it.
        "bio": sanitize_text(getattr(user, "about", None), multiline=True),
        "is_bot": bool(getattr(user, "bot", False)),
        "is_premium": bool(getattr(user, "premium", False)),
        "is_verified": bool(getattr(user, "verified", False)),
        "is_self": bool(getattr(user, "is_self", False)),
        "sanitized": True,
    }


def looks_like_user(entity: object) -> bool:
    """Return whether a chat-like object is really a Telethon ``User``.

    A ``User`` carries a ``first_name`` (or, for bots, a ``bot`` flag) and
    never a ``title``; a ``Chat``/``Channel`` is the inverse. Distinguishing
    by these fields rather than the concrete class keeps the offline test
    doubles working and tolerates partial objects.

    Known limitation: a minimal "contactless" user — e.g. a deleted account
    with ``first_name=None`` and no ``bot`` flag — has neither a user field
    nor a title, so it is reported as *not* a user (false negative). This is
    acceptable for v1: such users carry no usable contact/chat data anyway.
    """
    has_user_field = (
        getattr(entity, "first_name", None) is not None
        or getattr(entity, "bot", None) is not None
    )
    has_no_title = getattr(entity, "title", None) is None
    return has_user_field and has_no_title


# Backwards-compatible private alias. ``looks_like_user`` is the public name
# (it is used cross-module by ``app.telegram``); the underscore form is kept
# so existing in-module references keep working.
_looks_like_user = looks_like_user


def chat_to_dict(chat: object) -> dict[str, object] | None:
    """Normalize a Telethon chat/channel entity into a safe dict.

    Handles ``Chat``, ``Channel``, and chat-like objects. The title and
    username are sanitized; structural flags (broadcast/megagroup, member
    count when known) are passed through. Returns ``None`` for a ``None``
    input. A ``User`` passed here is delegated to :func:`user_to_dict` so a
    private "chat" with a user serializes consistently.
    """
    if chat is None:
        return None
    # A private dialog's "chat" is the peer user; serialize it as a user.
    if _looks_like_user(chat):
        return user_to_dict(chat)

    is_channel = bool(getattr(chat, "broadcast", False))
    is_megagroup = bool(getattr(chat, "megagroup", False))
    if is_channel:
        chat_type = "channel"
    elif is_megagroup:
        chat_type = "supergroup"
    else:
        chat_type = "group"
    return {
        "type": chat_type,
        "id": _safe_int(getattr(chat, "id", None)),
        "title": sanitize_text(getattr(chat, "title", None)),
        "username": sanitize_text(getattr(chat, "username", None)),
        "is_broadcast": is_channel,
        "is_megagroup": is_megagroup,
        "is_verified": bool(getattr(chat, "verified", False)),
        "participants_count": _safe_int(
            getattr(chat, "participants_count", None)
        ),
        "sanitized": True,
    }


def media_to_dict(media: object) -> dict[str, object] | None:
    """Normalize a Telethon message-media object into a safe metadata dict.

    Returns type, MIME type, size, and a sanitized filename where available.
    The filename is reduced to a path-free basename via
    :func:`sanitize_filename` so a hostile document name cannot smuggle a
    path. Returns ``None`` when there is no media.
    """
    if media is None:
        return None
    document = getattr(media, "document", None)
    photo = getattr(media, "photo", None)

    if document is not None:
        filename: str | None = None
        for attr in getattr(document, "attributes", None) or []:
            name = getattr(attr, "file_name", None)
            if name:
                filename = sanitize_filename(name)
                break
        return {
            "kind": "document",
            "mime_type": sanitize_text(getattr(document, "mime_type", None)),
            "size": _safe_int(getattr(document, "size", None)),
            "filename": filename,
            "sanitized": True,
        }
    if photo is not None:
        return {
            "kind": "photo",
            # Telegram always stores photos as JPEG, so the MIME type is a
            # safe constant; a ``Photo`` object carries no ``mime_type`` field.
            "mime_type": "image/jpeg",
            "size": None,
            "filename": None,
            "sanitized": True,
        }
    # An unknown media subclass — report its type name only, never its content.
    return {
        "kind": "other",
        "mime_type": None,
        "size": None,
        "filename": None,
        "sanitized": True,
    }


def forward_to_dict(fwd: object) -> dict[str, object] | None:
    """Normalize a Telethon ``MessageFwdHeader`` into a safe dict.

    Forwarded headers carry attacker-controlled text — the original sender's
    name and, for forwards from a channel, a post author string — so every
    text field is sanitized. Returns ``None`` when the message was not
    forwarded.
    """
    if fwd is None:
        return None
    return {
        "date": _isoformat(getattr(fwd, "date", None)),
        "from_id": _safe_int(
            getattr(getattr(fwd, "from_id", None), "user_id", None)
        ),
        # ``from_name`` is set when the original sender hides their account;
        # it is free, attacker-controlled text.
        "from_name": sanitize_text(getattr(fwd, "from_name", None)),
        "post_author": sanitize_text(getattr(fwd, "post_author", None)),
        "channel_post": _safe_int(getattr(fwd, "channel_post", None)),
        "sanitized": True,
    }


def reaction_to_dict(reaction: object) -> dict[str, object]:
    """Normalize a Telethon ``Reaction`` without exposing actor identity."""
    emoji = sanitize_text(getattr(reaction, "emoticon", None))
    if emoji is not None:
        return {"type": "emoji", "emoji": emoji}

    custom_emoji_id = _safe_int(getattr(reaction, "document_id", None))
    if custom_emoji_id is not None:
        return {
            "type": "custom_emoji",
            "custom_emoji_id": custom_emoji_id,
        }

    if type(reaction).__name__ == "ReactionPaid":
        return {"type": "paid"}

    return {"type": "unknown"}


def reaction_count_to_dict(item: object) -> dict[str, object] | None:
    """Normalize one aggregate ``ReactionCount`` entry."""
    count = _safe_int(getattr(item, "count", None))
    if count is None or count < 0:
        return None
    result = reaction_to_dict(getattr(item, "reaction", None))
    result["count"] = count
    return result


def reactions_to_dict(reactions: object) -> dict[str, object] | None:
    """Normalize aggregate message reaction counts, omitting reactor lists."""
    if reactions is None:
        return None
    counts = [
        item
        for item in (
            reaction_count_to_dict(raw)
            for raw in getattr(reactions, "results", None) or []
        )
        if item is not None
    ]
    return {
        "counts": counts,
        "total_count": sum(item["count"] for item in counts),
        "sanitized": True,
    }


def message_to_dict(message: object) -> dict[str, object] | None:
    """Normalize a Telethon ``Message`` into a safe, JSON-serializable dict.

    All user-controlled text — the message body and any media caption — is
    sanitized as multi-line free text. Attached media is summarized via
    :func:`media_to_dict` and forwarded metadata via :func:`forward_to_dict`,
    both of which sanitize their own text. The result carries
    ``sanitized: true``. Returns ``None`` for a ``None`` input.

    The ``text`` field reflects whatever Telethon exposes as ``.message`` /
    ``.text``; for a media message that is the caption. Both are run through
    the same sanitizer so there is no unsanitized caption path.
    """
    if message is None:
        return None
    media = getattr(message, "media", None)
    raw_text = getattr(message, "message", None)
    if raw_text is None:
        raw_text = getattr(message, "text", None)
    sender = getattr(message, "sender", None)
    return {
        "id": _safe_int(getattr(message, "id", None)),
        "date": _isoformat(getattr(message, "date", None)),
        "text": sanitize_text(raw_text, multiline=True),
        "out": bool(getattr(message, "out", False)),
        "from_id": _safe_int(
            getattr(getattr(message, "from_id", None), "user_id", None)
        ),
        "sender": user_to_dict(sender) if sender is not None else None,
        "reply_to_message_id": _safe_int(
            getattr(getattr(message, "reply_to", None), "reply_to_msg_id", None)
        ),
        "media": media_to_dict(media),
        "forward": forward_to_dict(getattr(message, "fwd_from", None)),
        "reactions": reactions_to_dict(getattr(message, "reactions", None)),
        "sanitized": True,
    }


# ---------------------------------------------------------------------------
# Group / channel administration serialization
# ---------------------------------------------------------------------------
#
# The administration surface adds three more serializers: one for a chat
# participant (a member with a role), one for a forum topic, and one for an
# invite link. They follow the same contract as the serializers above —
# user-controlled text is sanitized, the result carries ``sanitized: true``,
# and a ``None`` input yields ``None`` so callers can serialize an absent value
# without a branch.


def participant_role(participant: object) -> str:
    """Classify a Telethon channel/chat participant into a stable role string.

    Telethon exposes several ``ChannelParticipant*`` / ``ChatParticipant*``
    subclasses. Rather than importing each type, the role is derived
    structurally from the class name so the offline test doubles work the same
    way: a creator, an admin, a banned user, a restricted user, or a plain
    member. An unrecognized shape falls back to ``member``.
    """
    name = type(participant).__name__
    lowered = name.lower()
    if "creator" in lowered:
        return "creator"
    if "admin" in lowered:
        return "admin"
    if "banned" in lowered:
        # A ``ChannelParticipantBanned`` whose banned rights only restrict
        # (``view_messages`` still allowed) is a restricted member; one that
        # also bars viewing is a full ban.
        rights = getattr(participant, "banned_rights", None)
        if rights is not None and not getattr(rights, "view_messages", False):
            return "restricted"
        return "banned"
    return "member"


def participant_to_dict(
    participant: object, user: object = None
) -> dict[str, object] | None:
    """Normalize a Telethon participant (and its user) into a safe dict.

    ``participant`` is a ``ChannelParticipant*`` / ``ChatParticipant*`` object
    carrying the role; ``user`` is the matching ``User`` entity. When ``user``
    is omitted the helper tolerates being handed a bare ``User`` as
    ``participant`` (Telethon's high-level ``get_participants`` yields ``User``
    objects with a ``.participant`` attribute), reading the role off
    ``participant.participant`` and the identity off the user itself.

    Returns ``None`` when no user identity can be resolved so callers can drop
    an unusable entry.
    """
    if participant is None:
        return None
    # ``get_participants`` yields ``User`` objects that carry the underlying
    # ``ChannelParticipant`` on ``.participant``; a raw ``GetParticipants``
    # response pairs a separate participant object with a user. Support both.
    role_source = getattr(participant, "participant", None) or participant
    user_source = user if user is not None else participant
    serialized_user = user_to_dict(user_source)
    if serialized_user is None:
        return None
    return {
        "user": serialized_user,
        "role": participant_role(role_source),
        "sanitized": True,
    }


def topic_to_dict(topic: object) -> dict[str, object] | None:
    """Normalize a Telethon ``ForumTopic`` into a safe dict.

    The topic title is attacker-controlled, so it is sanitized as a short
    identity field. Structural flags (``closed``, ``hidden``) are passed
    through. Returns ``None`` for a ``None`` input.
    """
    if topic is None:
        return None
    return {
        "id": _safe_int(getattr(topic, "id", None)),
        "title": sanitize_text(getattr(topic, "title", None)),
        "closed": bool(getattr(topic, "closed", False)),
        "hidden": bool(getattr(topic, "hidden", False)),
        "icon_color": _safe_int(getattr(topic, "icon_color", None)),
        "top_message": _safe_int(getattr(topic, "top_message", None)),
        "sanitized": True,
    }


def invite_link_to_dict(invite: object) -> dict[str, object] | None:
    """Normalize a Telethon ``ExportedChatInvite`` into a safe dict.

    Telethon's ``ExportChatInvite`` resolves to a ``ChatInviteExported`` object
    carrying the link on ``.link``; the listing request resolves to a
    ``messages.ExportedChatInvites`` carrying ``.invites``. The optional admin
    label (``title``) is attacker-controlled and sanitized. Returns ``None``
    for a ``None`` input, or when the object carries no link string.
    """
    if invite is None:
        return None
    link = getattr(invite, "link", None)
    if not isinstance(link, str) or not link:
        return None
    return {
        "link": link,
        "revoked": bool(getattr(invite, "revoked", False)),
        "permanent": bool(getattr(invite, "permanent", False)),
        "usage_limit": _safe_int(getattr(invite, "usage_limit", None)),
        "usage": _safe_int(getattr(invite, "usage", None)),
        "expire_date": _isoformat(getattr(invite, "expire_date", None)),
        "title": sanitize_text(getattr(invite, "title", None)),
        "sanitized": True,
    }


def me_to_safe_dict(
    me: object, *, about: object = None
) -> dict[str, object]:
    """Normalize a Telethon ``User`` (the own account) into a safe dict.

    Unlike :func:`user_to_dict`, the own account must always exist when a
    session reports authorized, so a malformed object is treated as a
    Telegram-side failure (``telegram_error``) rather than yielding ``None``.
    The returned shape matches the :class:`~app.models.AccountUser` model.
    The phone number is intentionally never read or returned.

    ``about``/bio is never present on the ``User`` object ``get_me`` returns;
    it lives only on the full-user record (``users.GetFullUser``). The caller
    that has fetched the full user passes the bio explicitly via the ``about``
    keyword; when given it is sanitized as free text and added under ``bio``.
    When ``about`` is omitted — e.g. the account-lifecycle ``/accounts/.../me``
    surface, which does not fetch the full user — the ``bio`` field is simply
    absent.
    """
    user_id = _safe_int(getattr(me, "id", None))
    if user_id is None:
        raise ApiError(
            ErrorCode.telegram_error,
            "Telegram returned an unexpected account object.",
            status_code=502,
        )
    result: dict[str, object] = {
        "id": user_id,
        "username": sanitize_text(getattr(me, "username", None)),
        "first_name": sanitize_text(getattr(me, "first_name", None)),
        "last_name": sanitize_text(getattr(me, "last_name", None)),
        "is_bot": bool(getattr(me, "bot", False)),
        "is_premium": bool(getattr(me, "premium", False)),
        "sanitized": True,
    }
    if about is not None:
        result["bio"] = sanitize_text(about, multiline=True)
    return result


# ---------------------------------------------------------------------------
# Profile, folder, and draft serialization
# ---------------------------------------------------------------------------
#
# These cover the profile/folders/drafts surface. A dialog folder (Telegram
# "dialog filter") and a message draft both carry user-controlled text — the
# folder title and the draft body — so it is sanitized here, and each result
# carries the ``sanitized: true`` marker like every other serializer. A
# ``None`` input yields ``None`` so callers can drop an unusable entry.


def folder_title_text(title: object) -> str | None:
    """Extract a folder's title from either a plain string or ``TextWithEntities``.

    Newer Telethon versions model a ``DialogFilter.title`` as a
    ``TextWithEntities`` object carrying the string on ``.text``; older ones
    use a bare string. Both are handled, and the result is sanitized as a
    short identity field.

    Public because :mod:`app.telegram` reuses it when carrying an unchanged
    folder title forward on an update.
    """
    if title is None:
        return None
    # ``TextWithEntities`` carries the string on ``.text``; a bare string has
    # no such attribute and is used directly.
    text = getattr(title, "text", title)
    return sanitize_text(text)


def folder_to_dict(folder: object) -> dict[str, object] | None:
    """Normalize a Telethon ``DialogFilter`` into a safe dict.

    Telethon's ``messages.GetDialogFilters`` resolves to a
    ``messages.DialogFilters`` carrying a ``.filters`` list of
    ``DialogFilter`` / ``DialogFilterChatlist`` / ``DialogFilterDefault``
    objects. ``DialogFilterDefault`` is the implicit "All chats" folder: it
    carries no id or title and is reported with ``id`` 0 and a ``null``
    title. A real folder carries an integer ``id`` and a title (a plain
    string or a ``TextWithEntities``); the title is attacker-controlled and
    sanitized. The structural inclusion flags are passed through. Returns
    ``None`` for a ``None`` input.
    """
    if folder is None:
        return None
    name = type(folder).__name__
    if name == "DialogFilterDefault":
        # The implicit, un-deletable "All chats" folder. It has no id/title.
        return {
            "id": 0,
            "title": None,
            "is_default": True,
            "emoticon": None,
            "include_count": 0,
            "exclude_count": 0,
            "pinned_count": 0,
            "sanitized": True,
        }
    return {
        "id": _safe_int(getattr(folder, "id", None)),
        "title": folder_title_text(getattr(folder, "title", None)),
        "is_default": False,
        "emoticon": sanitize_text(getattr(folder, "emoticon", None)),
        "include_count": len(getattr(folder, "include_peers", None) or []),
        "exclude_count": len(getattr(folder, "exclude_peers", None) or []),
        "pinned_count": len(getattr(folder, "pinned_peers", None) or []),
        "sanitized": True,
    }


def draft_to_dict(peer_id: object, draft: object) -> dict[str, object] | None:
    """Normalize a Telethon draft into a safe dict.

    Telethon's ``messages.GetAllDrafts`` resolves to an ``Updates`` object
    whose ``.updates`` list carries ``UpdateDraftMessage`` items, each
    pairing a ``peer`` with a ``DraftMessage`` (or ``DraftMessageEmpty``).
    ``peer_id`` is the already-resolved stable chat id; ``draft`` is the
    ``DraftMessage``. The draft body is attacker-controlled and sanitized as
    free text. Returns ``None`` when there is no usable draft (an empty draft
    or one with no text after sanitization) so the listing drops it.
    """
    if draft is None:
        return None
    # ``DraftMessageEmpty`` carries no message body.
    raw_text = getattr(draft, "message", None)
    text = sanitize_text(raw_text, multiline=True)
    if not text:
        return None
    return {
        "chat_id": _safe_int(peer_id),
        "text": text,
        "date": _isoformat(getattr(draft, "date", None)),
        "reply_to_message_id": _safe_int(
            getattr(getattr(draft, "reply_to", None), "reply_to_msg_id", None)
        ),
        "sanitized": True,
    }
