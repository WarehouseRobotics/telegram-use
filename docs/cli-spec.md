# CLI Wrapper Specification

## Purpose

`skill/telegram-usage/scripts/telegram-cli.sh` is the host-side interface that
agents call. It should hide HTTP details, preserve stable command behavior, and
return output that is easy for an agent to parse.

The wrapper is not containerized. It talks to the local API at
`http://localhost:8108` by default.

## Environment

- `TELEGRAM_API_BASE_URL`: override API base URL, default
  `http://localhost:8108`.
- `TELEGRAM_ACCOUNT`: optional default account label, default `default`.
- `TELEGRAM_OUTPUT`: `json` or `text`, default `json`.
- `TELEGRAM_CLI_TIMEOUT`: request timeout in seconds, default `30`.

The wrapper must not read Telegram API credentials directly. Credentials belong
to the Dockerized API environment.

## Command Shape

Use a resource/action style:

```sh
telegram-cli.sh <resource> <action> [arguments...] [--json BODY] [--format json|text]
```

Examples:

```sh
skill/telegram-usage/scripts/telegram-cli.sh health
skill/telegram-usage/scripts/telegram-cli.sh accounts list
skill/telegram-usage/scripts/telegram-cli.sh chats list --limit 25
skill/telegram-usage/scripts/telegram-cli.sh chats get "@example"
skill/telegram-usage/scripts/telegram-cli.sh messages search "@example" "release plan"
skill/telegram-usage/scripts/telegram-cli.sh messages send "@example" --json '{"text":"Thanks, I will review this."}'
```

The wrapper should include `help` output that lists resources and examples
without exposing local secrets.

## Resource Coverage

- `health`: call `GET /health`.
- `accounts list`, `accounts me`, `accounts connect`, `accounts disconnect`.
- `chats list`, `chats get`, `chats create`, `chats join`, `chats leave`.
- `chats members`, `chats invite`, `chats admins`, `chats bans`,
  `chats permissions`, `chats slow-mode`, `chats topics`, `chats invite-links`.
- `messages list`, `messages get`, `messages context`, `messages search`,
  `messages send`, `messages reply`, `messages delete`, `messages react`,
  `messages read`, `messages link`.
- `contacts list`, `contacts search`, `contacts add`, `contacts delete`,
  `contacts block`, `contacts unblock`, `contacts chat`,
  `contacts recent-interactions`.
- `media upload`, `media send`, `media inspect`, `media download`.
- `profile me`.
- `folders list`, `folders create`, `folders update`, `folders reorder`,
  `folders delete`.
- `drafts list`, `drafts save`, `drafts clear`.

## HTTP Behavior

- Use `curl` or another POSIX-available HTTP client.
- Send and receive JSON for API calls.
- Add query parameters for account, pagination, search, and format controls.
- Pass request bodies from `--json BODY` exactly as JSON.
- Fail fast on malformed arguments before making an HTTP request.
- Print API error responses to stderr in text mode and stdout in JSON mode only
  when the caller explicitly requested machine-readable output.

## Exit Codes

- `0`: request succeeded and API returned success.
- `1`: API returned a structured error.
- `2`: CLI argument or usage error.
- `3`: API unavailable or network timeout.
- `4`: local file error, such as missing upload path or unwritable download path.

## Output

JSON mode should print the API response without additional prose. Text mode
should print concise summaries for humans while keeping IDs visible.

For agent use, JSON mode is the default. Agents should prefer IDs returned by
the API over titles, names, or usernames when performing follow-up actions.

## Safety Prompts

The CLI itself should not implement interactive confirmation by default because
agents may run it non-interactively. Instead, destructive or externally visible
commands should support `--dry-run` or preview-style API calls when practical,
and the skill should instruct agents to ask the human before using them.
