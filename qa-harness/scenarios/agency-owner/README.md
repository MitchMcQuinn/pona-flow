# Scenarios: The Agency Owner

Scenario files for the `agency-owner` persona go here (`*.py`, one or more `@scenario` functions each).
See `qa-harness/README.md`, "Adding scenarios for a persona".

```bash
qa-harness/run.sh --persona agency-owner                 # smoke + regressions + this suite
qa-harness/run.sh --persona agency-owner --suite agency-owner   # this suite only
qa-harness/tools/sync.sh agency-owner                    # publish journal, scenarios and evidence
```

This persona commits only `qa-harness/journal/agency-owner.jsonl`, `qa-harness/scenarios/agency-owner/`
and `qa-harness/artifacts/agency-owner/`.
