#!/usr/bin/env bash
# slack-up.sh [narrator options]: start the Slack narrator with its bot token from your Keychain.
#
# A user-run launcher under the CLAUDE.md rule 4 exception (DECISIONS A23): it reads the secret you stored in your
# own Keychain and hands it to the narrator only as SLACK_BOT_TOKEN for that one process. No DOJI code calls the
# Keychain, and the token is never printed, logged or written to a file.
#
# One-time setup (prompts for the token; nothing is echoed):
#   security add-generic-password -s doji-slack -a "$USER" -w
set -euo pipefail

SERVICE="${DOJI_SLACK_KEYCHAIN_SERVICE:-doji-slack}"
PYTHON="${PYTHON:-python3}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! command -v security >/dev/null 2>&1; then
  echo "slack-up: the macOS 'security' command was not found. On another system, export SLACK_BOT_TOKEN in this" >&2
  echo "          shell only and run: python3 scripts/narrator.py" >&2
  exit 1
fi

if ! token="$(security find-generic-password -s "$SERVICE" -w 2>/dev/null)" || [ -z "$token" ]; then
  echo "slack-up: no Slack token in your Keychain under \"$SERVICE\"." >&2
  echo "          Add it once (you will be prompted; the token is not shown):" >&2
  echo "            security add-generic-password -s $SERVICE -a \"\$USER\" -w" >&2
  exit 1
fi

export SLACK_BOT_TOKEN="$token"   # this process and the narrator it becomes; never on a command line
unset token
exec "$PYTHON" "$HERE/narrator.py" "$@"
