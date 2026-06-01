#!/usr/bin/env bash
#
# run-cli-tests.sh - offline acceptance tests for telegram-cli.sh.
#
# These checks run fully offline against a stdlib mock API (mock_api.py).
# They cover, per docs/cli-spec.md and docs/testing-and-acceptance.md:
#   - usage errors exit 2
#   - API structured errors exit 1
#   - network failures exit 3
#   - local file errors exit 4
#   - JSON mode prints parseable JSON with no extra prose
#   - at least one representative command for every API resource group
#
# Usage: skill/telegram-usage/tests/run-cli-tests.sh

set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "${HERE}/../../.." && pwd)"
CLI="${HERE}/../scripts/telegram-cli.sh"
MOCK="${HERE}/mock_api.py"
PORT=8199
BASE_URL="http://127.0.0.1:${PORT}"

PASS=0
FAIL=0
MOCK_PID=""

cleanup() {
  [ -n "$MOCK_PID" ] && kill "$MOCK_PID" >/dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  FAIL=$((FAIL + 1))
  printf 'FAIL  %s\n' "$1"
  [ -n "${2:-}" ] && printf '      %s\n' "$2"
}

pass() {
  PASS=$((PASS + 1))
  printf 'PASS  %s\n' "$1"
}

# expect_exit DESC EXPECTED_CODE -- COMMAND...
# Runs the command, checks the exit code.
expect_exit() {
  local desc="$1" expected="$2"
  shift 2
  [ "$1" = "--" ] && shift
  local out actual
  out="$("$@" 2>/dev/null)"
  actual=$?
  if [ "$actual" -eq "$expected" ]; then
    pass "$desc (exit $actual)"
  else
    fail "$desc" "expected exit $expected, got $actual"
  fi
}

# expect_json DESC -- COMMAND...
# Runs the command (must exit 0) and verifies stdout is parseable JSON.
expect_json() {
  local desc="$1"
  shift
  [ "$1" = "--" ] && shift
  local out actual
  out="$("$@" 2>/dev/null)"
  actual=$?
  if [ "$actual" -ne 0 ]; then
    fail "$desc" "command exited $actual"
    return
  fi
  if printf '%s' "$out" | jq empty >/dev/null 2>&1; then
    pass "$desc (parseable JSON)"
  else
    fail "$desc" "stdout is not parseable JSON: ${out}"
  fi
}

# expect_json_field DESC EXPECTED JQ_FILTER -- COMMAND...
expect_json_field() {
  local desc="$1" expected="$2" filter="$3"
  shift 3
  [ "$1" = "--" ] && shift
  local out got
  out="$("$@" 2>/dev/null)"
  got="$(printf '%s' "$out" | jq -r "$filter" 2>/dev/null)"
  if [ "$got" = "$expected" ]; then
    pass "$desc ($filter == $expected)"
  else
    fail "$desc" "expected ${filter}=${expected}, got '${got}'"
  fi
}

# --- preconditions -----------------------------------------------------------
command -v jq >/dev/null 2>&1 || { echo "jq is required to run these tests" >&2; exit 2; }
command -v curl >/dev/null 2>&1 || { echo "curl is required to run these tests" >&2; exit 2; }
PYTHON="$(command -v python3 || command -v python)"
[ -n "$PYTHON" ] || { echo "python3 is required to run these tests" >&2; exit 2; }
[ -x "$CLI" ] || { echo "CLI not executable: $CLI" >&2; exit 2; }

# --- offline checks (no server needed) ---------------------------------------
echo "== Usage and offline checks =="

expect_exit "help exits 0" 0 -- "$CLI" help
expect_exit "no args exits 0" 0 -- "$CLI"
expect_exit "version exits 0" 0 -- "$CLI" version
expect_exit "unknown resource -> usage error 2" 2 -- "$CLI" bogus
expect_exit "unknown action -> usage error 2" 2 -- "$CLI" chats bogus
expect_exit "missing positional -> usage error 2" 2 -- "$CLI" chats get
expect_exit "missing required --json -> usage error 2" 2 -- "$CLI" messages send "@x"
expect_exit "invalid --json -> usage error 2" 2 -- "$CLI" messages send "@x" --json "not json"
expect_exit "empty --json -> usage error 2" 2 -- "$CLI" messages send "@x" --json ""
expect_exit "whitespace-only --json -> usage error 2" 2 -- "$CLI" messages send "@x" --json "   "
expect_exit "unknown option -> usage error 2" 2 -- "$CLI" chats list --bogus
expect_exit "non-integer --limit -> usage error 2" 2 -- "$CLI" chats list --limit abc
expect_exit "negative --limit -> usage error 2" 2 -- "$CLI" chats list --limit -5
expect_exit "invalid --format -> usage error 2" 2 -- "$CLI" chats list --format xml
expect_exit "non-integer folder_id -> usage error 2" 2 -- "$CLI" folders delete xyz

