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

The API exposes safe derived config only — credential presence, session mode,
and a validity flag. It must not expose hashes, session strings, authorization
codes, or expanded `.env` contents.

Configuration is loaded once at import time by `app.config.load_settings`,
which accepts an explicit env mapping for testability. Validation is
intentionally non-fatal: a malformed value (non-numeric `TELEGRAM_APP_ID`,
partial credentials, a `TELEGRAM_SESSION_NAME` containing path separators) is
recorded as a secret-free string in `Settings.errors` rather than crashing the
process, so `/health` stays available. Endpoints that need Telegram
credentials are responsible for refusing to run when the configuration is
invalid.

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

## Telethon Error Mapping

`_safe_telegram_error` maps Telethon and transport exceptions onto stable,
secret-free `ApiError` codes — the original exception is never surfaced because
Telethon messages can embed phone numbers or session details:

- `FloodWaitError` -> `telegram_flood_wait` (`429`), with the numeric cooldown
  echoed as `details.retry_after_seconds`.
- Auth-key / session-revoked / unauthorized errors -> `telegram_unauthorized`
  (`401`).
- `ChatAdminRequiredError` / `ChatWriteForbiddenError` ->
  `telegram_permission_denied` (`403`).
- `UsernameNotOccupiedError` / `UsernameInvalidError` / `PeerIdInvalidError` ->
  `telegram_entity_not_found` (`404`).
- `ConnectionError` / `OSError` / `asyncio.TimeoutError` -> `telegram_error`
  (`502`).
- Any other exception -> a generic `telegram_error` (`502`).

User-controlled identity text is normalized through `sanitize_text` and
`me_to_safe_dict`, which strip control characters, length-cap the value, drop
the phone number, and mark the result with `sanitized: true`.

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

`install-skill.sh` should link `skill/telegram-usage/` into the target agent
skill directory. It should detect `.codex` and `.claude` directories when
installing into a project, support user-level installation, preserve executable
bits for scripts, and print the installed location.

The installer should not copy `.env`, `data/`, Telegram session files, or any
other local secrets.
