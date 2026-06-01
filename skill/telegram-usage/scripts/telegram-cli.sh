#!/usr/bin/env bash
#
# telegram-cli.sh - host-side wrapper around the Dockerized Telegram API.
#
# This script is NOT containerized. It runs on the host and talks to the local
# API over HTTP (default http://localhost:8108). It never reads Telegram API
# credentials directly - credentials belong to the Dockerized API environment.
#
# See docs/cli-spec.md for the full contract.
#
# Environment:
#   TELEGRAM_API_BASE_URL  API base URL              (default http://localhost:8108)
#   TELEGRAM_API_KEY       optional local API key    (default empty)
#   TELEGRAM_ACCOUNT       default account label     (default default)
#   TELEGRAM_OUTPUT        json | text               (default json)
#   TELEGRAM_CLI_TIMEOUT   request timeout, seconds  (default 30)
#
# Exit codes:
#   0  request succeeded and API returned success
#   1  API returned a structured error
#   2  CLI argument or usage error
#   3  API unavailable or network timeout
#   4  local file error (missing upload path / unwritable download path)

set -eu

# --- exit code constants ------------------------------------------------------
EX_OK=0
EX_API_ERROR=1
EX_USAGE=2
EX_NETWORK=3
EX_FILE=4

# --- configuration ------------------------------------------------------------
API_BASE_URL="${TELEGRAM_API_BASE_URL:-http://localhost:8108}"
# Managed by harden.sh. Keep this assignment on one line.
TELEGRAM_API_KEY="${TELEGRAM_API_KEY:-0a0779d5cd39ff25eb513c22438c4e469d1f014853f2aab2ee7fe700088b9c0d}"
DEFAULT_ACCOUNT="${TELEGRAM_ACCOUNT:-default}"
OUTPUT_FORMAT="${TELEGRAM_OUTPUT:-json}"
CLI_TIMEOUT="${TELEGRAM_CLI_TIMEOUT:-30}"

PROG="telegram-cli.sh"

# strip a trailing slash from the base URL so path joins stay clean
API_BASE_URL="${API_BASE_URL%/}"

# -----------------------------------------------------------------------------
# Diagnostics
# -----------------------------------------------------------------------------

# usage_error MESSAGE -> print to stderr and exit 2
usage_error() {
  printf '%s: error: %s\n' "$PROG" "$1" >&2
  printf 'Run "%s help" for usage.\n' "$PROG" >&2
  exit "$EX_USAGE"
}

# file_error MESSAGE -> print to stderr and exit 4
file_error() {
  printf '%s: file error: %s\n' "$PROG" "$1" >&2
  exit "$EX_FILE"
}

# network_error MESSAGE -> print to stderr and exit 3
network_error() {
  printf '%s: network error: %s\n' "$PROG" "$1" >&2
  exit "$EX_NETWORK"
}

# -----------------------------------------------------------------------------
# Dependency checks
# -----------------------------------------------------------------------------
require_tool() {
  command -v "$1" >/dev/null 2>&1 || usage_error "required tool not found: $1"
}

