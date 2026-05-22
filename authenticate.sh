#!/usr/bin/env bash
#
# Generate a Telethon StringSession using the project's Dockerized API runtime,
# write it to .env as TELEGRAM_SESSION, and print the resulting assignment.

set -euo pipefail

PROG="authenticate.sh"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ENV_FILE="${PROJECT_DIR}/.env"
ENV_EXAMPLE="${PROJECT_DIR}/.env.example"
DATA_DIR="${PROJECT_DIR}/data"

fail() {
  printf '%s: error: %s\n' "$PROG" "$1" >&2
  exit 1
}

require_tool() {
  command -v "$1" >/dev/null 2>&1 || fail "required tool not found: $1"
}

require_docker_compose() {
  require_tool docker
  docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required"
}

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

ensure_env_file() {
  if [ -f "$ENV_FILE" ]; then
    chmod 600 "$ENV_FILE"
    return
  fi

  [ -f "$ENV_EXAMPLE" ] || fail ".env is missing and .env.example was not found"
  cp "$ENV_EXAMPLE" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  printf '%s: created .env from .env.example.\n' "$PROG" >&2
}

require_credentials() {
  local app_id api_hash

  app_id="$(read_env_value TELEGRAM_APP_ID)"
  api_hash="$(read_env_value TELEGRAM_API_HASH)"

  [ -n "$app_id" ] || fail "TELEGRAM_APP_ID is not set in .env; fill it from my.telegram.org/apps and rerun"
  [ -n "$api_hash" ] || fail "TELEGRAM_API_HASH is not set in .env; fill it from my.telegram.org/apps and rerun"
}

write_env_session() {
  local env_file="$1" session="$2" tmp_file

  [ -n "$session" ] || fail "generated Telegram session was empty"

  tmp_file="$(mktemp "${env_file}.XXXXXX")" || fail "could not create temporary .env file"
  awk -v session="$session" '
    BEGIN { written = 0 }
    /^TELEGRAM_SESSION=/ {
      if (!written) {
        print "TELEGRAM_SESSION=" session
        written = 1
      }
      next
    }
    { print }
    END {
      if (!written) {
        print "TELEGRAM_SESSION=" session
      }
    }
  ' "$env_file" >"$tmp_file" || {
    rm -f "$tmp_file"
    fail "could not update .env"
  }

  mv "$tmp_file" "$env_file"
  chmod 600 "$env_file"
}

generate_session_file() {
  local host_output="$1" container_output="$2"

  docker compose run --rm --no-deps api python -c '
import os
import sys

from telethon.sessions import StringSession
from telethon.sync import TelegramClient

output_path = sys.argv[1]
api_id_raw = os.environ.get("TELEGRAM_APP_ID", "").strip()
api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()

if not api_id_raw or not api_hash:
    raise SystemExit("TELEGRAM_APP_ID and TELEGRAM_API_HASH must be set")

try:
    api_id = int(api_id_raw)
except ValueError as exc:
    raise SystemExit("TELEGRAM_APP_ID must be an integer") from exc

client = TelegramClient(StringSession(), api_id, api_hash)
try:
    client.start()
    session = client.session.save()
finally:
    client.disconnect()

if not session:
    raise SystemExit("Telethon returned an empty StringSession")

with open(output_path, "w", encoding="utf-8") as handle:
    handle.write(session + "\n")

print()
print("Session generated.")
' "$container_output"

  [ -s "$host_output" ] || fail "session output file was not created"
}

main() {
  local session_tmp session_tmp_name container_tmp session

  ensure_env_file
  require_credentials
  [ -t 0 ] || fail "interactive terminal required for Telegram login prompts"
  [ -t 1 ] || fail "interactive terminal required for Telegram login prompts"
  require_docker_compose

  mkdir -p "$DATA_DIR"
  session_tmp="$(mktemp "${DATA_DIR}/.telegram-session.XXXXXX")" || fail "could not create session temp file"
  chmod 600 "$session_tmp"
  trap 'rm -f "$session_tmp"' EXIT

  session_tmp_name="$(basename "$session_tmp")"
  container_tmp="/data/${session_tmp_name}"

  printf '%s: starting Telegram login in Docker. Follow the prompts in this terminal.\n' "$PROG" >&2
  generate_session_file "$session_tmp" "$container_tmp"

  session="$(tr -d '\r\n' <"$session_tmp")"
  write_env_session "$ENV_FILE" "$session"

  printf 'TELEGRAM_SESSION=%s\n' "$session"
  printf '\n%s: wrote TELEGRAM_SESSION to .env.\n' "$PROG" >&2
  printf '%s: restart or recreate the API container so it loads the updated .env.\n' "$PROG" >&2
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