# Network errors: nothing is listening on this port.
expect_exit "unreachable API -> network error 3" 3 -- \
  env TELEGRAM_API_BASE_URL="http://127.0.0.1:1" TELEGRAM_CLI_TIMEOUT=3 "$CLI" health
expect_exit "unresolvable host -> network error 3" 3 -- \
  env TELEGRAM_API_BASE_URL="http://does-not-exist.invalid:8108" TELEGRAM_CLI_TIMEOUT=3 "$CLI" health

# File errors: a directory path cannot be a download basename.
expect_exit "bad --output target -> file error 4" 4 -- \
  "$CLI" media download "@x" 12 --output "/"
expect_exit "bad --output target (.) -> file error 4" 4 -- \
  "$CLI" media download "@x" 12 --output "."

# Dry-run never performs the action.
expect_json "dry-run send prints JSON preview" -- \
  "$CLI" messages send "@x" --json '{"text":"hi"}' --dry-run
expect_json_field "dry-run marks dry_run=true" "true" ".dry_run" -- \
  "$CLI" messages send "@x" --json '{"text":"hi"}' --dry-run

# harden.sh should be idempotent and should not print the generated token.
tmp_root="$(mktemp -d 2>/dev/null)"
if [ -n "$tmp_root" ]; then
  mkdir -p "${tmp_root}/skill/telegram-usage/scripts"
  cp "${ROOT}/harden.sh" "${tmp_root}/harden.sh"
  cp "${ROOT}/.env.example" "${tmp_root}/.env.example"
  cp "$CLI" "${tmp_root}/skill/telegram-usage/scripts/telegram-cli.sh"
  chmod +x "${tmp_root}/harden.sh" "${tmp_root}/skill/telegram-usage/scripts/telegram-cli.sh"
  harden_out="$(cd "$tmp_root" && ./harden.sh 2>&1)"
  first_key="$(grep -E '^API_KEY=' "${tmp_root}/.env" | tail -n 1 | cut -d= -f2-)"
  harden_out_second="$(cd "$tmp_root" && ./harden.sh 2>&1)"
  second_key="$(grep -E '^API_KEY=' "${tmp_root}/.env" | tail -n 1 | cut -d= -f2-)"
  env_count="$(grep -c '^API_KEY=' "${tmp_root}/.env")"
  cli_count="$(grep -c '^TELEGRAM_API_KEY=' "${tmp_root}/skill/telegram-usage/scripts/telegram-cli.sh")"
  if [ -n "$first_key" ] && [ -n "$second_key" ] \
    && [ "$env_count" -eq 1 ] && [ "$cli_count" -eq 1 ] \
    && ! printf '%s\n%s' "$harden_out" "$harden_out_second" | grep -F "$first_key" >/dev/null 2>&1 \
    && ! printf '%s\n%s' "$harden_out" "$harden_out_second" | grep -F "$second_key" >/dev/null 2>&1; then
    pass "harden.sh writes one API_KEY and one CLI default without printing secrets"
  else
    fail "harden.sh idempotence/secret check" "env_count=${env_count} cli_count=${cli_count}"
  fi
else
  fail "harden.sh temp workspace" "mktemp failed"
fi

# --- start the mock API ------------------------------------------------------
echo
echo "== Live checks against mock API =="

"$PYTHON" "$MOCK" "$PORT" >/dev/null 2>&1 &
MOCK_PID=$!

# Wait for the server to accept connections.
ready=0
for _ in $(seq 1 50); do
  if curl -s --max-time 1 "${BASE_URL}/health" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.1
done
if [ "$ready" -ne 1 ]; then
  echo "mock API did not start" >&2
  exit 1
fi

export TELEGRAM_API_BASE_URL="$BASE_URL"
export TELEGRAM_CLI_TIMEOUT=10