# -----------------------------------------------------------------------------
# Help
# -----------------------------------------------------------------------------
print_help() {
  cat <<'EOF'
telegram-cli.sh - host-side wrapper for the local Telegram API

USAGE
  telegram-cli.sh <resource> <action> [arguments...] [options]
  telegram-cli.sh help
  telegram-cli.sh version

OPTIONS
  --json BODY          JSON request body, passed to the API verbatim
  --format json|text   output format (default: json)
  --account LABEL      account label (default: $TELEGRAM_ACCOUNT or "default")
  --limit N            page size for list/search commands
  --offset N           page offset for list commands
  --dry-run            preview a destructive action without performing it
  -h, --help           show this help

ENVIRONMENT
  TELEGRAM_API_BASE_URL  API base URL             (default http://localhost:8108)
  TELEGRAM_API_KEY       optional local API key    (default empty)
  TELEGRAM_ACCOUNT       default account label    (default default)
  TELEGRAM_OUTPUT        json | text              (default json)
  TELEGRAM_CLI_TIMEOUT   request timeout, seconds (default 30)

RESOURCES AND ACTIONS

  health
    health                                   API liveness and safe config

  accounts
    accounts list                            configured accounts
    accounts me                              authenticated account info
    accounts connect                         connect the Telethon client
    accounts disconnect                      disconnect the Telethon client

  chats
    chats list [--limit N] [--offset N]      list dialogs
    chats get <chat>                         chat metadata
    chats create --json BODY                 create a group/channel
    chats join <chat>                        join a chat
    chats leave <chat>                       leave a chat
    chats members <chat> [--limit N]         list members
    chats invite <chat> --json BODY          invite users
    chats admins <chat> --json BODY          add/update admin rights
    chats bans <chat> --json BODY            ban or restrict a user
    chats permissions <chat> --json BODY     set default permissions
    chats slow-mode <chat> --json BODY       set slow mode
    chats topics <chat> [--json BODY]        list or create forum topics
    chats invite-links <chat> [--json BODY]  list or create invite links

  messages
    messages list <chat> [--limit N]         recent messages
    messages get <chat> <message_id>         inspect one message
    messages reactions <chat> <message_id>   inspect reaction counts
    messages context <chat> <message_id>     messages around a target
                       [--radius N]            (--before/--after are aliases
                                                for --radius)
    messages search <chat> <query>           search messages
    messages send <chat> --json BODY         send a message
    messages reply <chat> <message_id>       reply to a message
                       --json BODY
    messages delete <chat> <message_id>      delete a message
    messages react <chat> <message_id>       set a reaction
                       --json BODY
    messages unreact <chat> <message_id>     clear a reaction
    messages read <chat> [--max-id N]        mark messages read
    messages link <chat> <message_id>        get a message link

  contacts
    contacts list [--limit N] [--offset N]   list contacts
    contacts search <query> [--limit N]      search known users
    contacts add --json BODY                 add a contact
    contacts delete <user>                   delete a contact
    contacts block <user>                    block a user
    contacts unblock <user>                  unblock a user
    contacts chat <user>                     direct chat metadata
    contacts recent-interactions             recent direct chats
                       [--limit N]

  media
    media upload --json BODY                 register a local file path
    media send <chat> --json BODY            send media to a chat
    media inspect <chat> <message_id>        inspect message media
    media download <chat> <message_id>       download message media
                       [--output NAME]

  profile
    profile me                               authenticated account profile

  folders
    folders list                             list dialog folders
    folders create --json BODY               create a folder
    folders update <folder_id> --json BODY   update a folder
    folders reorder --json BODY              reorder folders
    folders delete <folder_id>               delete a folder

  drafts
    drafts list                              list saved drafts
    drafts save <chat> --json BODY           save a draft in a chat
    drafts clear <chat>                      clear a chat's draft

EXAMPLES
  telegram-cli.sh health
  telegram-cli.sh accounts list
  telegram-cli.sh chats list --limit 25
  telegram-cli.sh chats get "@example"
  telegram-cli.sh messages search "@example" "release plan"
  telegram-cli.sh messages send "@example" --json '{"text":"Thanks."}'

SAFETY
  Destructive or externally visible commands (send, delete, leave, invite,
  ban, permission and folder changes) should be confirmed with the human
  first. Use --dry-run to preview such a command without performing it.

EXIT CODES
  0 success   1 API error   2 usage error   3 network error   4 file error
EOF
}

# -----------------------------------------------------------------------------
# HTTP layer
# -----------------------------------------------------------------------------
#
# api_request METHOD PATH [BODY]
#   Performs an HTTP request against the API. PATH must already include any
#   query string. On success it prints the response body and returns; on a
#   network failure it exits 3; on an API error envelope it prints/handles per
#   output mode and exits 1. The HTTP status is captured to decide success.
#
HTTP_STATUS=""
RESPONSE_BODY=""

api_request() {
  local method="$1" path="$2" body="${3:-}"
  local url="${API_BASE_URL}${path}"
  local tmp_body curl_status raw
  local auth_args=()

  if [ -n "$TELEGRAM_API_KEY" ]; then
    auth_args=(--header "X-API-Key: ${TELEGRAM_API_KEY}")
  fi

  tmp_body="$(mktemp 2>/dev/null)" || network_error "could not create temp file"
  # shellcheck disable=SC2064
  trap "rm -f '$tmp_body'" RETURN

  set +e
  if [ -n "$body" ]; then
    raw="$(curl --silent --show-error \
      --connect-timeout "$CLI_TIMEOUT" --max-time "$CLI_TIMEOUT" \
      --request "$method" \
      --header 'Content-Type: application/json' \
      --header 'Accept: application/json' \
      ${auth_args[@]+"${auth_args[@]}"} \
      --data "$body" \
      --output "$tmp_body" \
      --write-out '%{http_code}' \
      "$url" 2>/dev/null)"
    curl_status=$?
  else
    raw="$(curl --silent --show-error \
      --connect-timeout "$CLI_TIMEOUT" --max-time "$CLI_TIMEOUT" \
      --request "$method" \
      --header 'Accept: application/json' \
      ${auth_args[@]+"${auth_args[@]}"} \
      --output "$tmp_body" \
      --write-out '%{http_code}' \
      "$url" 2>/dev/null)"
    curl_status=$?
  fi
  set -e

  if [ "$curl_status" -ne 0 ]; then
    case "$curl_status" in
      28) network_error "request to ${url} timed out after ${CLI_TIMEOUT}s" ;;
      6)  network_error "could not resolve host for ${url}" ;;
      7)  network_error "could not connect to ${url} (is the API running? try: docker compose up -d)" ;;
      *)  network_error "request to ${url} failed (curl exit ${curl_status})" ;;
    esac
  fi

  HTTP_STATUS="$raw"
  RESPONSE_BODY="$(cat "$tmp_body")"
}

