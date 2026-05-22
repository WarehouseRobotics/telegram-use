#!/usr/bin/env bash
#
# install-skill.sh - install the telegram-usage agent skill into a target
# agent skill directory.
#
# This is a host-side script. It is NOT containerized.
#
# It installs skill/telegram-usage/ into the target agent's skills directory.
# By default it creates a symlink so edits to the repo are picked up live; use
# --copy for a standalone copy. It detects .codex and .claude agent directories
# (.claude is the default), supports project-local and user-level installs,
# preserves executable bits for scripts, and prints the final installed path.
#
# It never installs local secrets: .env, data/, .telegram-pubkey, Telegram
# session files, or other untracked local state. The skill source directory
# (skill/telegram-usage/) contains none of those; a copy is additionally
# filtered as defense in depth.
#
# Usage:
#   ./install-skill.sh [TARGET] [options]
#
#   TARGET   Project directory or home directory to install into.
#            Defaults to the current directory.
#            Use ~ (or $HOME) for a user-level/global install.
#
# Options:
#   --agent claude|codex   Force the agent flavor instead of auto-detecting.
#   --copy                 Copy the skill instead of symlinking it.
#   --link                 Symlink the skill (default).
#   --force                Overwrite an existing installed skill.
#   --dry-run              Print what would happen without changing anything.
#   -h, --help             Show this help.
#
# Examples:
#   ./install-skill.sh .                  # install into ./.claude or ./.codex
#   ./install-skill.sh ~/projects/app     # install into a project
#   ./install-skill.sh ~                  # user-level / global install
#   ./install-skill.sh . --agent codex    # force the Codex layout
#   ./install-skill.sh . --copy --force   # standalone copy, overwrite existing
#
# Exit codes:
#   0  success
#   1  runtime error (missing source, copy/link failure)
#   2  usage error

set -eu

PROG="install-skill.sh"

# --- locate the skill source -------------------------------------------------
# Resolve this script's own directory so the installer works from anywhere.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SKILL_NAME="telegram-usage"
SKILL_SRC="${SCRIPT_DIR}/skill/${SKILL_NAME}"

# --- diagnostics -------------------------------------------------------------
usage_error() {
  printf '%s: error: %s\n' "$PROG" "$1" >&2
  printf 'Run "%s --help" for usage.\n' "$PROG" >&2
  exit 2
}

runtime_error() {
  printf '%s: error: %s\n' "$PROG" "$1" >&2
  exit 1
}

info() {
  printf '%s\n' "$1"
}

print_help() {
  # Strip the leading "# " from the header comment block as the help text.
  sed -n '3,44p' "$0" | sed 's/^#\{0,1\} \{0,1\}//'
}

# --- option parsing ----------------------------------------------------------
TARGET=""
AGENT=""
MODE="link"          # link | copy
FORCE=0
DRY_RUN=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --agent)
      [ "$#" -ge 2 ] || usage_error "--agent requires a value"
      AGENT="$2"; shift 2 ;;
    --agent=*)
      AGENT="${1#--agent=}"; shift ;;
    --copy)
      MODE="copy"; shift ;;
    --link)
      MODE="link"; shift ;;
    --force)
      FORCE=1; shift ;;
    --dry-run)
      DRY_RUN=1; shift ;;
    -h|--help)
      print_help; exit 0 ;;
    --)
      shift
      while [ "$#" -gt 0 ]; do
        [ -z "$TARGET" ] || usage_error "unexpected extra argument: $1"
        TARGET="$1"; shift
      done
      break ;;
    --*)
      usage_error "unknown option: $1" ;;
    *)
      [ -z "$TARGET" ] || usage_error "unexpected extra argument: $1"
      TARGET="$1"; shift ;;
  esac
done

# Default target is the current directory.
TARGET="${TARGET:-.}"

case "$AGENT" in
  ""|claude|codex) ;;
  *) usage_error "invalid --agent value: ${AGENT} (expected claude or codex)" ;;
esac

