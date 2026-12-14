#!/usr/bin/env bash
# One-time setup of the QA harness: its own virtualenv (the product's .venv is left as shipped)
# and a check that a browser is available. Safe to run again.
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$HARNESS_DIR/.venv"
STAMP="$VENV/.requirements.sha256"

want="$(sha256sum "$HARNESS_DIR/requirements.txt" | cut -d' ' -f1)"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv "$VENV"
fi
if [[ ! -f "$STAMP" || "$(cat "$STAMP")" != "$want" ]]; then
  "$VENV/bin/pip" install --quiet --upgrade pip
  "$VENV/bin/pip" install --quiet -r "$HARNESS_DIR/requirements.txt"
  echo "$want" > "$STAMP"
fi

# The UI driver uses the Chrome that is already installed (Playwright channel "chrome").
if ! command -v google-chrome >/dev/null 2>&1 && ! command -v google-chrome-stable >/dev/null 2>&1; then
  if ! ls "$HOME/.cache/ms-playwright" >/dev/null 2>&1; then
    echo "no system Chrome found; downloading Playwright's Chromium" >&2
    "$VENV/bin/python" -m playwright install chromium
  fi
fi

if [[ ! -d "$HARNESS_DIR/../App/mcp/node_modules" ]]; then
  echo "App/mcp/node_modules is missing: run 'npm ci' in App/mcp (the authoring MCP needs it)" >&2
  exit 1
fi
