# Architecture

## Overview

The project has three runtime layers:

1. A Dockerized FastAPI service in `api/` that wraps Telethon.
2. A host-side shell wrapper in `skill/telegram-usage/scripts/telegram-cli.sh`
   that calls the API over HTTP.
3. An agent skill in `skill/telegram-usage/SKILL.md` that teaches Codex/Claude
   how to use the wrapper safely.

The API owns Telegram connectivity and session state. The CLI owns command-line
ergonomics and stable exit behavior. The skill owns agent instructions and
examples.

## Docker Runtime

- The API is built from a multi-stage `api/Dockerfile`:
  - `base`: shared environment with `uv`, locked runtime dependencies, and the
    unprivileged `appuser`.
  - `test`: adds the `dev` dependency group and the test suite; default command
    runs `pytest` offline.
  - `runtime`: lean production image, runtime dependencies only.
- `docker-compose.yml` exposes container port `8000` on host port `8108`. The
  `api` service builds the `runtime` target; the `tests` service builds the
  `test` target and is gated behind the `test` Compose profile.
- The default API URL is `http://localhost:8108`.
- `./data` is mounted into the container at `/data`.
- Both the test and runtime stages run as an unprivileged user.
- The `api` service loads `.env` optionally (`required: false`) so the service
  and `/health` work before credentials are configured.
- Health checks run against `http://127.0.0.1:8000/health` inside the container.

Agents and developers should use:

```sh
docker compose build
docker compose up -d
docker compose logs -f api
docker compose down
```

Dependencies are pinned in `api/uv.lock`. If `api/pyproject.toml` changes,
regenerate the lock with Docker:

```sh
docker run --rm -v "$PWD/api":/app -w /app \
  ghcr.io/astral-sh/uv:python3.12-bookworm-slim uv lock
```

## Configuration

The API reads configuration from environment variables:

- `TELEGRAM_APP_ID`: Telegram application ID from my.telegram.org/apps.
- `TELEGRAM_API_HASH`: Telegram application hash.
- `TELEGRAM_SESSION`: optional Telethon `StringSession`.
- `TELEGRAM_SESSION_NAME`: file session name, default `telegram`.
- `DATA_DIR`: container data directory, default `/data`.
- `API_PORT`: host-side Compose port, default `8108`.
- `API_KEY`: optional local API hardening token. When set and non-empty, every
  HTTP route requires an `X-API-Key` header with this value.

The API exposes safe derived config only — credential presence, session mode,
and a validity flag. It must not expose hashes, session strings, API keys,
authorization codes, or expanded `.env` contents.

Configuration is loaded once at import time by `app.config.load_settings`,
which accepts an explicit env mapping for testability. Validation is
intentionally non-fatal: a malformed value (non-numeric `TELEGRAM_APP_ID`,
partial credentials, a `TELEGRAM_SESSION_NAME` containing path separators) is
recorded as a secret-free string in `Settings.errors` rather than crashing the
process, so `/health` stays available. Endpoints that need Telegram
credentials are responsible for refusing to run when the configuration is
invalid.

When `API_KEY` is present, FastAPI middleware checks `X-API-Key` with a
constant-time comparison before routing. Missing or wrong keys return the
standard error envelope with `api_key_required` (`401`). The Docker healthcheck,
CLI wrapper, and verification script all send the header when configured.

## Telethon Client Lifecycle

`TelegramClientManager` (`api/app/telegram.py`) owns Telegram connectivity. A
single process-wide `manager` instance is created at import time; endpoints
reach it through the `get_manager` FastAPI dependency so tests can inject a
manager built around a mocked client. v1 exposes a single `default` account,
but every method is keyed by an account label so multi-account support can be
added without breaking callers.

Lifecycle behavior:

- The client is built lazily via an injectable `client_factory`. The real
  factory imports Telethon only when first used, so the module stays importable
  without Telethon's transport. It builds a `StringSession` client when
  `TELEGRAM_SESSION` is set, otherwise a file-backed session at
  `/data/<TELEGRAM_SESSION_NAME>`.
- No connection is opened at startup. `connect()` builds and connects on
  demand and is idempotent; an already-connected client is returned unchanged.
  `disconnect()` and `reconnect()` are also idempotent.
- A per-account `asyncio.Lock` serializes connect/disconnect so concurrent
  requests cannot race the underlying client.
