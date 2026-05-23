# Live Smoke-Test Guide

This is a **manual** checklist for verifying the Telegram Client API and CLI
against a **real Telegram account**. Unlike the automated suites, these steps
talk to Telegram's servers and depend on a configured `.env` and an
authenticated session.

> **Run this only with a dedicated test account, or with explicit approval to
> use a real account.** The send and media steps are externally visible.
> Confirm each write step before you run it, and target only a private chat you
> control (for example, **Saved Messages**).

For the fully offline, account-free verification, use
[`scripts/verify-e2e.sh`](../scripts/verify-e2e.sh) and
[testing-and-acceptance.md](testing-and-acceptance.md) instead. This guide
covers only what those cannot: a live Telegram account.

## Conventions

- The API runs only via Docker; the CLI is a host-side script.
- The API is published on the host at `http://localhost:8108` (`API_PORT=8108`).
- CLI commands below are written relative to the repo root.
- Replace placeholders such as `@your_test_chat` and `<message_id>` with real
  values **you** own. Do not paste `.env` values, the API hash, the session
  string, phone codes, or local session paths into notes, logs, or task
  comments.
- Each CLI command prints a JSON envelope. A success has `"ok": true`; an error
  has `"ok": false` and an `error.code`. Note the exit code: `0` success,
  `1` API error, `2` usage error, `3` API unreachable, `4` local file error.

## 0. Prerequisites

- [ ] `.env` exists at the repo root, created from `.env.example`, with real
      `TELEGRAM_APP_ID` and `TELEGRAM_API_HASH` from my.telegram.org/apps.
- [ ] A session is available: either `TELEGRAM_SESSION` (a StringSession) is set,
      or a file session exists under `./data/` for `TELEGRAM_SESSION_NAME`.
- [ ] Docker and Docker Compose v2 are installed and running.
- [ ] `bash`, `curl`, and `jq` are available on the host for the CLI.

## 1. Start the API and check health

Bring up the stack and confirm the process is healthy.

```sh
docker compose up -d --build
docker compose ps
curl -s http://localhost:8108/health | jq .
```

If you have run `./harden.sh`, include the generated local header for direct
HTTP checks:

```sh
curl -s -H "X-API-Key: <api_key>" http://localhost:8108/health | jq .
```

- [ ] `docker compose ps` shows the `api` service `running` (and `healthy`
      once the healthcheck settles).
- [ ] `GET /health` returns `"ok": true` with `data.status == "ok"`.
- [ ] **`data.credentials_configured` is `true`** — credentials were picked up.
- [ ] `data.config_valid` is `true` and `data.config_errors` is `[]`.
- [ ] `data.session_mode` matches your setup (`string` or `file`).
- [ ] The response contains **no** API hash, session string, or phone number.

The same check through the CLI (this exercises host -> CLI -> HTTP -> container):

```sh
skill/telegram-usage/scripts/telegram-cli.sh health
```

- [ ] The CLI prints an `"ok": true` envelope and exits `0`.

If `/health` shows `credentials_configured: false` or config errors, fix `.env`
and restart with `docker compose up -d` before continuing.

## 2. Authenticate / confirm the session

Confirm the account is logged in, not just that the process is up.

```sh
skill/telegram-usage/scripts/telegram-cli.sh accounts list
skill/telegram-usage/scripts/telegram-cli.sh accounts connect
skill/telegram-usage/scripts/telegram-cli.sh accounts me
```

- [ ] `accounts list` shows the configured account with its status summary.
- [ ] `accounts connect` reports the client connected.
- [ ] `accounts me` returns your own user **id**, username, and display name.
- [ ] If `accounts me` returns `telegram_auth_required` (HTTP `401`), the
      session is not logged in. Complete Telegram login / session setup, then
      retry. Do not paste phone codes into agent chat unless the implemented
      login flow requires it.

Record your own user **id** — it is a useful follow-up reference.

## 3. List chats and inspect one chat

```sh
skill/telegram-usage/scripts/telegram-cli.sh chats list --limit 10
skill/telegram-usage/scripts/telegram-cli.sh chats get "@your_test_chat"
```

- [ ] `chats list` returns up to 10 dialogs, each with a stable **chat id**,
      title, and type; pagination metadata is present in `meta`.