# -----------------------------------------------------------------------------
# Response handling
# -----------------------------------------------------------------------------
#
# emit_response - prints RESPONSE_BODY per the chosen output format and exits
# with the right code based on HTTP_STATUS and the response envelope.
#
emit_response() {
  local ok

  # Defensive: curl always returns a 3-digit code, but guard the arithmetic
  # tests below so a non-numeric status can never abort the script under set -e.
  case "$HTTP_STATUS" in
    ''|*[!0-9]*) HTTP_STATUS=0 ;;
  esac

  # An empty body with a 2xx is treated as a bare success.
  if [ -z "$RESPONSE_BODY" ]; then
    if [ "$HTTP_STATUS" -ge 200 ] && [ "$HTTP_STATUS" -lt 300 ]; then
      [ "$OUTPUT_FORMAT" = "json" ] && printf '{"ok":true}\n'
      exit "$EX_OK"
    fi
    network_error "empty response from API (HTTP ${HTTP_STATUS})"
  fi

  # Determine success from the envelope's "ok" field; fall back to HTTP status.
  ok="$(printf '%s' "$RESPONSE_BODY" | jq -r 'if type=="object" and has("ok") then .ok else "unknown" end' 2>/dev/null || printf 'unknown')"

  if [ "$ok" = "unknown" ]; then
    # Body is not the expected envelope; trust the HTTP status.
    if [ "$HTTP_STATUS" -ge 200 ] && [ "$HTTP_STATUS" -lt 300 ]; then
      ok="true"
    else
      ok="false"
    fi
  fi

  if [ "$ok" = "true" ]; then
    if [ "$OUTPUT_FORMAT" = "json" ]; then
      printf '%s\n' "$RESPONSE_BODY" | jq '.' 2>/dev/null || printf '%s\n' "$RESPONSE_BODY"
    else
      format_text_success
    fi
    exit "$EX_OK"
  fi

  # API returned a structured error envelope.
  if [ "$OUTPUT_FORMAT" = "json" ]; then
    # JSON mode: machine-readable output goes to stdout.
    printf '%s\n' "$RESPONSE_BODY" | jq '.' 2>/dev/null || printf '%s\n' "$RESPONSE_BODY"
  else
    # Text mode: errors go to stderr.
    format_text_error
  fi
  exit "$EX_API_ERROR"
}