- Authentication state is reported separately from process health.
  `is_authorized()` connects on demand and never raises for unusable config —
  it returns `false`. `require_authorized()` is the gate Telegram-touching
  endpoints use; it raises `telegram_auth_required` when the session is not
  logged in. `account_summary()` (used by `GET /accounts`) is strictly
  side-effect-free and never builds or connects a client.
- The FastAPI lifespan in `api/app/main.py` calls `manager.shutdown()` on
  process exit, disconnecting every per-account client cleanly.
- Endpoints requiring Telegram first call a config guard that raises the same
  secret-free `config_invalid` / `credentials_missing` errors as `/health`.

## Shared Normalization Layer

`api/app/normalize.py` is the single source of truth for turning Telethon
objects and user-controlled references into the safe, JSON-serializable shapes
the API returns. Every later slice (chats, messages, media, contacts) imports
from this module so the trust boundary and serialization contract stay
consistent. It owns three groups of helpers:

- **Sanitization** — `sanitize_text` and `sanitize_filename` neutralize
  prompt-injection framing in attacker-controlled text.
- **Entity resolution** — `parse_entity_ref` / `resolve_entity` classify and
  resolve a `chat_ref` / `user_ref` token.
- **Serialization** — `user_to_dict`, `chat_to_dict`, `message_to_dict`,
  `media_to_dict`, `forward_to_dict`, `me_to_safe_dict`, the group-admin
  serializers (`participant_to_dict`, `topic_to_dict`, `invite_link_to_dict`,
  with the `participant_role` classifier), and the profile/folder/draft
  serializers (`folder_to_dict`, `draft_to_dict`, with the `folder_title_text`
  helper) produce safe dicts.
- **Local file-path confinement** — `confine_to_data_dir`, `file_error`, and
  `guess_mime_type` back the media surface (see "File-Path Confinement" below).

The module is stdlib-only (no Telethon import); it talks to a Telethon client
through a structural `Protocol` so the offline test suite can supply a stub.
For backward compatibility `app.telegram` re-exports `map_telegram_error` as
`_safe_telegram_error`, plus `sanitize_text` and `me_to_safe_dict`, as thin
aliases.

### Sanitization

`sanitize_text` strips control characters that could forge tool/assistant turns
and length-caps the value, returning `None` for empty input. A short
single-line mode (newlines removed, 256-char cap) is the default for identity
fields (usernames, names, titles); `multiline=True` is used for free-text
fields (message bodies, captions, bios): newlines are preserved but normalized
(runs collapsed, trailing spaces trimmed) and the cap is raised to 4096 chars.
`sanitize_filename` reduces a Telegram-supplied document name to a path-free
basename — directory components and `..` are stripped, control characters are
removed, the result is capped at 255 chars — and rejects pure-traversal names
so a hostile filename cannot smuggle a path.

### Entity Resolution

