#!/usr/bin/env bash
# The one command: run the QA harness end to end and regenerate the ledger and report.
#
#   qa-harness/run.sh                          smoke + regressions as persona "harness"
#   qa-harness/run.sh --persona agency-owner   plus scenarios/agency-owner
#   qa-harness/run.sh --list                   show what would run
#   qa-harness/run.sh --fresh ...              wipe the LOCAL instance to first-run before running
#
# All other options are passed to run.py (--suite, --only, --tag, --strict, --headed).
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$HARNESS_DIR/bootstrap.sh"

args=()
fresh=0
for arg in "$@"; do
  if [[ "$arg" == "--fresh" ]]; then fresh=1; else args+=("$arg"); fi
done

if [[ " ${args[*]:-} " != *" --list "* ]]; then
  "$HARNESS_DIR/tools/stack.sh" up >/dev/null
  if [[ $fresh -eq 1 ]]; then
    "$HARNESS_DIR/tools/stack.sh" fresh
    rm -f "$HARNESS_DIR"/.state/fixtures-*.json
  fi
fi

exec "$HARNESS_DIR/.venv/bin/python" "$HARNESS_DIR/run.py" ${args[@]+"${args[@]}"}