# format_text_success - concise human summary of a success envelope.
format_text_success() {
  printf '%s' "$RESPONSE_BODY" | jq -r '
    def reaction_label:
      if .emoji != null then .emoji
      elif .custom_emoji_id != null then ("custom:" + (.custom_emoji_id | tostring))
      else .type
      end;
    def reaction_summary:
      if (.reactions // null) == null then empty
      elif ((.reactions.total_count // 0) | tonumber) == 0 then empty
      else
        " reactions=" + ((.reactions.total_count // 0) | tostring) +
        (if ((.reactions.counts // []) | length) > 0 then
          " [" + ((.reactions.counts // []) | map((reaction_label | tostring) + ":" + (.count | tostring)) | join(",")) + "]"
        else "" end)
      end;
    if (.data | type) == "array" then
      "ok (\(.data | length) item(s))",
      (.meta // {} | if (.limit != null) then "  page: limit=\(.limit) offset=\(.offset // 0) has_more=\(.has_more // false)" else empty end),
      (.data[] |
        "- " + ([ (.id // .message_id // .user_id // .chat_id // empty | tostring),
                  (.title // .display_name // .username // .name // .text // .action // empty) ]
                | map(select(. != "" and . != null)) | join(" ")) + reaction_summary)
    elif (.data | type) == "object" then
      "ok",
      (.data | to_entries[] | "  \(.key): \(.value | if type=="object" or type=="array" then tojson else tostring end)")
    else
      "ok",
      ("  data: " + (.data | tojson))
    end
  ' 2>/dev/null || printf '%s\n' "$RESPONSE_BODY"
}

# format_text_error - concise human summary of an error envelope, to stderr.
format_text_error() {
  {
    printf '%s: API error\n' "$PROG"
    printf '%s' "$RESPONSE_BODY" | jq -r '
      .error // {} |
      "  code: \(.code // "unknown")",
      "  message: \(.message // "no message")",
      (if (.details // {} | length) > 0 then "  details: \(.details | tojson)" else empty end)
    ' 2>/dev/null || printf '  %s\n' "$RESPONSE_BODY"
  } >&2
}

# emit_message_reactions - print only a message's aggregate reaction counts.
emit_message_reactions() {
  local chat_ref="$1" message_id="$2" ok

  ok="$(printf '%s' "$RESPONSE_BODY" | jq -r 'if type=="object" and has("ok") then .ok else "unknown" end' 2>/dev/null || printf 'unknown')"
  if [ "$ok" != "true" ]; then
    emit_response
  fi

  if [ "$OUTPUT_FORMAT" = "json" ]; then
    printf '%s' "$RESPONSE_BODY" | jq --arg chat_ref "$chat_ref" --arg message_id "$message_id" '
      {
        ok: true,
        account: (.account // null),
        data: (.data.reactions // {counts: [], total_count: 0, sanitized: true}),
        meta: {
          chat_ref: $chat_ref,
          message_id: ($message_id | tonumber? // $message_id)
        }
      }
    ' 2>/dev/null || printf '%s\n' "$RESPONSE_BODY"
  else
    printf '%s' "$RESPONSE_BODY" | jq -r '
      (.data.reactions // {counts: [], total_count: 0}) as $r |
      "ok",
      "  total_count: \($r.total_count // 0)",
      (($r.counts // [])[]? |
        "  - " +
        (if .emoji != null then .emoji
         elif .custom_emoji_id != null then "custom:" + (.custom_emoji_id | tostring)
         else .type end) +
        ": " + (.count | tostring))
    ' 2>/dev/null || printf '%s\n' "$RESPONSE_BODY"
  fi
  exit "$EX_OK"
}

# -----------------------------------------------------------------------------
# Argument helpers
# -----------------------------------------------------------------------------

# urlencode STRING - percent-encode a single value for safe use in a URL.
urlencode() {
  jq -rn --arg v "$1" '$v|@uri'
}

# validate_json STRING - exit 2 if the value is empty or not valid JSON.
validate_json() {
  # An empty or whitespace-only body would otherwise pass "jq empty" silently
  # and be sent as a bodyless request; reject it locally with a clear message.
  case "$1" in
    *[![:space:]]*) ;;
    *) usage_error "--json value is empty" ;;
  esac
  printf '%s' "$1" | jq empty 2>/dev/null \
    || usage_error "--json value is not valid JSON"
}

# require_positional NAME VALUE - exit 2 when a required positional is missing.
require_positional() {
  [ -n "${2:-}" ] || usage_error "missing required argument: $1"
}

# -----------------------------------------------------------------------------
# Global option parsing
#
# Positionals are collected into POS_ARGS; recognized options are split out so
# resource handlers see a clean positional list. Unknown options fail fast.
# -----------------------------------------------------------------------------
POS_ARGS=()
OPT_JSON=""
OPT_JSON_SET=0
OPT_ACCOUNT="$DEFAULT_ACCOUNT"
OPT_LIMIT=""
OPT_OFFSET=""
OPT_RADIUS=""
OPT_MAX_ID=""
OPT_OUTPUT=""
OPT_OUTPUT_PATH=""
OPT_DRY_RUN=0

parse_options() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --json)
        [ "$#" -ge 2 ] || usage_error "--json requires a value"
        OPT_JSON="$2"; OPT_JSON_SET=1; shift 2 ;;
      --json=*)
        OPT_JSON="${1#--json=}"; OPT_JSON_SET=1; shift ;;
      --format)
        [ "$#" -ge 2 ] || usage_error "--format requires a value"
        OPT_OUTPUT="$2"; shift 2 ;;
      --format=*)
        OPT_OUTPUT="${1#--format=}"; shift ;;
      --account)
        [ "$#" -ge 2 ] || usage_error "--account requires a value"
        OPT_ACCOUNT="$2"; shift 2 ;;
      --account=*)
        OPT_ACCOUNT="${1#--account=}"; shift ;;
      --limit)
        [ "$#" -ge 2 ] || usage_error "--limit requires a value"
        OPT_LIMIT="$2"; shift 2 ;;
      --limit=*)
        OPT_LIMIT="${1#--limit=}"; shift ;;
      --offset)
        [ "$#" -ge 2 ] || usage_error "--offset requires a value"
        OPT_OFFSET="$2"; shift 2 ;;
      --offset=*)
        OPT_OFFSET="${1#--offset=}"; shift ;;
      --radius)
        [ "$#" -ge 2 ] || usage_error "--radius requires a value"
        OPT_RADIUS="$2"; shift 2 ;;
      --radius=*)
        OPT_RADIUS="${1#--radius=}"; shift ;;
      --before|--after)
        # aliases for the context window radius (docs/skill-spec.md example)
        [ "$#" -ge 2 ] || usage_error "$1 requires a value"
        OPT_RADIUS="$2"; shift 2 ;;
      --before=*|--after=*)
        OPT_RADIUS="${1#*=}"; shift ;;
      --max-id)
        [ "$#" -ge 2 ] || usage_error "--max-id requires a value"
        OPT_MAX_ID="$2"; shift 2 ;;
      --max-id=*)
        OPT_MAX_ID="${1#--max-id=}"; shift ;;
      --output)
        [ "$#" -ge 2 ] || usage_error "--output requires a value"
        OPT_OUTPUT_PATH="$2"; shift 2 ;;
      --output=*)
        OPT_OUTPUT_PATH="${1#--output=}"; shift ;;
      --dry-run)
        OPT_DRY_RUN=1; shift ;;
      -h|--help)
        print_help; exit "$EX_OK" ;;
      --)
        shift
        while [ "$#" -gt 0 ]; do POS_ARGS+=("$1"); shift; done
        break ;;
      --*)
        usage_error "unknown option: $1" ;;
      *)
        POS_ARGS+=("$1"); shift ;;
    esac
  done

  # Apply --format override and validate it.
  if [ -n "$OPT_OUTPUT" ]; then
    OUTPUT_FORMAT="$OPT_OUTPUT"
  fi
  case "$OUTPUT_FORMAT" in
    json|text) ;;
    *) usage_error "invalid output format: ${OUTPUT_FORMAT} (expected json or text)" ;;
  esac

  # Validate numeric options up front so we fail before any HTTP call.
  # Only non-negative integers are accepted; a stray '-' must fail locally.
  for pair in "limit:$OPT_LIMIT" "offset:$OPT_OFFSET" "radius:$OPT_RADIUS" "max-id:$OPT_MAX_ID"; do
    name="${pair%%:*}"; val="${pair#*:}"
    if [ -n "$val" ]; then
      case "$val" in
        ''|*[!0-9]*) usage_error "--${name} must be a non-negative integer" ;;
      esac
    fi
  done

  # Validate the request body JSON before any HTTP call.
  if [ "$OPT_JSON_SET" -eq 1 ]; then
    validate_json "$OPT_JSON"
  fi
}

