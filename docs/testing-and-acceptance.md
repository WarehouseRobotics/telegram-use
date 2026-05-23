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

If `./harden.sh` has enabled `API_KEY`, direct HTTP checks need the local header:

```sh
curl -s -H "X-API-Key: <api_key>" http://localhost:8108/health
```

## End-to-End Verification

`scripts/verify-e2e.sh` is the single command that exercises the whole system
as a unit. It is fully offline and account-free — every step is read-only and
safe, and it never performs a destructive or account-modifying Telegram
operation.

```sh
scripts/verify-e2e.sh
```

The script runs, in order:

1. The offline API test suite via the Docker `test` stage
   (`docker compose --profile test run --rm --build tests`).
2. The offline CLI acceptance suite (`run-cli-tests.sh`).
3. A Docker build and `docker compose up -d --build` of the real API stack.
4. Live HTTP checks against the running container: it polls `GET /health`,
   asserts a well-formed, secrets-free success envelope, validates that
   `GET /openapi.json` serves a `3.x` schema documenting `/health`, and confirms
   `GET /docs` is served. When `.env` contains `API_KEY`, the script sends
   `X-API-Key` for these direct checks.
5. The host CLI (`telegram-cli.sh health`) driven against the running
   container, proving the host → CLI → HTTP → container path.
6. A clean `docker compose down` teardown (skip with `--keep-up`).

It exits `0` only when every step passes. The only Telegram-touching call is
`GET /health`, which is designed to work before credentials are configured.
Useful flags: `--skip-tests`, `--skip-cli-tests`, `--keep-up`, `-h`.
`API_PORT` selects the published host port (default `8108`).

Verification against a real Telegram account is a separate, human-driven
checklist — see [smoke-test.md](smoke-test.md).

## Automated Tests

The automated test suite runs fully offline (no live Telegram account, no
network) inside a dedicated Docker image built from the `test` stage of
`api/Dockerfile`. Run it through Compose:

```sh
docker compose --profile test run --rm --build tests
```

The `tests` service requires no `.env` file. It executes `pytest` against the
config loader, the response/error envelope contract, `/health`, and the
OpenAPI schema. A passing run is required to accept the API foundation slice.

Dependency lock regeneration after `api/pyproject.toml` changes:

```sh
docker run --rm -v "$PWD/api":/app -w /app \
  ghcr.io/astral-sh/uv:python3.12-bookworm-slim uv lock
```

Do not run host-side `uv` as the normal workflow for this project.

## CLI Acceptance Suite

The host CLI wrapper has its own offline acceptance suite under
`skill/telegram-usage/tests/`. It is not containerized — the CLI is a host-side
script — and needs only `bash`, `curl`, `jq`, and `python3`:

```sh
skill/telegram-usage/tests/run-cli-tests.sh
```

`run-cli-tests.sh` starts `mock_api.py`, a stdlib-only HTTP server that returns
canned response/error envelopes, then drives `telegram-cli.sh` against it. It
covers all four CLI error exit codes (`1`/`2`/`3`/`4`), parseable JSON output,
the JSON-vs-text error routing, `--dry-run` previews, and a representative
command for every resource group. No live Telegram account or `.env` is
required.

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
- CLI wrapper (covered by `skill/telegram-usage/tests/run-cli-tests.sh`):
  - Usage errors exit with code `2`.
  - API errors exit with code `1`.
  - Network failures exit with code `3`.
  - Missing files or unwritable paths exit with code `4`.
  - JSON mode prints parseable JSON with no extra prose; text mode routes API
    errors to stderr.
  - `--dry-run` previews a destructive command without calling the API.
  - A representative command runs for every resource group.
- Skill and installer:
  - `install-skill.sh` links only the skill directory.
  - Script executable permissions are preserved.
  - Local secrets and session files are never copied.

## Manual Smoke Tests

The live smoke test verifies the system against a **real Telegram account**.
The full step-by-step checklist lives in [smoke-test.md](smoke-test.md); run it
only with a test Telegram account or explicit user approval. It covers:

- Starting the API with `API_PORT=8108`.
- Confirming `/health` reports `credentials_configured: true`.
- Authenticating or confirming an existing session.
- Listing chats and inspecting one chat.
- Searching messages in a low-risk chat.
- Sending a test message to a private saved/test chat after confirmation.
- Downloading harmless media into `./data/downloads`.
- Confirming the CLI returns useful IDs for follow-up operations.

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
