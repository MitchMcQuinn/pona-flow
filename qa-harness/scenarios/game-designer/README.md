# Scenarios: The Game Designer

Scenario files for the `game-designer` persona go here (`*.py`, one or more `@scenario` functions each).
See `qa-harness/README.md`, "Adding scenarios for a persona".

```bash
qa-harness/run.sh --persona game-designer                 # smoke + regressions + this suite
qa-harness/run.sh --persona game-designer --suite game-designer   # this suite only
qa-harness/tools/sync.sh game-designer                    # publish journal, scenarios and evidence
```

This persona commits only `qa-harness/journal/game-designer.jsonl`, `qa-harness/scenarios/game-designer/`
and `qa-harness/artifacts/game-designer/`.