# JSON-mode output must be parseable JSON with no prose, for every group.
expect_json "health -> JSON" -- "$CLI" health
expect_json_field "health ok=true" "true" ".ok" -- "$CLI" health

expect_json "accounts list -> JSON" -- "$CLI" accounts list
expect_json "accounts me -> JSON" -- "$CLI" accounts me
expect_json "accounts connect -> JSON" -- "$CLI" accounts connect
expect_json "accounts disconnect -> JSON" -- "$CLI" accounts disconnect

expect_json "chats list -> JSON" -- "$CLI" chats list --limit 5
expect_json "chats get -> JSON" -- "$CLI" chats get "@example"
expect_json "chats create -> JSON" -- "$CLI" chats create --json '{"title":"X","type":"group"}'
expect_json "chats join -> JSON" -- "$CLI" chats join "@example"
expect_json "chats leave -> JSON" -- "$CLI" chats leave "@example"
expect_json "chats members -> JSON" -- "$CLI" chats members "@example"
expect_json "chats invite -> JSON" -- "$CLI" chats invite "@example" --json '{"users":["@a"]}'
expect_json "chats admins -> JSON" -- "$CLI" chats admins "@example" --json '{"user_ref":"@a"}'
expect_json "chats bans -> JSON" -- "$CLI" chats bans "@example" --json '{"user_ref":"@a"}'
expect_json "chats permissions -> JSON" -- "$CLI" chats permissions "@example" --json '{}'
expect_json "chats slow-mode -> JSON" -- "$CLI" chats slow-mode "@example" --json '{"seconds":30}'
expect_json "chats topics list -> JSON" -- "$CLI" chats topics "@example"
expect_json "chats topics create -> JSON" -- "$CLI" chats topics "@example" --json '{"title":"T"}'
expect_json "chats invite-links list -> JSON" -- "$CLI" chats invite-links "@example"
expect_json "chats invite-links create -> JSON" -- "$CLI" chats invite-links "@example" --json '{}'

expect_json "messages list -> JSON" -- "$CLI" messages list "@example"
expect_json "messages get -> JSON" -- "$CLI" messages get "@example" 5
expect_json "messages reactions -> JSON" -- "$CLI" messages reactions "@example" 5
expect_json_field "messages reactions exposes total_count" "2" ".data.total_count" -- \
  "$CLI" messages reactions "@example" 5
expect_json "messages context -> JSON" -- "$CLI" messages context "@example" 5 --radius 3
expect_json "messages search -> JSON" -- "$CLI" messages search "@example" "release plan"
expect_json_field "messages search includes reaction metadata" "4" ".data[0].reactions.total_count" -- \
  "$CLI" messages search "@example" "release plan"
expect_json "messages send -> JSON" -- "$CLI" messages send "@example" --json '{"text":"hi"}'
expect_json "messages reply -> JSON" -- "$CLI" messages reply "@example" 5 --json '{"text":"re"}'
expect_json "messages delete -> JSON" -- "$CLI" messages delete "@example" 5
expect_json "messages react -> JSON" -- "$CLI" messages react "@example" 5 --json '{"emoji":"thumbsup"}'
expect_json "messages unreact -> JSON" -- "$CLI" messages unreact "@example" 5
expect_json "messages read -> JSON" -- "$CLI" messages read "@example" --max-id 9
expect_json "messages link -> JSON" -- "$CLI" messages link "@example" 5

expect_json "contacts list -> JSON" -- "$CLI" contacts list
expect_json "contacts search -> JSON" -- "$CLI" contacts search "alice"
expect_json "contacts add -> JSON" -- "$CLI" contacts add --json '{"user_ref":"@a","first_name":"A"}'
expect_json "contacts delete -> JSON" -- "$CLI" contacts delete "@a"
expect_json "contacts block -> JSON" -- "$CLI" contacts block "@a"
expect_json "contacts unblock -> JSON" -- "$CLI" contacts unblock "@a"
expect_json "contacts chat -> JSON" -- "$CLI" contacts chat "@a"
expect_json "contacts recent-interactions -> JSON" -- "$CLI" contacts recent-interactions

expect_json "media upload -> JSON" -- "$CLI" media upload --json '{"path":"f.txt"}'
expect_json "media send -> JSON" -- "$CLI" media send "@example" --json '{"path":"f.txt"}'
expect_json "media inspect -> JSON" -- "$CLI" media inspect "@example" 5
expect_json "media download -> JSON" -- "$CLI" media download "@example" 5 --output note.txt