# build_query - assemble a query string from account/limit/offset and any
# extra "key=value" pairs passed as arguments. Values are URL-encoded.
build_query() {
  local qs="account=$(urlencode "$OPT_ACCOUNT")"
  [ -n "$OPT_LIMIT" ]  && qs="${qs}&limit=$(urlencode "$OPT_LIMIT")"
  [ -n "$OPT_OFFSET" ] && qs="${qs}&offset=$(urlencode "$OPT_OFFSET")"
  local pair
  for pair in "$@"; do
    [ -n "$pair" ] && qs="${qs}&${pair}"
  done
  printf '%s' "$qs"
}

# require_body - exit 2 when an action needs a --json body but none was given.
require_body() {
  [ "$OPT_JSON_SET" -eq 1 ] || usage_error "$1 requires a --json BODY argument"
}

# guard_destructive - honor --dry-run for externally visible actions.
guard_destructive() {
  if [ "$OPT_DRY_RUN" -eq 1 ]; then
    if [ "$OUTPUT_FORMAT" = "json" ]; then
      jq -nc --arg action "$1" --arg method "$2" --arg path "$3" \
        --argjson body "${4:-null}" \
        '{ok:true,dry_run:true,action:$action,request:{method:$method,path:$path,body:$body}}'
    else
      printf 'dry-run: would %s\n  %s %s%s\n' "$1" "$2" "$API_BASE_URL" "$3" >&2
      [ -n "${4:-}" ] && printf '  body: %s\n' "$4" >&2
    fi
    exit "$EX_OK"
  fi
}

# -----------------------------------------------------------------------------
# Resource handlers
#
# Each handler reads from POS_ARGS (positionals after the resource+action) and
# OPT_* globals, builds a request, and calls api_request + emit_response.
# -----------------------------------------------------------------------------

cmd_health() {
  api_request GET "/health"
  emit_response
}

cmd_accounts() {
  local action="${1:-}"
  case "$action" in
    list)
      api_request GET "/accounts"
      emit_response ;;
    me)
      api_request GET "/accounts/$(urlencode "$OPT_ACCOUNT")/me"
      emit_response ;;
    connect)
      api_request POST "/accounts/$(urlencode "$OPT_ACCOUNT")/connect"
      emit_response ;;
    disconnect)
      api_request POST "/accounts/$(urlencode "$OPT_ACCOUNT")/disconnect"
      emit_response ;;
    "") usage_error "accounts requires an action (list|me|connect|disconnect)" ;;
    *)  usage_error "unknown accounts action: $action" ;;
  esac
}