# --- validate the skill source ----------------------------------------------
[ -d "$SKILL_SRC" ] || runtime_error "skill source not found: ${SKILL_SRC}"
[ -f "${SKILL_SRC}/SKILL.md" ] \
  || runtime_error "skill source is missing SKILL.md: ${SKILL_SRC}/SKILL.md"

# --- resolve the target directory -------------------------------------------
# Expand a leading ~ to $HOME so "~" works even when passed unquoted-but-literal.
case "$TARGET" in
  "~")   TARGET="$HOME" ;;
  "~/"*) TARGET="${HOME}/${TARGET#"~/"}" ;;
esac

[ -d "$TARGET" ] || runtime_error "target directory does not exist: ${TARGET}"
TARGET="$(cd "$TARGET" && pwd)"

# --- detect the agent flavor -------------------------------------------------
# Pick an agent directory name. When not forced: prefer an existing .claude or
# .codex directory; if both exist, .claude wins; if neither exists, default to
# .claude and create it.
AGENT_DIR_NAME=""
if [ -n "$AGENT" ]; then
  AGENT_DIR_NAME=".${AGENT}"
elif [ -d "${TARGET}/.claude" ]; then
  AGENT_DIR_NAME=".claude"
elif [ -d "${TARGET}/.codex" ]; then
  AGENT_DIR_NAME=".codex"
else
  AGENT_DIR_NAME=".claude"
  info "No .claude or .codex directory found in ${TARGET}; defaulting to .claude."
fi

AGENT_DIR="${TARGET}/${AGENT_DIR_NAME}"
SKILLS_DIR="${AGENT_DIR}/skills"
DEST="${SKILLS_DIR}/${SKILL_NAME}"

# --- report the plan ---------------------------------------------------------
info "Skill source : ${SKILL_SRC}"
info "Install mode : ${MODE}"
info "Target       : ${DEST}"

if [ "$DRY_RUN" -eq 1 ]; then
  info "Dry run: no changes made."
  exit 0
fi

# --- handle an existing destination -----------------------------------------
if [ -e "$DEST" ] || [ -L "$DEST" ]; then
  if [ "$FORCE" -eq 1 ]; then
    rm -rf -- "$DEST"
  else
    runtime_error "destination already exists: ${DEST} (use --force to overwrite)"
  fi
fi

# --- create the skills directory --------------------------------------------
mkdir -p -- "$SKILLS_DIR"

# --- install -----------------------------------------------------------------
if [ "$MODE" = "link" ]; then
  # Symlink the whole skill directory. Edits in the repo are picked up live.
  ln -s -- "$SKILL_SRC" "$DEST"
else
  # Copy the skill directory, excluding any local secret or generated files as
  # defense in depth. The skill source should never contain these, but a copy
  # filter guarantees secrets are not propagated even if the tree is dirty.
  if command -v rsync >/dev/null 2>&1; then
    rsync -a \
      --exclude '.env' \
      --exclude '.env.*' \
      --exclude '.telegram-pubkey' \
      --exclude 'data' \
      --exclude '*.session' \
      --exclude '*.session-journal' \
      --exclude '__pycache__' \
      --exclude '*.pyc' \
      --exclude '.venv' \
      --exclude '.git' \
      "${SKILL_SRC}/" "${DEST}/"
  else
    # Portable fallback: copy, then prune any excluded paths from the copy.
    mkdir -p -- "$DEST"
    cp -R -- "${SKILL_SRC}/." "${DEST}/"
    find "$DEST" \
      \( -name '.env' -o -name '.env.*' -o -name '.telegram-pubkey' \
         -o -name '*.session' -o -name '*.session-journal' \
         -o -name '__pycache__' -o -name '*.pyc' -o -name '.venv' \
         -o -name '.git' -o -name 'data' \) \
      -exec rm -rf -- {} + 2>/dev/null || true
  fi

  # Note: cp -R and rsync -a both preserve source file modes, so the
  # executable bits git tracks on skill scripts carry over as-is.
fi

# --- confirm -----------------------------------------------------------------
info "Installed telegram-usage skill at: ${DEST}"
exit 0
