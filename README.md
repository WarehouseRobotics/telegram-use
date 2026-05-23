# Telegram Client API+CLI+AI-Skill

This project bundle contains a wrapper API server for Telethone (a Telegram Client) that runs in Docker an coding agent skill + skill script that serves as a CLI wrapper for the API.

It is supposed to be used together with an agent like Claude or Codex to help the user manage their Telegram account (alert on important messages, summarize groups, transcription of audio messages, help with drafting and sending messages, etc.)


## What It Can Do

The API server and wrapper provide tools to do the following:

Accounts: list configured accounts and route tool calls by account label.
Chats and groups: list chats, inspect metadata, create groups/channels, join or leave chats, invite users, manage admins, bans, default permissions, slow mode, topics, invite links, common chats, read receipts, and message links.
Messages: send, delete, reply, search, inspect context, manage reactions.
Contacts: list, search, add, delete, block, unblock, inspect direct chats, and find recent contact interactions.
Media: send files, download media, upload files and inspect message media.
Profile and privacy: get your own account info
Folders and drafts: list, create, update, reorder, and delete Telegram folders; save, list, and clear drafts.
All tool results that include Telegram user-controlled content are sanitized and, where practical, returned as structured JSON.

## Requirements

* Python 3.11+
* Telegram API credentials from my.telegram.org/apps
* A Telegram session string or file-based session


## Installation

1. Clone the repo and cd to the working copy.
2. Create `.env` from the example and fill in `TELEGRAM_APP_ID` and
   `TELEGRAM_API_HASH` from my.telegram.org/apps:

   ```sh
   cp .env.example .env
   ```

3. Generate a Telegram `StringSession` and write it into `.env`:

   ```sh
   ./authenticate.sh
   ```

   Follow the Telegram prompts in your terminal. The script prints the
   resulting `TELEGRAM_SESSION=...` value and updates `.env`; keep that value
   private.

4. Start the Dockerized API:

   ```sh
   docker compose up -d
   ```

5. Confirm the session is authenticated:

   ```sh
   skill/telegram-usage/scripts/telegram-cli.sh accounts connect
   skill/telegram-usage/scripts/telegram-cli.sh accounts me
   ```

6. Install the skill for a project or globally:

   ```sh
   ./install-skill.sh path-to-a-project
   ./install-skill.sh ~
   ```

7. Start using the skill inside of your agent by asking Telegram-specific
   questions.

## Optional Local API Hardening

Run `./harden.sh` to generate a local `API_KEY`, write it to `.env`, and bake
the same token into `skill/telegram-usage/scripts/telegram-cli.sh`. After
restarting the Docker stack, every API route requires `X-API-Key`; the CLI sends
it automatically. Direct `curl` calls need the header:

```sh
curl -s -H "X-API-Key: <api_key>" http://localhost:8108/health
```

## Verification

- Offline, account-free end-to-end check (runs the API and CLI test suites,
  builds and starts the Docker stack, checks `/health`, `/openapi.json`, and
  `/docs`, drives the CLI against it, then tears down):

  ```sh
  scripts/verify-e2e.sh
  ```

- API-only offline test suite:

  ```sh
  docker compose --profile test run --rm --build tests
  ```

- Verifying against a real Telegram account: follow the manual checklist in
  [docs/smoke-test.md](docs/smoke-test.md).