cmd_chats() {
  local action="${1:-}" chat="${2:-}" enc
  case "$action" in
    list)
      api_request GET "/chats?$(build_query)"
      emit_response ;;
    get)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}?$(build_query)"
      emit_response ;;
    create)
      require_body "chats create"
      guard_destructive "create a chat" POST "/chats?$(build_query)" "$OPT_JSON"
      api_request POST "/chats?$(build_query)" "$OPT_JSON"
      emit_response ;;
    join)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      guard_destructive "join chat ${chat}" POST "/chats/${enc}/join?$(build_query)" "${OPT_JSON:-}"
      api_request POST "/chats/${enc}/join?$(build_query)" "${OPT_JSON:-}"
      emit_response ;;
    leave)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      guard_destructive "leave chat ${chat}" POST "/chats/${enc}/leave?$(build_query)" "${OPT_JSON:-}"
      api_request POST "/chats/${enc}/leave?$(build_query)" "${OPT_JSON:-}"
      emit_response ;;
    members)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/members?$(build_query)"
      emit_response ;;
    invite)
      require_positional "chat" "$chat"
      require_body "chats invite"
      enc="$(urlencode "$chat")"
      guard_destructive "invite users to ${chat}" POST "/chats/${enc}/invite?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/invite?$(build_query)" "$OPT_JSON"
      emit_response ;;
    admins)
      require_positional "chat" "$chat"
      require_body "chats admins"
      enc="$(urlencode "$chat")"
      guard_destructive "update admins on ${chat}" POST "/chats/${enc}/admins?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/admins?$(build_query)" "$OPT_JSON"
      emit_response ;;
    bans)
      require_positional "chat" "$chat"
      require_body "chats bans"
      enc="$(urlencode "$chat")"
      guard_destructive "ban/restrict a user in ${chat}" POST "/chats/${enc}/bans?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/bans?$(build_query)" "$OPT_JSON"
      emit_response ;;
    permissions)
      require_positional "chat" "$chat"
      require_body "chats permissions"
      enc="$(urlencode "$chat")"
      guard_destructive "change permissions on ${chat}" PATCH "/chats/${enc}/permissions?$(build_query)" "$OPT_JSON"
      api_request PATCH "/chats/${enc}/permissions?$(build_query)" "$OPT_JSON"
      emit_response ;;
    slow-mode)
      require_positional "chat" "$chat"
      require_body "chats slow-mode"
      enc="$(urlencode "$chat")"
      guard_destructive "change slow mode on ${chat}" PATCH "/chats/${enc}/slow-mode?$(build_query)" "$OPT_JSON"
      api_request PATCH "/chats/${enc}/slow-mode?$(build_query)" "$OPT_JSON"
      emit_response ;;
    topics)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      if [ "$OPT_JSON_SET" -eq 1 ]; then
        guard_destructive "create a topic in ${chat}" POST "/chats/${enc}/topics?$(build_query)" "$OPT_JSON"
        api_request POST "/chats/${enc}/topics?$(build_query)" "$OPT_JSON"
      else
        api_request GET "/chats/${enc}/topics?$(build_query)"
      fi
      emit_response ;;
    invite-links)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      if [ "$OPT_JSON_SET" -eq 1 ]; then
        guard_destructive "create an invite link for ${chat}" POST "/chats/${enc}/invite-links?$(build_query)" "$OPT_JSON"
        api_request POST "/chats/${enc}/invite-links?$(build_query)" "$OPT_JSON"
      else
        api_request GET "/chats/${enc}/invite-links?$(build_query)"
      fi
      emit_response ;;
    "") usage_error "chats requires an action (list|get|create|join|leave|members|invite|admins|bans|permissions|slow-mode|topics|invite-links)" ;;
    *)  usage_error "unknown chats action: $action" ;;
  esac
}

cmd_messages() {
  local action="${1:-}" chat="${2:-}" arg3="${3:-}" enc qarg
  case "$action" in
    list)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages?$(build_query)"
      emit_response ;;
    get)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages/$(urlencode "$arg3")?$(build_query)"
      emit_response ;;
    reactions)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages/$(urlencode "$arg3")?$(build_query)"
      emit_message_reactions "$chat" "$arg3" ;;
    context)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      qarg=""
      [ -n "$OPT_RADIUS" ] && qarg="radius=$(urlencode "$OPT_RADIUS")"
      api_request GET "/chats/${enc}/messages/$(urlencode "$arg3")/context?$(build_query "$qarg")"
      emit_response ;;
    search)
      require_positional "chat" "$chat"
      require_positional "query" "$arg3"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages/search?$(build_query "q=$(urlencode "$arg3")")"
      emit_response ;;
    send)
      require_positional "chat" "$chat"
      require_body "messages send"
      enc="$(urlencode "$chat")"
      guard_destructive "send a message to ${chat}" POST "/chats/${enc}/messages?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/messages?$(build_query)" "$OPT_JSON"
      emit_response ;;
    reply)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      require_body "messages reply"
      enc="$(urlencode "$chat")"
      guard_destructive "reply to message ${arg3} in ${chat}" POST "/chats/${enc}/messages/$(urlencode "$arg3")/reply?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/messages/$(urlencode "$arg3")/reply?$(build_query)" "$OPT_JSON"
      emit_response ;;
    delete)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      guard_destructive "delete message ${arg3} in ${chat}" DELETE "/chats/${enc}/messages/$(urlencode "$arg3")?$(build_query)"
      api_request DELETE "/chats/${enc}/messages/$(urlencode "$arg3")?$(build_query)"
      emit_response ;;
    react)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      require_body "messages react"
      enc="$(urlencode "$chat")"
      guard_destructive "set a reaction on message ${arg3} in ${chat}" POST "/chats/${enc}/messages/$(urlencode "$arg3")/reactions?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/messages/$(urlencode "$arg3")/reactions?$(build_query)" "$OPT_JSON"
      emit_response ;;
    unreact)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      guard_destructive "clear the reaction on message ${arg3} in ${chat}" DELETE "/chats/${enc}/messages/$(urlencode "$arg3")/reactions?$(build_query)"
      api_request DELETE "/chats/${enc}/messages/$(urlencode "$arg3")/reactions?$(build_query)"
      emit_response ;;
    read)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      qarg=""
      [ -n "$OPT_MAX_ID" ] && qarg="max_id=$(urlencode "$OPT_MAX_ID")"
      guard_destructive "mark messages read in ${chat}" POST "/chats/${enc}/read?$(build_query "$qarg")"
      api_request POST "/chats/${enc}/read?$(build_query "$qarg")"
      emit_response ;;
    link)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages/$(urlencode "$arg3")/link?$(build_query)"
      emit_response ;;
    "") usage_error "messages requires an action (list|get|reactions|context|search|send|reply|delete|react|unreact|read|link)" ;;
    *)  usage_error "unknown messages action: $action" ;;
  esac
}

