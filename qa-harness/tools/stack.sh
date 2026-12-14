#!/usr/bin/env bash
# Local app stack for QA: Neo4j, the engine API and the UI dev server, each in a tmux session.
#
#   tools/stack.sh status   show what is up
#   tools/stack.sh up       start whatever is not running, wait until healthy
#   tools/stack.sh fresh    wipe the LOCAL Neo4j and SQLite back to first-run (irreversible)
#
# Everything here is loopback-only. `fresh` refuses to run if the instance is configured
# with any non-local Neo4j connection.
set -euo pipefail

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$HARNESS_DIR/.." && pwd)"
API_URL="${QA_API_BASE:-http://127.0.0.1:8765}"
UI_URL="${QA_UI_BASE:-http://127.0.0.1:5273}"
NEO4J_HOME="${NEO4J_HOME:-/opt/neo4j}"
TMUX_CONF="/exec-daemon/tmux.portal.conf"

tm() {
  if [[ -f "$TMUX_CONF" ]]; then tmux -f "$TMUX_CONF" "$@"; else tmux "$@"; fi
}

http_ok() { curl -fsS -o /dev/null --max-time 5 "$1" 2>/dev/null; }
bolt_ok() { (exec 3<>/dev/tcp/127.0.0.1/7687) 2>/dev/null; }

wait_for() { # wait_for <label> <seconds> <command...>
  local label="$1" seconds="$2"; shift 2
  for ((i = 0; i < seconds; i++)); do
    if "$@"; then return 0; fi
    sleep 1
  done
  echo "timed out waiting for $label" >&2
  return 1
}

start_session() { # start_session <name> <command>
  if tm has-session -t "=$1" 2>/dev/null; then
    tm kill-session -t "=$1"
  fi
  tm new-session -d -s "$1" "$2"
}

status() {
  local rc=0
  if bolt_ok; then echo "neo4j   up    bolt://127.0.0.1:7687"; else echo "neo4j   DOWN"; rc=1; fi
  if http_ok "$API_URL/healthz"; then echo "api     up    $API_URL"; else echo "api     DOWN  $API_URL"; rc=1; fi
  if http_ok "$UI_URL/"; then echo "ui      up    $UI_URL"; else echo "ui      DOWN  $UI_URL"; rc=1; fi
  return $rc
}

up() {
  if ! bolt_ok; then
    echo "starting neo4j"
    start_session neo4j "$NEO4J_HOME/bin/neo4j console"
    wait_for "neo4j bolt" 120 bolt_ok
  fi
  if ! http_ok "$API_URL/healthz"; then
    echo "starting the engine API"
    start_session pona-api "cd '$REPO_ROOT' && exec .venv/bin/python Engine/dev_server.py"
    wait_for "the API" 90 http_ok "$API_URL/healthz"
  fi
  if ! http_ok "$UI_URL/"; then
    echo "starting the UI dev server"
    start_session pona-ui "cd '$REPO_ROOT/App/ui' && exec npm run dev -- --host 127.0.0.1 --port 5273"
    wait_for "the UI" 90 http_ok "$UI_URL/"
  fi
  status
}

fresh() {
  up >/dev/null
  cd "$REPO_ROOT"
  local plan
  plan="$(.venv/bin/python tools/dev_reset.py 2>&1)"
  # Every Neo4j connection the reset would wipe must be on this machine.
  local remote
  remote="$(grep -Eo '(bolt|neo4j)(\+s|\+ssc)?://[^ ]+' <<<"$plan" | grep -Ev '://(127\.0\.0\.1|localhost|\[::1\])(:|/|$)' || true)"
  if [[ -n "$remote" ]]; then
    echo "refusing to reset: this instance has a non-local Neo4j connection configured:" >&2
    echo "$remote" >&2
    exit 2
  fi
  grep -E '^(Spaces in catalog|Neo4j connections|SQLite files|  - )' <<<"$plan" || true
  .venv/bin/python tools/dev_reset.py --confirm >/dev/null
  echo "local instance wiped: first-run setup is required again"
  curl -fsS "$API_URL/api/auth/status"; echo
}

case "${1:-status}" in
  status) status ;;
  up) up ;;
  fresh) fresh ;;
  *) echo "usage: $0 status|up|fresh" >&2; exit 64 ;;
esac