expect_json "profile me -> JSON" -- "$CLI" profile me

expect_json "folders list -> JSON" -- "$CLI" folders list
expect_json "folders create -> JSON" -- "$CLI" folders create --json '{"title":"F"}'
expect_json "folders update -> JSON" -- "$CLI" folders update 4 --json '{"title":"F2"}'
expect_json "folders reorder -> JSON" -- "$CLI" folders reorder --json '{"order":[0,4]}'
expect_json "folders delete -> JSON" -- "$CLI" folders delete 4

expect_json "drafts list -> JSON" -- "$CLI" drafts list
expect_json "drafts save -> JSON" -- "$CLI" drafts save "@example" --json '{"text":"d"}'
expect_json "drafts clear -> JSON" -- "$CLI" drafts clear "@example"

# --- API structured error -> exit 1 ------------------------------------------
# The mock returns a structured error envelope (ok=false, HTTP 404) for the
# special chat reference "__error__".
expect_exit "API structured error -> exit 1 (json mode)" 1 -- \
  "$CLI" chats get "__error__"
expect_exit "API structured error -> exit 1 (text mode)" 1 -- \
  "$CLI" chats get "__error__" --format text

# In JSON mode an API error still prints parseable JSON to stdout.
api_err_out="$("$CLI" chats get "__error__" 2>/dev/null)"
if printf '%s' "$api_err_out" | jq -e '.ok == false and .error.code != null' >/dev/null 2>&1; then
  pass "API error in JSON mode is parseable JSON with an error envelope"
else
  fail "API error JSON output" "not a parseable error envelope: ${api_err_out}"
fi

# In text mode an API error must not pollute stdout (it goes to stderr).
api_err_stdout="$("$CLI" chats get "__error__" --format text 2>/dev/null)"
if [ -z "$api_err_stdout" ]; then
  pass "API error in text mode keeps stdout clean"
else
  fail "API error text stdout" "unexpected stdout: ${api_err_stdout}"
fi

# text-mode success summary should still succeed (exit 0).
expect_exit "text mode success exits 0" 0 -- "$CLI" chats list --format text
expect_json_field "messages get includes reaction metadata" "2" ".data.reactions.total_count" -- \
  "$CLI" messages get "@example" 5

reaction_text="$("$CLI" messages list "@example" --format text 2>/dev/null)"
if printf '%s' "$reaction_text" | grep -F "reactions=2" >/dev/null 2>&1; then
  pass "text mode message list includes reaction total"
else
  fail "text mode message list reactions" "unexpected output: ${reaction_text}"
fi

search_text="$("$CLI" messages search "@example" "release plan" --format text 2>/dev/null)"
if printf '%s' "$search_text" | grep -F "reactions=4" >/dev/null 2>&1; then
  pass "text mode message search includes reaction total"
else
  fail "text mode message search reactions" "unexpected output: ${search_text}"
fi

# --- API key header support --------------------------------------------------
kill "$MOCK_PID" >/dev/null 2>&1 || true
wait "$MOCK_PID" 2>/dev/null || true
MOCK_PID=""

MOCK_API_KEY="mock-secret" "$PYTHON" "$MOCK" "$PORT" >/dev/null 2>&1 &
MOCK_PID=$!
ready=0
for _ in $(seq 1 50); do
  if curl -s --max-time 1 -H "X-API-Key: mock-secret" "${BASE_URL}/health" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.1
done
if [ "$ready" -eq 1 ]; then
  expect_json "auth mock accepts TELEGRAM_API_KEY header" -- \
    env TELEGRAM_API_KEY="mock-secret" "$CLI" health
  expect_exit "auth mock rejects missing TELEGRAM_API_KEY as API error" 1 -- \
    env TELEGRAM_API_KEY="" "$CLI" health
  expect_exit "auth mock rejects wrong TELEGRAM_API_KEY as API error" 1 -- \
    env TELEGRAM_API_KEY="wrong-secret" "$CLI" health
else
  fail "auth mock startup" "mock API did not restart with API key requirement"
fi

# --- results -----------------------------------------------------------------
echo
echo "== Results =="
printf 'passed: %d   failed: %d\n' "$PASS" "$FAIL"

if [ "$FAIL" -gt 0 ]; then
  exit 1
fi
exit 0