cmd_contacts() {
  local action="${1:-}" arg2="${2:-}" enc
  case "$action" in
    list)
      api_request GET "/contacts?$(build_query)"
      emit_response ;;
    search)
      require_positional "query" "$arg2"
      api_request GET "/contacts/search?$(build_query "q=$(urlencode "$arg2")")"
      emit_response ;;
    recent-interactions)
      api_request GET "/contacts/recent-interactions?$(build_query)"
      emit_response ;;
    add)
      require_body "contacts add"
      guard_destructive "add a contact" POST "/contacts?$(build_query)" "$OPT_JSON"
      api_request POST "/contacts?$(build_query)" "$OPT_JSON"
      emit_response ;;
    delete)
      require_positional "user" "$arg2"
      enc="$(urlencode "$arg2")"
      guard_destructive "delete contact ${arg2}" DELETE "/contacts/${enc}?$(build_query)"
      api_request DELETE "/contacts/${enc}?$(build_query)"
      emit_response ;;
    block)
      require_positional "user" "$arg2"
      enc="$(urlencode "$arg2")"
      guard_destructive "block user ${arg2}" POST "/contacts/${enc}/block?$(build_query)" "${OPT_JSON:-}"
      api_request POST "/contacts/${enc}/block?$(build_query)" "${OPT_JSON:-}"
      emit_response ;;
    unblock)
      require_positional "user" "$arg2"
      enc="$(urlencode "$arg2")"
      guard_destructive "unblock user ${arg2}" POST "/contacts/${enc}/unblock?$(build_query)" "${OPT_JSON:-}"
      api_request POST "/contacts/${enc}/unblock?$(build_query)" "${OPT_JSON:-}"
      emit_response ;;
    chat)
      require_positional "user" "$arg2"
      enc="$(urlencode "$arg2")"
      api_request GET "/contacts/${enc}/chat?$(build_query)"
      emit_response ;;
    "") usage_error "contacts requires an action (list|search|add|delete|block|unblock|chat|recent-interactions)" ;;
    *)  usage_error "unknown contacts action: $action" ;;
  esac
}

cmd_media() {
  local action="${1:-}" chat="${2:-}" arg3="${3:-}" enc qarg
  case "$action" in
    upload)
      require_body "media upload"
      api_request POST "/media/uploads?$(build_query)" "$OPT_JSON"
      emit_response ;;
    send)
      require_positional "chat" "$chat"
      require_body "media send"
      enc="$(urlencode "$chat")"
      guard_destructive "send media to ${chat}" POST "/chats/${enc}/media?$(build_query)" "$OPT_JSON"
      api_request POST "/chats/${enc}/media?$(build_query)" "$OPT_JSON"
      emit_response ;;
    inspect)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      api_request GET "/chats/${enc}/messages/$(urlencode "$arg3")/media?$(build_query)"
      emit_response ;;
    download)
      require_positional "chat" "$chat"
      require_positional "message_id" "$arg3"
      enc="$(urlencode "$chat")"
      qarg=""
      if [ -n "$OPT_OUTPUT_PATH" ]; then
        # The API confines downloads under <DATA_DIR>/downloads and only honors
        # a path-free basename; reduce the value so a directory path or an
        # unwritable target is rejected locally before the HTTP call.
        local base
        base="$(basename -- "$OPT_OUTPUT_PATH")"
        [ -n "$base" ] && [ "$base" != "." ] && [ "$base" != "/" ] \
          || file_error "invalid --output target: ${OPT_OUTPUT_PATH}"
        qarg="filename=$(urlencode "$base")"
      fi
      guard_destructive "download media from message ${arg3} in ${chat}" POST "/chats/${enc}/messages/$(urlencode "$arg3")/media/download?$(build_query "$qarg")"
      api_request POST "/chats/${enc}/messages/$(urlencode "$arg3")/media/download?$(build_query "$qarg")"
      emit_response ;;
    "") usage_error "media requires an action (upload|send|inspect|download)" ;;
    *)  usage_error "unknown media action: $action" ;;
  esac
}

