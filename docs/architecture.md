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

- The API is built from `api/Dockerfile`.
- `docker-compose.yml` exposes container port `8000` on host port `8108`.
- The default API URL is `http://localhost:8108`.
- `./data` is mounted into the container at `/data`.
- The container runs as an unprivileged user.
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

The API should expose safe derived config only, for example credential presence
and session mode. It must not expose hashes, session strings, authorization
codes, or expanded `.env` contents.

## Telethon Client Lifecycle

The API should create Telethon clients lazily and reuse them per configured
account. v1 may start with a single default account, but request and response
shapes should allow account labels so multi-account support can be added without
breaking clients.

Lifecycle expectations:

- Create a client from `TELEGRAM_SESSION` when a string session is provided.
- Otherwise create a file-backed session at `/data/<TELEGRAM_SESSION_NAME>`.
- Connect on demand for Telegram operations.
- Report authentication state separately from process health.
- Handle reconnects and Telegram transient failures with clear errors.
- Shut down clients cleanly when the API process exits.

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

`install-skill.sh` should copy `skill/telegram-usage/` into the target agent
skill directory. It should detect `.codex` and `.claude` directories when
installing into a project, support user-level installation, preserve executable
bits for scripts, and print the installed location.

The installer should not copy `.env`, `data/`, Telegram session files, or any
other local secrets.
