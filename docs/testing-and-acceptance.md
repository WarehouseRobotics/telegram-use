# Testing and Acceptance

## Test Philosophy

Tests should verify API contracts, wrapper behavior, and skill guidance without
requiring a live Telegram account for every run. Use mocked Telethon clients for
automated behavior tests, and keep live Telegram checks as manual smoke tests.

All API build and test commands should run through Docker or Docker Compose.

## Docker Verification

Basic local verification:

```sh
docker compose build
docker compose up -d
curl -s http://localhost:8108/health
docker compose logs api
docker compose down
```

Dependency lock regeneration after `api/pyproject.toml` changes:

```sh
docker run --rm -v "$PWD/api":/app -w /app \
  ghcr.io/astral-sh/uv:python3.12-bookworm-slim uv lock
```

Do not run host-side `uv` as the normal workflow for this project.

## Automated Test Areas

- Config loading:
  - Missing credentials are reported safely.
  - File and string session modes are detected correctly.
  - Invalid `TELEGRAM_APP_ID` is handled with a clear startup/config error.
- API contracts:
  - `/health` returns safe status fields and no secrets.
  - List endpoints return envelope and pagination metadata.
  - Action endpoints return stable IDs and structured errors.
  - OpenAPI includes request and response models.
- Telethon adapter:
  - Connect, disconnect, reconnect, and auth-required paths.
  - Entity resolution for IDs, usernames, invite links, and phone/contact refs.
  - Telegram exceptions are mapped to safe API error codes.
- Sanitization:
  - Message text, captions, names, usernames, chat titles, bios, filenames, and
    forwarded metadata are marked or transformed as untrusted content.
  - Prompt-injection-like text is returned as data, not instructions.
- CLI wrapper:
  - Usage errors exit with code `2`.
  - API errors exit with code `1`.
  - Network failures exit with code `3`.
  - Missing files or unwritable paths exit with code `4`.
  - JSON mode prints parseable JSON with no extra prose.
- Skill and installer:
  - `install-skill.sh` copies only the skill directory.
  - Script executable permissions are preserved.
  - Local secrets and session files are never copied.

## Manual Smoke Tests

Run these only with a test Telegram account or explicit user approval:

- Start the API with `API_PORT=8108`.
- Confirm `/health` reports `credentials_configured: true`.
- Authenticate or confirm an existing session.
- List chats and inspect one chat.
- Search messages in a low-risk chat.
- Send a test message to a private saved/test chat after confirmation.
- Download harmless media into `./data/downloads`.
- Confirm the CLI returns useful IDs for follow-up operations.

## Documentation Acceptance Checklist

- Every docs link is relative and resolves inside `docs/`.
- Examples use `http://localhost:8108` or `API_PORT=8108`.
- Examples use Docker/Compose for API build, test, run, and lock operations.
- No real `.env` values, Telegram hashes, session strings, phone codes, or local
  session paths appear in docs.
- Specs match the current repo layout: `api/`, `docker-compose.yml`,
  `skill/telegram-usage/`, `install-skill.sh`, and `data/`.
- API, CLI, and skill docs are detailed enough for an implementation agent to
  build v1 without inventing endpoint groups, output conventions, or acceptance
  criteria.