`parse_entity_ref` classifies a raw `chat_ref` / `user_ref` token into an
`EntityRef` of kind `id`, `username`, `invite_link`, `phone`, or `me`. It
recognizes the `me` / `self` self-reference, numeric ids (negative allowed for
channels/supergroups), `t.me` / `telegram.me` invite links and public links,
`@username` or bare usernames (Telegram's 5-32 char rule), and E.164-ish phone
numbers. An unparseable token raises `validation_error` (`400`); the raw token
is never echoed back since it could be a phone number. `resolve_entity` parses
the token, hands the normalized value to Telethon's `get_entity`, and maps every
failure to a stable, secret-free error — resolution failures become
`telegram_entity_not_found` (`404`), other faults go through
`map_telegram_error`.

`looks_like_user` is a small public helper that reports whether a resolved
entity is a Telethon `User` (rather than a chat/channel) by inspecting its
fields, not its concrete class, so the offline doubles keep working. The
contacts surface uses it to reject a `user_ref` that resolves to a non-user
peer. It has a known false-negative for a minimal "contactless" user (e.g. a
deleted account with no name and no `bot` flag), which is acceptable for v1
since such users carry no usable contact data.

### Telethon Error Mapping

`map_telegram_error` maps Telethon and transport exceptions onto stable,
secret-free `ApiError` codes — the original exception is never surfaced because
Telethon messages can embed phone numbers or session details:

- `FloodWaitError` -> `telegram_flood_wait` (`429`), with the numeric cooldown
  echoed as `details.retry_after_seconds`.
- Auth-key / session-revoked / unauthorized errors -> `telegram_unauthorized`
  (`401`).
- `ChatAdminRequiredError` / `ChatWriteForbiddenError` /
  `UserPrivacyRestrictedError` / `ChatForbiddenError` /
  `MessageAuthorRequiredError` -> `telegram_permission_denied` (`403`).
- `UsernameNotOccupiedError` / `UsernameInvalidError` / `PeerIdInvalidError` /
  `ChannelPrivateError` / `InviteHash*Error` / `MessageIdInvalidError` ->
  `telegram_entity_not_found` (`404`).
- `ConnectionError` / `OSError` / `asyncio.TimeoutError` -> `telegram_error`
  (`502`).
- Any other exception -> a generic `telegram_error` (`502`).

### Serialization

The serializers normalize Telethon entities into JSON-safe dicts that carry a
`sanitized: true` marker. `user_to_dict` and `chat_to_dict` keep only
non-sensitive identity fields (a `User` passed to `chat_to_dict` is delegated to
`user_to_dict`); `message_to_dict` sanitizes the body/caption as free text and
summarizes attached media and forwarded metadata; `media_to_dict` reports type,
MIME type, size, and a path-free filename; `forward_to_dict` sanitizes the
attacker-controlled origin name and post author. The group-admin slice adds
`participant_to_dict` (a member plus a `role` classified structurally by
`participant_role` into creator/admin/member/restricted/banned),
`topic_to_dict`, and `invite_link_to_dict`, each sanitizing its
attacker-controlled text. The profile/folders/drafts slice adds `folder_to_dict`
(a Telethon `DialogFilter`, with the implicit "All chats" folder reported as
`id` 0 / `is_default` true) and `draft_to_dict` (a message draft, dropping
empty drafts), each sanitizing its attacker-controlled text via the
`folder_title_text` helper and `sanitize_text`. `me_to_safe_dict` takes an
optional `about` keyword so the profile route can supply the `bio` fetched from
the full-user record. None of the serializers ever read or return a phone
number, even when present on a Telethon object.

### File-Path Confinement

The media surface is the only part of the API that touches the host
filesystem, so caller-supplied paths are treated as untrusted. `normalize.py`
owns the gate:

- `confine_to_data_dir` resolves a caller-supplied path — joining a relative
  path onto the data directory (or a named subdirectory such as `downloads`),
  accepting an absolute path only if it still lands inside, and collapsing
  `..` and symlinks with `realpath`. A path that escapes the data directory is
  rejected. It is a pure path check with no filesystem access beyond
  `realpath`/`abspath`.
- `file_error` builds a structured, secret-free `ApiError` with the
  `validation_error` code for filesystem faults (missing file, escape attempt,
  unwritable destination). The fixed code keeps the CLI's single file-error
  exit-code bucket intact; the message never echoes an absolute host path.
- `guess_mime_type` derives a best-effort MIME type from a filename extension
  only — file contents are never read.

The `TelegramClientManager` media methods (`register_upload`, `send_media`,
`inspect_media`, `download_media`) run every caller path through this gate
before any IO. `register_upload`'s `upload_ref` is just the data-directory
relative path and is re-confined on use by `send_media`, so it is an ergonomic
alias, not a capability token — forging one grants no extra reach. Downloads
land under `<DATA_DIR>/downloads` and are never opened or executed.

## Session Handling

File sessions are stored under `./data` on the host and `/data` in the
container. Session files and journals must remain ignored by git. String
sessions are accepted through `TELEGRAM_SESSION` for users who prefer not to
persist a file-backed session in the project directory.

The API should include login/status endpoints only if implementation needs an
interactive login flow. Any endpoint that accepts a phone code, password, or
session string must avoid echoing it back and must redact it in errors/logs.

## Data Flow

1. The agent invokes the installed skill.
2. The skill tells the agent to use `telegram-cli.sh`.
3. The wrapper parses arguments, builds an HTTP request, and calls the API.
4. The API uses Telethon to perform the operation.
5. The API normalizes and sanitizes the result as JSON.
6. The wrapper prints JSON or a concise human-readable summary and exits with a
   stable code.

## Skill Installation Flow

`install-skill.sh` installs `skill/telegram-usage/` into the target agent skill
directory. It detects `.codex` and `.claude` directories (`.claude` is the
default), supports project-local and user-level installation, preserves
executable bits for scripts, and prints the installed location. It symlinks the
skill by default so repo edits are picked up live; `--copy` produces a
standalone copy.

The installer does not copy `.env`, `data/`, `.telegram-pubkey`, Telegram
session files, or any other local secrets; `--copy` mode additionally filters
the copy as defense in depth.
