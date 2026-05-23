#!/usr/bin/env bash
#
# Enable optional local API hardening by generating an API key, writing it to
# .env for the Dockerized API, and baking it into the host CLI wrapper.

set -euo pipefail

PROG="harden.sh"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ENV_FILE="${PROJECT_DIR}/.env"
ENV_EXAMPLE="${PROJECT_DIR}/.env.example"
CLI_SCRIPT="${PROJECT_DIR}/skill/telegram-usage/scripts/telegram-cli.sh"

fail() {
  printf '%s: error: %s\n' "$PROG" "$1" >&2
  exit 1
}

generate_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
    return
  fi

  if [ -r /dev/urandom ] && command -v od >/dev/null 2>&1; then
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
    printf '\n'
    return
  fi

  fail "could not generate a random token; install openssl or provide /dev/urandom"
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

write_env_key() {
  local token="$1" tmp_file

  tmp_file="$(mktemp "${ENV_FILE}.XXXXXX")" || fail "could not create temporary .env file"
  awk -v token="$token" '
    BEGIN { written = 0 }
    /^API_KEY=/ {
      if (!written) {
        print "API_KEY=" token
        written = 1
      }
      next
    }
    { print }
    END {
      if (!written) {
        print "API_KEY=" token
      }
    }
  ' "$ENV_FILE" >"$tmp_file" || {
    rm -f "$tmp_file"
    fail "could not update .env"
  }

  mv "$tmp_file" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
}

write_cli_key() {
  local token="$1" tmp_file

  [ -f "$CLI_SCRIPT" ] || fail "CLI wrapper not found: ${CLI_SCRIPT}"

  tmp_file="$(mktemp "${CLI_SCRIPT}.XXXXXX")" \
    || fail "could not create temporary CLI file"
  awk -v token="$token" '
    BEGIN { written = 0 }
    /^TELEGRAM_API_KEY=/ {
      if (!written) {
        print "TELEGRAM_API_KEY=\"${TELEGRAM_API_KEY:-" token "}\""
        written = 1
      }
      next
    }
    { print }
    END {
      if (!written) {
        print "TELEGRAM_API_KEY=\"${TELEGRAM_API_KEY:-" token "}\""
      }
    }
  ' "$CLI_SCRIPT" >"$tmp_file" || {
    rm -f "$tmp_file"
    fail "could not update CLI wrapper"
  }

  chmod --reference="$CLI_SCRIPT" "$tmp_file" 2>/dev/null || chmod 755 "$tmp_file"
  mv "$tmp_file" "$CLI_SCRIPT"
}

main() {
  local token

  ensure_env_file
  token="$(generate_token)"
  [ -n "$token" ] || fail "generated API key was empty"

  write_env_key "$token"
  write_cli_key "$token"

  printf '%s: local API hardening enabled.\n' "$PROG"
  printf '%s: wrote API_KEY to .env and configured the CLI wrapper.\n' "$PROG"
  printf '%s: restart or recreate the API container so it loads the updated .env.\n' "$PROG"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
