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

## What is here

| File | Scenarios | What it checks |
| --- | --- | --- |
| `_agency.py` | (helper, not loaded as a suite) | Builds the agency's world once per instance: two client spaces (`AO Client Acme`, `AO Client Bolt`), a record type, a secret record and create/list sequences in each, one invited non-admin Member user per client, and in Acme the approval pipeline plus three JOIN fixtures. Cached in `qa-harness/.state/agency-owner.json` (never committed: it holds the users' passwords and the events' inbound tokens). |
| `a01_journey.py` | `ao.journey.*` (6) | The content approval pipeline end to end (draft, copy and design checks, JOIN, WAIT for the client's sign-off, publish or revise), a client's own agent key running it, and three snags from the first-time buyer walk-through that can be checked without a human. |
| `a02_adversarial.py` | `ao.join.*` (4), `ao.wait.*` (11) | JOIN before all upstream branches resolve (slow arm, arm parked on an event, untaken branch, four concurrent deliveries). Malformed payloads resuming a WAIT (26 bodies, garbage resume calls, NaN, deep nesting, replay, stop, disabled event), and whether one sign-off is per post. |
| `a03_isolation.py` | `ao.isolation.*` (11) | Two client workspaces, zero schema or node leakage, tested with what an agency hands out: a non-admin Member user and a space-scoped agent key of the other client, plus a client editor (Admin of its own space only). API, MCP gateway, raw queries, a borrowed `state_id`, and what that user sees in the browser. |

Every fixture step appends its name to a `trail` value, so the order steps ran in is readable in the finished run
(`draft.design.copy.decide.publish.`).

The first-time buyer walk-through (landing page, tour, chat build, building by hand, timing) was done once in a real
browser and is in the ledger as suite `buyer-journey`, with screenshots under
`qa-harness/artifacts/agency-owner/RUN-agency-owner-20261214T200346Z-3ce1/journey/`.

`ao.wait.nan-in-payload` leaves a row in the local instance that makes `GET /api/audit-log` for `AO_CLIENT_ACME`
answer 500 (that is the defect). `qa-harness/run.sh --fresh` clears it.
