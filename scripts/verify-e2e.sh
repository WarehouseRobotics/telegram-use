#!/usr/bin/env bash
#
# verify-e2e.sh - end-to-end verification for the Telegram Client API + CLI.
#
# This is the single command that exercises the whole system as a unit, per
# docs/testing-and-acceptance.md:
#
#   1. Offline automated test suite (API) via the Docker `test` stage.
#   2. Offline CLI acceptance suite against the stdlib mock API.
#   3. Docker build + bring-up of the real API stack.
#   4. Live HTTP checks against the running container: `/health`, `/openapi.json`
#      (OpenAPI validation), and `/docs`.
#   5. The host CLI driven against the running container for `health`.
#   6. Clean teardown of the stack.
#
# Every step is read-only and safe: it never performs a destructive or
# account-modifying Telegram operation. The only Telegram-touching call is
# `GET /health`, which is designed to work before credentials are configured
# and never returns secrets. Verification against a real Telegram account is a
# separate, human-driven checklist - see docs/smoke-test.md.
#
# Usage:
#   scripts/verify-e2e.sh [--skip-tests] [--skip-cli-tests] [--keep-up] [-h|--help]
#
# Options:
#   --skip-tests      Skip the offline API pytest suite (Docker `test` stage).
#   --skip-cli-tests  Skip the offline CLI acceptance suite.
#   --keep-up         Leave the API stack running after the live checks.
#   -h, --help        Print this help and exit.
#
# Environment:
#   API_PORT          Host port the API is published on (default 8108).
#   E2E_HEALTH_RETRIES  How many times to poll /health before failing (default 60).
#
# Exit codes:
#   0  every verification step passed.
#   1  a verification step failed.
#   2  a usage error or a missing prerequisite (docker, docker compose v2, curl).

set -u

# --- locations ---------------------------------------------------------------
# Resolve the script's real path so invocation via PATH or a symlink still
# locates the repo. `readlink -f` is GNU-only; the `|| echo "$0"` fallback keeps
# this working on macOS/BSD (where it degrades to the literal $0).
SELF="$(readlink -f "$0" 2>/dev/null || echo "$0")"
HERE="$(cd "$(dirname "$SELF")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"

# Safety net: if we did not land on the repo root, fail clearly instead of
# producing confusing `cd`/file-not-found errors further down.
if [ ! -f "$ROOT/docker-compose.yml" ]; then
  echo "verify-e2e: could not locate repo root; run as scripts/verify-e2e.sh from the repo" >&2
  exit 2
fi

CLI="${ROOT}/skill/telegram-usage/scripts/telegram-cli.sh"
CLI_TESTS="${ROOT}/skill/telegram-usage/tests/run-cli-tests.sh"
ENV_FILE="${ROOT}/.env"

API_PORT="${API_PORT:-8108}"
BASE_URL="http://localhost:${API_PORT}"
HEALTH_RETRIES="${E2E_HEALTH_RETRIES:-60}"
API_KEY="${API_KEY:-}"
CURL_API_KEY_HEADER=()

SKIP_TESTS=0
SKIP_CLI_TESTS=0
KEEP_UP=0

STEP_PASS=0
STEP_FAIL=0
STACK_STARTED=0

# --- .env helpers ------------------------------------------------------------
trim_env_value() {
  sed \
    -e 's/^[[:space:]]*//' \
    -e 's/[[:space:]]*$//' \
    -e 's/^"//' \
    -e 's/"$//' \
    -e "s/^'//" \
    -e "s/'$//"
}

read_env_value() {
  local key="$1" line value

  line="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 || true)"
  if [ -z "$line" ]; then
    printf ''
    return
  fi

  value="${line#*=}"
  printf '%s' "$value" | trim_env_value
}

if [ -z "$API_KEY" ]; then
  API_KEY="$(read_env_value API_KEY)"
fi
if [ -n "$API_KEY" ]; then
  CURL_API_KEY_HEADER=(-H "X-API-Key: ${API_KEY}")
fi

# --- output helpers ----------------------------------------------------------
heading() { printf '\n=== %s ===\n' "$1"; }

ok() {
  STEP_PASS=$((STEP_PASS + 1))
  printf 'PASS  %s\n' "$1"
}

bad() {
  STEP_FAIL=$((STEP_FAIL + 1))
  printf 'FAIL  %s\n' "$1"
  [ -n "${2:-}" ] && printf '      %s\n' "$2"
}

info() { printf '      %s\n' "$1"; }

curl_api() {
  curl ${CURL_API_KEY_HEADER[@]+"${CURL_API_KEY_HEADER[@]}"} "$@"
}