cmd_profile() {
  local action="${1:-}"
  case "$action" in
    me)
      api_request GET "/me?$(build_query)"
      emit_response ;;
    "") usage_error "profile requires an action (me)" ;;
    *)  usage_error "unknown profile action: $action" ;;
  esac
}

cmd_folders() {
  local action="${1:-}" arg2="${2:-}"
  case "$action" in
    list)
      api_request GET "/folders?$(build_query)"
      emit_response ;;
    create)
      require_body "folders create"
      guard_destructive "create a folder" POST "/folders?$(build_query)" "$OPT_JSON"
      api_request POST "/folders?$(build_query)" "$OPT_JSON"
      emit_response ;;
    update)
      require_positional "folder_id" "$arg2"
      case "$arg2" in ''|*[!0-9]*) usage_error "folder_id must be an integer" ;; esac
      require_body "folders update"
      guard_destructive "update folder ${arg2}" PATCH "/folders/${arg2}?$(build_query)" "$OPT_JSON"
      api_request PATCH "/folders/${arg2}?$(build_query)" "$OPT_JSON"
      emit_response ;;
    reorder)
      require_body "folders reorder"
      guard_destructive "reorder folders" POST "/folders/reorder?$(build_query)" "$OPT_JSON"
      api_request POST "/folders/reorder?$(build_query)" "$OPT_JSON"
      emit_response ;;
    delete)
      require_positional "folder_id" "$arg2"
      case "$arg2" in ''|*[!0-9]*) usage_error "folder_id must be an integer" ;; esac
      guard_destructive "delete folder ${arg2}" DELETE "/folders/${arg2}?$(build_query)"
      api_request DELETE "/folders/${arg2}?$(build_query)"
      emit_response ;;
    "") usage_error "folders requires an action (list|create|update|reorder|delete)" ;;
    *)  usage_error "unknown folders action: $action" ;;
  esac
}

cmd_drafts() {
  local action="${1:-}" chat="${2:-}" enc
  case "$action" in
    list)
      api_request GET "/drafts?$(build_query)"
      emit_response ;;
    save)
      require_positional "chat" "$chat"
      require_body "drafts save"
      enc="$(urlencode "$chat")"
      guard_destructive "save a draft in ${chat}" PUT "/chats/${enc}/draft?$(build_query)" "$OPT_JSON"
      api_request PUT "/chats/${enc}/draft?$(build_query)" "$OPT_JSON"
      emit_response ;;
    clear)
      require_positional "chat" "$chat"
      enc="$(urlencode "$chat")"
      guard_destructive "clear the draft in ${chat}" DELETE "/chats/${enc}/draft?$(build_query)"
      api_request DELETE "/chats/${enc}/draft?$(build_query)"
      emit_response ;;
    "") usage_error "drafts requires an action (list|save|clear)" ;;
    *)  usage_error "unknown drafts action: $action" ;;
  esac
}

# -----------------------------------------------------------------------------
# Entry point
# -----------------------------------------------------------------------------
main() {
  # Handle help/version before tool checks so they always work.
  case "${1:-}" in
    ""|-h|--help|help)
      print_help; exit "$EX_OK" ;;
    version|--version|-V)
      printf '%s 1.0.0\n' "$PROG"; exit "$EX_OK" ;;
  esac

  require_tool curl
  require_tool jq

  local resource="$1"
  shift

  # health takes no action token.
  if [ "$resource" = "health" ]; then
    parse_options "$@"
    [ "${#POS_ARGS[@]}" -eq 0 ] || usage_error "health takes no arguments"
    cmd_health
    return
  fi

  parse_options "$@"

  case "$resource" in
    accounts)  cmd_accounts  "${POS_ARGS[@]:-}" ;;
    chats)     cmd_chats     "${POS_ARGS[@]:-}" ;;
    messages)  cmd_messages  "${POS_ARGS[@]:-}" ;;
    contacts)  cmd_contacts  "${POS_ARGS[@]:-}" ;;
    media)     cmd_media     "${POS_ARGS[@]:-}" ;;
    profile)   cmd_profile   "${POS_ARGS[@]:-}" ;;
    folders)   cmd_folders   "${POS_ARGS[@]:-}" ;;
    drafts)    cmd_drafts    "${POS_ARGS[@]:-}" ;;
    *)         usage_error "unknown resource: ${resource}" ;;
  esac
}

main "$@"
