# Telegram MCP Documentation

This directory is the implementation specification for the Telegram Client API,
host CLI wrapper, and agent skill. It is written for coding agents that need to
build the project from the current skeleton without guessing behavior.

## Start Here

1. Read [product-spec.md](product-spec.md) for goals, safety boundaries, and the
   full v1 capability set.
2. Read [architecture.md](architecture.md) for the container, Telethon client,
   session, CLI, and skill shape.
3. Implement API behavior from [api-spec.md](api-spec.md).
4. Implement the host wrapper from [cli-spec.md](cli-spec.md).
5. Implement agent-facing skill behavior from [skill-spec.md](skill-spec.md).
6. Verify with [testing-and-acceptance.md](testing-and-acceptance.md), the
   end-to-end script `scripts/verify-e2e.sh`, and the live
   [smoke-test.md](smoke-test.md) checklist.

## Repository Map

- `api/`: FastAPI application and Docker image for Telegram client access.
- `api/app/main.py`: API entrypoint, app factory, lifespan, exception handlers.
- `api/app/config.py`: environment-derived settings and safe validation.
- `api/app/models/`: typed response envelope, pagination, and OpenAPI models.
- `api/app/errors.py`: structured error model, stable error codes, `ApiError`.
- `api/app/telegram.py`: `TelegramClientManager` — Telethon client lifecycle,
  session handling, and auth state.
- `api/app/normalize.py`: shared sanitization, entity-reference parsing and
  resolution, local file-path confinement, Telethon error mapping, and entity
  serializers.
- `api/app/accounts.py`: account lifecycle and identity router (`/accounts`).
- `api/app/chats.py`: chat discovery, message read, and message write/reaction
  routers (`/chats`, `/users/{user_ref}/common-chats`).
- `api/app/media.py`: media upload-registration, send, inspect, and download
  routers (`/media`, `/chats/{chat_ref}/media`).
- `api/app/contacts.py`: contacts and direct-chat router — list/search contacts,
  add/delete a contact, block/unblock a user, direct-chat metadata, and recent
  direct-contact interactions (`/contacts`).
- `api/app/groups.py`: group and channel administration router — create
  groups/channels, join/leave, list/invite members, manage admins, bans and
  restrictions, default permissions, slow mode, forum topics, and invite
  links (`/chats`).
- `api/app/profile.py`: profile, folders, and drafts routers — read/update the
  account's own profile, username, photo, and privacy settings; list/create/
  update/reorder/delete dialog folders; and list/save/clear message drafts
  (`/me`, `/folders`, `/drafts`, `/chats/{chat_ref}/draft`).
- `api/tests/`: offline pytest suite for config, envelope, `/health`, OpenAPI,
  the client manager, the account endpoints, and the
  chat/message/media/contacts/groups/profile endpoints.
- `api/Dockerfile`: multi-stage build (`base`, `test`, `runtime`).
- `docker-compose.yml`: local Docker Compose service definitions (`api`,
  `tests`).
- `scripts/verify-e2e.sh`: offline, account-free end-to-end verification —
  runs the API and CLI test suites, builds and starts the Docker stack, checks
  `/health`, `/openapi.json`, and `/docs` over HTTP, drives the CLI against the
  running container, and tears the stack down.
- `skill/telegram-usage/`: installable agent skill and CLI wrapper.
- `skill/telegram-usage/scripts/telegram-cli.sh`: host-side CLI wrapper.
- `skill/telegram-usage/tests/`: offline CLI acceptance suite — `mock_api.py`
  (stdlib mock API server) and `run-cli-tests.sh` (resource/exit-code checks).
- `install-skill.sh`: host installer for linking the skill into a project or
  user-level agent directory.
- `docs/smoke-test.md`: manual checklist for verifying the system against a
  real Telegram account.
- `data/`: bind-mounted session storage, ignored except for `.gitkeep`.

## Project Defaults

- Host API port: `8108`.
- Container API port: `8000`.
- Base URL: `http://localhost:8108`.
- Optional local API hardening: `./harden.sh` generates `API_KEY`; direct HTTP
  calls then need `X-API-Key`, while the CLI sends it automatically.
- API service name: `api`.
- Docker image name: `telegram-client-api:latest`.
- Compose project: `telegram-mcp`.
- Taskboard project: `telegram-mcp`.
- Taskboard board: `main`.

Do not paste expanded `.env` values into issues, task comments, docs, test
logs, or examples. Use placeholders such as `<telegram_app_id>` and
`<telegram_api_hash>`.

## Implementation Order

Build v1 in small, testable slices:

1. Environment/config validation, `/health`, and OpenAPI metadata.
2. Telethon client lifecycle, session creation, login/status helpers.
3. Chat listing, chat metadata, and message send/search/context.
4. Media upload/download/send behavior.
5. Contacts and direct chat helpers.
6. Group/channel administration, joins/leaves, invites, bans, permissions,
   topics, slow mode, read receipts, and message links.
7. Profile, privacy-facing read helpers, folders, and drafts.
8. CLI command coverage for every stable API capability.
9. Skill documentation and examples that teach an agent when and how to use the
   CLI safely.

## Agent Working Rules

- Build, test, and run the API only through Docker or Docker Compose.
- Do not run host-side `uv` for this project. Regenerate `api/uv.lock` through
  the Docker command documented in the root README and
  [testing-and-acceptance.md](testing-and-acceptance.md).
- Keep real Telegram sessions, media downloads, and local `.env` values out of
  git.
- Sanitize Telegram user-controlled content before returning it to an agent.
- Prefer structured JSON responses over prose for tool output.