usage() {
  cat <<'EOF'
verify-e2e.sh - end-to-end verification for the Telegram Client API + CLI.

This is the single command that exercises the whole system as a unit, per
docs/testing-and-acceptance.md:

  1. Offline automated test suite (API) via the Docker `test` stage.
  2. Offline CLI acceptance suite against the stdlib mock API.
  3. Docker build + bring-up of the real API stack.
  4. Live HTTP checks against the running container: `/health`, `/openapi.json`
     (OpenAPI validation), and `/docs`.
  5. The host CLI driven against the running container for `health`.
  6. Clean teardown of the stack.

Every step is read-only and safe: it never performs a destructive or
account-modifying Telegram operation. The only Telegram-touching call is
`GET /health`, which is designed to work before credentials are configured
and never returns secrets. Verification against a real Telegram account is a
separate, human-driven checklist - see docs/smoke-test.md.

Usage:
  scripts/verify-e2e.sh [--skip-tests] [--skip-cli-tests] [--keep-up] [-h|--help]

Options:
  --skip-tests      Skip the offline API pytest suite (Docker `test` stage).
  --skip-cli-tests  Skip the offline CLI acceptance suite.
  --keep-up         Leave the API stack running after the live checks.
  -h, --help        Print this help and exit.

Environment:
  API_PORT            Host port the API is published on (default 8108).
  E2E_HEALTH_RETRIES  How many times to poll /health before failing (default 60).

Exit codes:
  0  every verification step passed.
  1  a verification step failed.
  2  a usage error or a missing prerequisite (docker, docker compose v2, curl).
EOF
}

# --- teardown ----------------------------------------------------------------
# Always bring the stack down on exit unless --keep-up was requested. We started
# it, so we own cleaning it up even if a later step fails.
teardown() {
  if [ "$STACK_STARTED" -eq 1 ] && [ "$KEEP_UP" -eq 0 ]; then
    heading "Teardown"
    if ( cd "$ROOT" && docker compose down >/dev/null 2>&1 ); then
      info "stack stopped (docker compose down)"
    else
      info "warning: 'docker compose down' reported an error"
    fi
  elif [ "$STACK_STARTED" -eq 1 ] && [ "$KEEP_UP" -eq 1 ]; then
    heading "Teardown"
    info "stack left running at ${BASE_URL} (--keep-up); stop it with: docker compose down"
  fi
}
trap teardown EXIT

# --- argument parsing --------------------------------------------------------
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-tests) SKIP_TESTS=1 ;;
    --skip-cli-tests) SKIP_CLI_TESTS=1 ;;
    --keep-up) KEEP_UP=1 ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'verify-e2e: unknown argument: %s\n\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# --- prerequisites -----------------------------------------------------------
heading "Prerequisites"
command -v docker >/dev/null 2>&1 || { echo "verify-e2e: docker is required" >&2; exit 2; }
command -v curl >/dev/null 2>&1 || { echo "verify-e2e: curl is required" >&2; exit 2; }
if ! docker compose version >/dev/null 2>&1; then
  echo "verify-e2e: 'docker compose' (v2) is required" >&2
  exit 2
fi
info "docker, docker compose, and curl are available"
info "API base URL: ${BASE_URL}"

# --- step 1: offline API test suite -----------------------------------------
heading "Step 1: offline API test suite (Docker 'test' stage)"
if [ "$SKIP_TESTS" -eq 1 ]; then
  info "skipped (--skip-tests)"
else
  if ( cd "$ROOT" && docker compose --profile test run --rm --build tests ); then
    ok "offline API pytest suite passed"
  else
    bad "offline API pytest suite" "docker compose --profile test run failed"
  fi
fi

# --- step 2: offline CLI acceptance suite ------------------------------------
heading "Step 2: offline CLI acceptance suite"
if [ "$SKIP_CLI_TESTS" -eq 1 ]; then
  info "skipped (--skip-cli-tests)"
elif [ ! -x "$CLI_TESTS" ]; then
  bad "offline CLI acceptance suite" "not executable: $CLI_TESTS"
else
  if "$CLI_TESTS"; then
    ok "offline CLI acceptance suite passed"
  else
    bad "offline CLI acceptance suite" "run-cli-tests.sh reported failures"
  fi
fi

# --- step 3: build and bring up the API stack --------------------------------
heading "Step 3: build and start the API stack"
if ( cd "$ROOT" && docker compose up -d --build ); then
  STACK_STARTED=1
  ok "docker compose up -d --build succeeded"
else
  bad "docker compose up" "could not build or start the api service"
fi

# --- step 4: live HTTP checks against the running container ------------------
heading "Step 4: live HTTP checks against ${BASE_URL}"
if [ "$STACK_STARTED" -ne 1 ]; then
  bad "live HTTP checks" "stack is not running; skipping"
