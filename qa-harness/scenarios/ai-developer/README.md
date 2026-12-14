# Scenarios: The AI Developer / Context Engineer

Scenario files for the `ai-developer` persona go here (`*.py`, one or more `@scenario` functions each).
See `qa-harness/README.md`, "Adding scenarios for a persona".

```bash
qa-harness/run.sh --persona ai-developer                 # smoke + regressions + this suite
qa-harness/run.sh --persona ai-developer --suite ai-developer   # this suite only
qa-harness/tools/sync.sh ai-developer                    # publish journal, scenarios and evidence
```

This persona commits only `qa-harness/journal/ai-developer.jsonl`, `qa-harness/scenarios/ai-developer/`
and `qa-harness/artifacts/ai-developer/`.
