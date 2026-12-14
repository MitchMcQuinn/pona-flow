#!/usr/bin/env bash
# Publish one persona's QA results to the shared branch without stepping on the others.
#
#   qa-harness/tools/sync.sh <persona> ["commit message"]
#
# Several personas run in parallel on separate machines and push to the same branch. Each
# one only ever commits files in its own paths:
#
#   qa-harness/journal/<persona>.jsonl     its ledger journal (append-only)
#   qa-harness/scenarios/<persona>/        its scenarios
#   qa-harness/artifacts/<persona>/        its evidence
#
# so their commits never conflict. qa_ledger.db and QA_REPORT.md are derived from all
# journals; this script regenerates them after pulling and commits them separately. If
# another persona pushed first, that derived commit is thrown away and rebuilt.
#
# Before each commit the staged files are checked for the value of any secret the
# environment injected. The environment's own commit hook does the same and refuses the
# commit; this check runs first so the message can name the file and the way out. The
# hook is never skipped: nothing here passes --no-verify or marks a line as allowed.
set -euo pipefail

persona="${1:?usage: sync.sh <persona> [commit message]}"
message="${2:-qa($persona): update journal, scenarios and evidence}"
BRANCH="${QA_BRANCH:-qa/e2e-harness}"
DERIVED_SUBJECT="qa: regenerate ledger and report"

HARNESS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$HARNESS_DIR/.." && pwd)"
cd "$REPO_ROOT"

if [[ ! "$persona" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]]; then
  echo "persona must be lowercase letters, digits and dashes" >&2
  exit 64
fi
if [[ "$(git rev-parse --abbrev-ref HEAD)" != "$BRANCH" ]]; then
  echo "check out $BRANCH first (currently on $(git rev-parse --abbrev-ref HEAD))" >&2
  exit 1
fi

derived=(qa-harness/qa_ledger.db qa-harness/QA_REPORT.md)
own=()
for path in "qa-harness/journal/$persona.jsonl" "qa-harness/scenarios/$persona" "qa-harness/artifacts/$persona"; do
  [[ -e "$path" ]] && own+=("$path")
done

# check_secrets <paths...>: stop if what is staged under the paths holds a secret value.
check_secrets() {
  local status=0
  python3 "$HARNESS_DIR/track.py" secrets check --staged -- "$@" >/dev/null || status=$?
  if [[ $status -ne 0 && $status -ne 3 ]]; then
    echo "the secret check itself failed (exit $status); not committing" >&2
    exit "$status"
  fi
  return "$status"
}

stop_for_secrets() {
  cat >&2 <<EOF

sync.sh stopped before committing: the files listed above contain the value of a secret
that this environment injected (the variable is named, the value is not shown). The
commit hook would refuse them. Nothing was committed or pushed.

  In journal/$persona.jsonl or artifacts/$persona/: mask the values in place with
      python3 qa-harness/track.py secrets scrub --persona $persona
  In scenarios/$persona/: do not write the value in the source. Read it from the
      environment variable named above, or drop it.

Then run this script again. Do not bypass the commit hook.
EOF
  exit 3
}

drop_derived_commit() {
  # Only ever drops an unpushed commit that this script made. The soft reset leaves every
  # other file in the working tree alone, so uncommitted work is never lost.
  if [[ "$(git log -1 --format=%s)" == "$DERIVED_SUBJECT" ]] \
     && ! git merge-base --is-ancestor HEAD "origin/$BRANCH" 2>/dev/null; then
    git reset --quiet --soft HEAD~1
    git checkout --quiet HEAD -- "${derived[@]}"
  fi
}

if [[ ${#own[@]} -gt 0 ]]; then
  git add -- "${own[@]}"
  if ! git diff --cached --quiet; then
    check_secrets "${own[@]}" || stop_for_secrets
    git commit --quiet -m "$message"
    echo "committed: $message"
  fi
fi

for attempt in 1 2 3 4 5 6; do
  drop_derived_commit
  git checkout --quiet -- "${derived[@]}" 2>/dev/null || true

  fetched=0
  for wait in 0 4 8 16 32; do
    sleep "$wait"
    if git fetch --quiet origin "$BRANCH"; then fetched=1; break; fi
  done
  [[ $fetched -eq 1 ]] || { echo "could not fetch origin/$BRANCH" >&2; exit 1; }
  git rebase --quiet --autostash "origin/$BRANCH"

  python3 "$HARNESS_DIR/track.py" rebuild
  git add -- "${derived[@]}"
  if ! git diff --cached --quiet; then
    if ! check_secrets "${derived[@]}"; then
      echo "the rebuilt ledger or report contains a secret value although track.py masks them:" >&2
      echo "run 'python3 qa-harness/track.py secrets check' to find the journal that carries it." >&2
      exit 3
    fi
    git commit --quiet -m "$DERIVED_SUBJECT"
  fi

  if [[ -z "$(git rev-list "origin/$BRANCH..HEAD")" ]]; then
    echo "nothing to push; ledger and report are current"
    exit 0
  fi
  if git push --quiet -u origin "$BRANCH"; then
    echo "pushed to $BRANCH"
    exit 0
  fi
  echo "push was rejected (someone else pushed first); retrying ($attempt)" >&2
  sleep $((attempt * 3))
done

echo "could not push after several attempts" >&2
exit 1
