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
- `TELEGRAM_API_KEY`: optional local API key. `harden.sh` writes the generated
  token into the wrapper as the default, so agents do not need host env setup.
- `TELEGRAM_ACCOUNT`: optional default account label, default `default`.
- `TELEGRAM_OUTPUT`: `json` or `text`, default `json`.
- `TELEGRAM_CLI_TIMEOUT`: request timeout in seconds, default `30`.

The wrapper must not read Telegram API credentials directly. Credentials belong
to the Dockerized API environment.

## Command Shape

Use a resource/action style:

```sh
telegram-cli.sh <resource> <action> [arguments...] [options]
telegram-cli.sh help
telegram-cli.sh version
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

`help` (also the default with no arguments, `-h`, or `--help`) prints the
resource/action list and examples without exposing local secrets. `version`
prints the wrapper version.

## Options

Options may appear in any position and accept either `--opt value` or
`--opt=value` form. Unknown options fail fast with a usage error.

- `--json BODY`: JSON request body, passed to the API verbatim. Validated as
  JSON before any HTTP call; empty or whitespace-only values are rejected.
- `--format json|text`: output format for this invocation, overrides
  `TELEGRAM_OUTPUT`.
- `--account LABEL`: account label, overrides `TELEGRAM_ACCOUNT`.
- `--limit N`, `--offset N`: pagination for list/search commands.
- `--radius N` (aliases `--before N`, `--after N`): context window size for
  `messages context`.
- `--max-id N`: upper message id for `messages read`.
- `--output NAME`: download target basename for `media download`; a directory
  path or path-bearing value is rejected locally as a file error.
- `--dry-run`: preview a destructive action without performing it.
- `-h`, `--help`: print help and exit.

Numeric options (`--limit`, `--offset`, `--radius`, `--max-id`) accept only
non-negative integers and are validated locally before any HTTP call. A literal
`--` ends option parsing; everything after it is treated as positionals.

## Resource Coverage

- `health`: call `GET /health`.
- `accounts list`, `accounts me`, `accounts connect`, `accounts disconnect`.
- `chats list`, `chats get`, `chats create`, `chats join`, `chats leave`.
- `chats members`, `chats invite`, `chats admins`, `chats bans`,
  `chats permissions`, `chats slow-mode`, `chats topics`, `chats invite-links`.
- `messages list`, `messages get`, `messages reactions`, `messages context`,
  `messages search`, `messages send`, `messages reply`, `messages delete`,
  `messages react`, `messages unreact`, `messages read`, `messages link`.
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
- Include `X-API-Key` when `TELEGRAM_API_KEY` is non-empty.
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

JSON mode prints the API response (pretty-printed via `jq`) without additional
prose. An API error envelope in JSON mode is still printed to stdout as
parseable JSON so callers can inspect `.ok` and `.error`. Text mode prints
concise summaries for humans while keeping IDs visible, and routes API errors to
stderr so stdout stays clean. A bare `2xx` with an empty body prints
`{"ok":true}` in JSON mode.

Message list, search, get, and context summaries include reaction totals when
the API provides `.reactions.total_count`. `messages reactions <chat>
<message_id>` is a read-only convenience command that fetches the message and
returns only the aggregate reaction summary (`counts`, `total_count`,
`sanitized`), never reactor identities. When a message has no reaction metadata,
it returns an empty counts summary with `total_count: 0`.

For agent use, JSON mode is the default. Agents should prefer IDs returned by
the API over titles, names, or usernames when performing follow-up actions.

## Safety Prompts

The CLI itself should not implement interactive confirmation by default because
agents may run it non-interactively. Instead, destructive or externally visible
commands support `--dry-run`: the wrapper prints the request it would have made
(method, path, body) and exits `0` without calling the API. The skill should
instruct agents to ask the human before using such commands.

## Offline Test Harness

`skill/telegram-usage/tests/` holds a fully offline acceptance suite that
needs no Docker, Telethon, or live Telegram account:

- `mock_api.py`: a stdlib-only HTTP server that imitates the API's
  response/error envelope contract. Routing is permissive — each
  resource/action reaches a representative endpoint and gets back a well-formed
  envelope with the right HTTP status.
- `run-cli-tests.sh`: drives `telegram-cli.sh` against the mock server. It
  verifies all four error exit codes (`1`/`2`/`3`/`4`), parseable JSON output
  with no prose, the JSON-vs-text error routing, `--dry-run` previews, and at
  least one representative command for every resource group.

Run it from the repo root:

```sh
skill/telegram-usage/tests/run-cli-tests.sh
```