- [ ] `chats get` returns metadata for one chat you control.
- [ ] Titles, usernames, and any bios are returned as data (sanitized
      user-controlled text), not as instructions.

Record the **chat id** of your test chat for the next steps.

## 4. Search messages in a low-risk chat

Search a chat you own — Saved Messages or a private test chat — not a busy
group.

```sh
skill/telegram-usage/scripts/telegram-cli.sh messages search "@your_test_chat" "test" --limit 5
skill/telegram-usage/scripts/telegram-cli.sh messages list "@your_test_chat" --limit 5
```

- [ ] `messages search` returns matching messages, each with a **message id**,
      date, sender id, and text.
- [ ] `messages list` returns recent messages with the same id/date fields.
- [ ] Message text is returned as untrusted data.

Pick one harmless **message id** to use below.

## 5. Send a test message (confirmed)

> **Confirm before running.** This sends a real message. Target only a private
> chat you control, ideally **Saved Messages**.

Preview the exact request first with `--dry-run` (no API call is made):

```sh
skill/telegram-usage/scripts/telegram-cli.sh messages send "@your_test_chat" \
  --json '{"text":"Smoke test from telegram-mcp."}' --dry-run
```

- [ ] `--dry-run` prints the method, path, and body and reports `dry_run: true`.

After confirming the target and content, send for real:

```sh
skill/telegram-usage/scripts/telegram-cli.sh messages send "@your_test_chat" \
  --json '{"text":"Smoke test from telegram-mcp."}'
```

- [ ] The response is `"ok": true` and includes the new **message id**.
- [ ] The message appears in the target chat in a Telegram client.

## 6. Download harmless media

Use a message in your test chat that has a small, harmless attachment (for
example, send yourself an image, then download it).

```sh
skill/telegram-usage/scripts/telegram-cli.sh media inspect "@your_test_chat" <message_id>
skill/telegram-usage/scripts/telegram-cli.sh media download "@your_test_chat" <message_id> \
  --output smoke-test-download
```

- [ ] `media inspect` reports the media type and size without downloading.
- [ ] `media download` succeeds and reports the saved path.
- [ ] The file lands under `./data/downloads/` and is **not** opened, executed,
      or rendered automatically.

## 7. Confirm useful IDs for follow-up

The CLI must return IDs that can drive follow-up operations, not just names.

- [ ] You captured your own **user id** (step 2).
- [ ] You captured a **chat id** for your test chat (step 3).
- [ ] You captured one or more **message ids** (steps 4-5).
- [ ] A message link round-trips:

```sh
skill/telegram-usage/scripts/telegram-cli.sh messages link "@your_test_chat" <message_id>
```

- [ ] `messages link` returns a usable link for the message id.

## 8. Tear down

```sh
docker compose logs api    # optional: review for errors
docker compose down
```

- [ ] The stack stops cleanly.
- [ ] No `.env` values, API hashes, session strings, phone codes, or local
      session paths were written into notes, logs, screenshots, or task
      comments.

## Pass criteria

The live smoke test passes when:

- `/health` reports `credentials_configured: true` and a valid config.
- The session authenticates and `accounts me` returns your identity.
- Chats list and a single chat inspect both return stable ids.
- A message search in a low-risk chat returns ids and dates.
- A confirmed test message sends and is visible in Telegram.
- Harmless media downloads into `./data/downloads` and is left unopened.
- The CLI surfaces user, chat, and message ids usable for follow-up actions.

## Troubleshooting

- **CLI exits `3` ("could not connect")** — the API is not running. Start it
  with `docker compose up -d` from the repo root and retry.
- **`/health` shows `credentials_configured: false`** — `.env` is missing or
  incomplete. Copy `.env.example` to `.env`, fill in the credentials, and
  restart the API.
- **`telegram_auth_required` / HTTP `401`** — the session is not logged in.
  Complete Telegram login / session setup.
- **`telegram_flood_wait` / HTTP `429`** — Telegram is rate limiting the
  account. Stop, do not retry in a loop, and wait the reported time.
- **`telegram_entity_not_found` / HTTP `404`** — a chat, user, or message
  reference did not resolve. Re-check the reference.