else
  # 4a. Poll /health until the container is accepting requests.
  health_body=""
  ready=0
  for ((i = 0; i < HEALTH_RETRIES; i++)); do
    health_body="$(curl_api -fsS --max-time 5 "${BASE_URL}/health" 2>/dev/null)"
    if [ -n "$health_body" ]; then
      ready=1
      break
    fi
    sleep 1
  done

  if [ "$ready" -eq 1 ]; then
    ok "GET /health responded over HTTP"
  else
    bad "GET /health" "no response after ${HEALTH_RETRIES}s; recent api logs:"
    ( cd "$ROOT" && docker compose logs --tail 30 api 2>&1 ) | sed 's/^/      /'
  fi

  # 4b. /health body must be a success envelope with safe status fields.
  if [ "$ready" -eq 1 ]; then
    if command -v jq >/dev/null 2>&1; then
      if printf '%s' "$health_body" \
        | jq -e '.ok == true and .data.status == "ok" and (.data.api_version | length > 0)' \
          >/dev/null 2>&1; then
        ok "/health returns a well-formed success envelope"
      else
        bad "/health envelope" "unexpected body: ${health_body}"
      fi
      # The /health payload must never leak secret-bearing field names.
      if printf '%s' "$health_body" \
        | jq -e 'tostring | ascii_downcase | (contains("api_hash") or contains("session_string")) | not' \
          >/dev/null 2>&1; then
        ok "/health body exposes no secret-bearing fields"
      else
        bad "/health secrets" "secret-like field name present in body"
      fi
    else
      # Fall back to a substring check when jq is unavailable on the host.
      case "$health_body" in
        *'"ok":true'*|*'"ok": true'*) ok "/health body looks like a success envelope (no jq)" ;;
        *) bad "/health envelope" "unexpected body: ${health_body}" ;;
      esac
    fi
  fi

  # 4c. OpenAPI schema must be served and look like a 3.x document.
  openapi_body="$(curl_api -fsS --max-time 10 "${BASE_URL}/openapi.json" 2>/dev/null)"
  if [ -n "$openapi_body" ]; then
    if command -v jq >/dev/null 2>&1; then
      if printf '%s' "$openapi_body" \
        | jq -e '(.openapi | startswith("3.")) and (.paths["/health"] != null)' \
          >/dev/null 2>&1; then
        ok "GET /openapi.json serves a 3.x schema that documents /health"
      else
        bad "OpenAPI schema" "missing version or /health path"
      fi
    else
      case "$openapi_body" in
        *'"openapi"'*'"3.'*) ok "GET /openapi.json serves an OpenAPI schema (no jq)" ;;
        *) bad "OpenAPI schema" "unexpected body" ;;
      esac
    fi
  else
    bad "GET /openapi.json" "no response from ${BASE_URL}/openapi.json"
  fi

  # 4d. The interactive docs page must be served.
  if curl_api -fsS --max-time 10 "${BASE_URL}/docs" >/dev/null 2>&1; then
    ok "GET /docs serves the interactive API docs"
  else
    bad "GET /docs" "no response from ${BASE_URL}/docs"
  fi
fi

# --- step 5: drive the host CLI against the running container ----------------
heading "Step 5: host CLI against the running API"
if [ "$STACK_STARTED" -ne 1 ]; then
  bad "host CLI check" "stack is not running; skipping"
elif [ ! -x "$CLI" ]; then
  bad "host CLI check" "not executable: $CLI"
else
  # Only the read-only `health` command is exercised here. It proves the
  # documented host -> CLI -> HTTP -> container path works end to end without
  # touching the Telegram account.
  cli_out="$(TELEGRAM_API_BASE_URL="$BASE_URL" TELEGRAM_CLI_TIMEOUT=15 "$CLI" health 2>/dev/null)"
  cli_rc=$?
  if [ "$cli_rc" -ne 0 ]; then
    bad "telegram-cli.sh health" "exited ${cli_rc} against ${BASE_URL}"
  elif command -v jq >/dev/null 2>&1; then
    if printf '%s' "$cli_out" | jq -e '.ok == true' >/dev/null 2>&1; then
      ok "telegram-cli.sh health reached the running API and returned ok=true"
    else
      bad "telegram-cli.sh health" "output is not an ok envelope: ${cli_out}"
    fi
  else
    # Defensive only: telegram-cli.sh already hard-requires jq, so reaching
    # this branch means the CLI step above would itself have failed first.
    case "$cli_out" in
      *'"ok":true'*|*'"ok": true'*) ok "telegram-cli.sh health reached the running API (no jq)" ;;
      *) bad "telegram-cli.sh health" "unexpected output: ${cli_out}" ;;
    esac
  fi
fi

# --- results -----------------------------------------------------------------
heading "Results"
printf 'passed: %d   failed: %d\n' "$STEP_PASS" "$STEP_FAIL"

if [ "$STEP_FAIL" -gt 0 ]; then
  printf '\nend-to-end verification FAILED\n'
  exit 1
fi
printf '\nend-to-end verification PASSED\n'
printf 'Next: for a real Telegram account, follow docs/smoke-test.md.\n'
exit 0
