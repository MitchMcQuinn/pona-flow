# Pona Flow QA harness

End-to-end launch QA for Pona Flow: a browser driver, a runtime fuzzer, an MCP verifier, and
a ledger that turns every run into `qa_ledger.db` and `QA_REPORT.md`.

It tests the stack on this machine only (API `127.0.0.1:8765`, UI `127.0.0.1:5273`, Neo4j
`127.0.0.1:7687`, the repo's `data.db`) with local accounts. Every tool refuses a
non-loopback address.

## Run it

```bash
qa-harness/run.sh
```

That one command sets up the harness's own virtualenv, starts any part of the stack that
is down, runs the `smoke` and `regressions` suites, and regenerates the ledger and the
report. Useful variations:

```bash
qa-harness/run.sh --persona agency-owner     # smoke + regressions + scenarios/agency-owner
qa-harness/run.sh --suite smoke              # one suite ("all" runs every suite)
qa-harness/run.sh --only 'smoke.ui.*'        # scenarios by id glob (repeatable)
qa-harness/run.sh --list                     # show what would run, run nothing
qa-harness/run.sh --fresh                    # wipe the LOCAL instance to first-run, then run
qa-harness/run.sh --strict                   # exit 1 on any failure, known defect or not
qa-harness/run.sh --keep-artifacts           # keep screenshots of passing scenarios too
```

Exit code 0 means nothing failed unexpectedly. A failing scenario that is linked to a
logged defect is a known failure: it is recorded as FAIL, the defect's "seen" count goes
up, and the exit code stays 0 unless `--strict` is given. An ERROR (the harness or the
environment broke, not the product) always exits 1.

Requirements: Python 3.11+, Node (for the authoring MCP, with `App/mcp/node_modules`
installed), Google Chrome, tmux, and the product's own `.venv`.

## What is in here

| Path | What it is |
| --- | --- |
| `run.sh`, `run.py` | The runner. One invocation is one row in `test_runs`. |
| `track.py` | The ledger CLI and library. |
| `schema.sql` | The ledger schema (`test_runs`, `scenarios`, `defects`, plus history and verdicts). |
| `journal/<persona>.jsonl` | Append-only event log per persona. **The source of truth.** |
| `qa_ledger.db`, `QA_REPORT.md` | Derived from all journals. Never edit; run `track.py rebuild`. |
| `tools/ui_driver.py` | Browser / UI driver. |
| `tools/fuzz_runtime.py` | API and state-machine fuzzer. |
| `tools/verify_mcp.py` | MCP and schema verifier. |
| `tools/qalib/` | Shared library: API client, authoring MCP client, fixture builder, Neo4j reader, scenario framework. |
| `tools/authoring_bridge.ts` | Starts the unchanged authoring MCP server with a signed-in session (see below). |
| `tools/stack.sh` | `status`, `up`, `fresh` for the local stack. |
| `tools/sync.sh` | Publishes one persona's results to the shared branch. |
| `scenarios/smoke/` | The smoke suite: one pass over every tool. |
| `scenarios/regressions/` | One scenario per logged defect. Fails until the defect is fixed. |
| `scenarios/<persona>/` | Each persona's own scenarios. |
| `artifacts/<persona>/<run>/<scenario>/` | Evidence: screenshots and `trace.txt` of failures. |
| `.venv/`, `.state/` | Local only, git-ignored: the harness virtualenv; the QA admin's password and fixture ids. |

## The tools

### Browser / UI driver (`tools/ui_driver.py`)

Playwright driving the Chrome already installed on the machine, headless. The repo's
Cypress suite is not used: its binary is not installed here and its sign-in is Clerk-only,
while QA runs on local accounts. The driver reuses the app's `data-testid` hooks.

It covers the signed-out landing screen, first-run setup and sign-in, creating the first
space, the product tour, the chat, the workbench, the graph explorer
(`graph-node-*` / `graph-rel-*`), and running a sequence including the parameter prompt.
Every session records console errors, uncaught page errors and every `/api/` response, and
takes a screenshot on failure.

```python
with ctx.browser(space_id) as ui:          # opens on that space
    ui.ensure_signed_in()                   # setup form on a fresh instance, else sign-in
    ui.dismiss_tour()
    ui.open_sequence("my sequence")
    nodes = ui.graph_nodes()
    pending = ui.run_open_sequence({"title": "x"})
    reply = ui.send_chat("what is in this space?")
    ctx.attach(ui.shot("after-run"))
```

To look at a screen without writing a scenario:

```bash
qa-harness/.venv/bin/python qa-harness/tools/ui_driver.py explore --sign-in
qa-harness/.venv/bin/python qa-harness/tools/ui_driver.py explore --url /guide.html
```

It prints the headings, buttons, inputs and test ids on the page and saves a screenshot.

Two things to know. The app has no space switcher on screen; it opens the space remembered
in `localStorage`, so `ctx.browser(space_id)` sets that. And sessions ask for reduced
motion by default, because headless Chrome renders the animated orb in software and every
click then takes seconds; pass `reduced_motion=False` when a check needs the animation.

### API and state-machine fuzzer (`tools/fuzz_runtime.py`)

Authors one small sequence per runtime feature through the authoring MCP, predicts each
run from a model, then fires runs concurrently and compares every result with the
prediction. Each step appends a token to the run parameter `trail`, so a run's
`resolved.trail` is the exact order its steps executed in.

| Fixture | Shape | The model expects |
| --- | --- | --- |
| `linear` | a → b → c | trail `a.b.c.` |
| `branch` | start → check (`$amount > 100`) → big or small | the branch by amount, including 100 and 101 |
| `wait` | before → WAIT 1s → after | status `waiting`, then the finished run |
| `join` | start → a and b → JOIN → end | a and b once each, end last |
| `for` | head ⇄ body, `for` count 3 | exactly 3 passes |
| `while` | gate → head → body → tail → head, `for_while` | 3 passes, or 0 when false at entry |
| `runaway` | the same cycle, condition never changes | stopped by `max_iterations` with status `error` |
| `create ticket` | a saved create-INSTANCE with required `$title` | `pending` without a title (human in the loop), then resumes |
| `for_each` | read tickets → `[` → `]` cycle | one pass per record, every title collected |

`fuzz()` also checks that no run sees another run's inputs (each carries a private token),
that no `state_id` is issued twice, and that nothing answers HTTP 5xx.
`replay_finished_run()` sends the same resume request twice, and `probe_bad_inputs()` sends
malformed bodies, wrong types, unknown ids and oversized values.

```bash
qa-harness/.venv/bin/python qa-harness/tools/fuzz_runtime.py --runs 60 --concurrency 12
```

### MCP and schema verifier (`tools/verify_mcp.py`)

Checks both MCP surfaces: the runtime gateway of a space
(`POST /api/spaces/{space}/mcp/`) and the authoring server in `App/mcp`.

| Function | What it verifies |
| --- | --- |
| `check_initialize` | The handshake names a protocol version, a server and the tools capability. |
| `validate_tool_schemas` | Each tool has a client-safe name, a description, and an `inputSchema` that is valid JSON Schema. |
| `compare_with_discovery` | `tools/list` and `GET /sequences` describe the same sequences and parameters. |
| `check_auth` | No key, a made-up key, a revoked key and another space's key are refused. |
| `check_isolation` | A caller scoped to space B cannot list, see as a tool, or run anything of space A. |
| `check_protocol_errors` | Unknown methods and malformed JSON-RPC get an error, never a 5xx. |
| `check_documented_url` | The URL printed in the docs works as printed. |
| `authoring_tool_report` | The authoring server lists all 17 documented tools with valid schemas. |

```bash
qa-harness/.venv/bin/python qa-harness/tools/verify_mcp.py --space "QA Smoke" --other-space "QA Other"
```

The authoring server only accepts a signed-in session today, although its docs say to use
an agent key (logged as a defect). So the harness starts the same server code through
`tools/authoring_bridge.ts`, which hands it the QA admin's session. Nothing in `App/mcp`
is changed. `ctx.authoring(space_id, stock=True, agent_key=...)` launches it exactly as
documented instead.

## The ledger

```bash
python3 qa-harness/track.py status
python3 qa-harness/track.py defect list
python3 qa-harness/track.py defect show DEF-harness-001
python3 qa-harness/track.py rebuild          # regenerate qa_ledger.db and QA_REPORT.md
```

Every write goes to `journal/<persona>.jsonl` first, then into the database, and the report
is regenerated. `track.py rebuild` recreates the database and the report from the journals
alone, so the two derived files can always be thrown away.

Logging by hand (the runner does all of this for scenarios):

```bash
export QA_PERSONA=agency-owner
RUN=$(python3 qa-harness/track.py run start --suite exploratory)
python3 qa-harness/track.py scenario --run-id "$RUN" --id owner.invite.teammate \
  --category "Onboarding" --description "Invite a teammate to a client space" \
  --expected "The invite is sent and the teammate lands in that space only" \
  --actual "The invite dialog has no space picker" --result FAIL
python3 qa-harness/track.py defect log --severity P2 --component ui \
  --title "Invite dialog has no space picker" \
  --repro-file /tmp/steps.txt --stack-file /tmp/console.txt \
  --hypothesis "..." --fix "..." --leverage 3 \
  --key ui:invite-no-space-picker --run-id "$RUN" --scenario owner.invite.teammate
python3 qa-harness/track.py run end --run-id "$RUN"
```

Severities are `P0`..`P3` (P0-Blocker, P1-Critical, P2-UX/Friction, P3-Polish). Components
are `ui`, `graph`, `runtime`, `mcp`, `auth` (UI, Graph/Neo4j, Runtime/SQLite, MCP,
Auth/Space-Isolation). `--key` is a stable name for the bug: logging the same key again
counts another observation instead of creating a duplicate, and reopens a defect that was
marked fixed.

Fix-and-verify loop:

```bash
python3 qa-harness/track.py defect update --id DEF-harness-003 --status fix-in-progress --note "..."
python3 qa-harness/track.py defect update --id DEF-harness-003 --status fixed --note "commit abc123"
qa-harness/run.sh --only 'reg.mcp.authoring-agent-key'   # passes -> the defect becomes "verified"
```

A defect is only `verified` when its regression scenario passes after it was marked
`fixed`. If the scenario fails again later, the defect is reopened as a regression.

The sign-off at the end:

```bash
python3 qa-harness/track.py verdict --persona agency-owner --recommendation conditional-go --summary "..."
python3 qa-harness/track.py verdict --overall --recommendation no-go --summary "..." --fix "first fix" --fix "second fix"
```

`QA_REPORT.md` opens with the Launch Readiness Scorecard: the Go/No-Go recommendation
(computed from open P0/P1 defects until an overall verdict is recorded), the P0/P1 count,
persona coverage, and the top 5 fixes ranked by severity, leverage and how often they were
seen.

### Triage across personas

When several personas have published, their ledgers are combined under the persona
`triage`, which has its own journal (`journal/triage.jsonl`), so no persona's journal is
edited.

```bash
# The same defect logged twice: keep one, fold the other in. The duplicate's steps,
# hypothesis and evidence stay in the ledger and are printed under the defect that stays.
# From then on its dedupe key leads to that defect, so a scenario that reproduces it
# re-observes the right one.
python3 qa-harness/track.py defect merge --id DEF-agency-owner-002 --into DEF-game-designer-001 \
    --note "why they are the same defect"
python3 qa-harness/track.py defect unmerge --id DEF-agency-owner-002      # undo

# A severity decision. The note is the reason; the old and new level are recorded with it.
python3 qa-harness/track.py defect update --persona triage --id DEF-game-designer-013 \
    --severity P0 --note "rule and reason"

# Written parts of the report (Markdown). --under scorecard or defects; lower --position first.
python3 qa-harness/track.py section set --id five-minute-audit --title "The 5-minute first-workflow audit" \
    --under scorecard --position 20 --file audit.md
python3 qa-harness/track.py section show --id five-minute-audit > audit.md   # to edit and set again
python3 qa-harness/track.py section list

# A persona's verdict recorded at triage, and the overall sign-off with the top five fixes.
python3 qa-harness/track.py verdict --persona triage --scope game-designer --recommendation no-go --summary "..."
python3 qa-harness/track.py verdict --persona triage --overall --recommendation no-go --summary "..." \
    --fix "first fix, with the defects it closes" --fix "second fix" ...
```

The report prints every `triage` decision in one table under "Triage decisions". The
final full run is `qa-harness/run.sh --fresh --suite all` (smoke first, then regressions,
then every persona's suite).

## Adding scenarios for a persona

Put Python files in `scenarios/<persona>/`. Each scenario is a decorated function:

```python
# qa-harness/scenarios/agency-owner/a01_client_spaces.py
from qalib import scenario


@scenario(
    id="owner.spaces.second-client",            # unique, stable
    category="Spaces",
    description="Create a second client space and check the first client's work is not in it.",
    expected="The new space starts empty.",
    tool="ui_driver",
    defect={                                     # optional: the bug a failure means
        "key": "ui:new-space-shows-other-clients-work",
        "severity": "P0",
        "component": "auth",
        "title": "A new space shows another client's sequences",
        "hypothesis": "...",
        "fix": "...",
        "leverage": 5,
    },
)
def second_client(ctx):
    space = ctx.space("Client Beta")
    with ctx.browser(space) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        names = ui.sequence_names()
        ctx.attach(ui.shot("client-beta-workbench"))
        ctx.check(not names, f"the new space lists {len(names)} sequences: {names[:3]}")
    return "the new space is empty"
```

What a scenario does decides its result:

| The function | Result |
| --- | --- |
| returns (optionally a string saying what happened) | PASS |
| `ctx.check(False, "...")` or `ctx.fail("...")` | FAIL: the product misbehaved |
| `raise Skip("why")` | SKIP |
| raises anything else | ERROR: the harness or environment broke |

On FAIL with a `defect=` spec, the runner files the defect (or counts a re-observation)
with the scenario's step trace as the repro steps and the failure detail as the stack
trace. Every API call, MCP call and browser action made through `ctx` is traced
automatically; add your own lines with `ctx.step("...")`. For a bug found mid-scenario
that is not the scenario's main point, call `ctx.log_defect(severity, component, title, ...)`.

What `ctx` gives you:

| | |
| --- | --- |
| `ctx.admin` | API client signed in as the QA instance admin |
| `ctx.anonymous()` | API client with no credentials |
| `ctx.agent(space_id, name)` | API client holding a fresh agent key for that space |
| `ctx.space(name)` | create the space if needed, return its id |
| `ctx.authoring(space_id)` | authoring MCP client (`.call(tool, **args)`, `.call_raw(tool, args)`) |
| `ctx.builder(space_id)` | `FlowBuilder`: `mark`, `decide`, `wait`, `join`, `link`, `chain`, `sequence`, `schema`, `create_instance_operation`, `read_instances_operation` |
| `ctx.browser(space_id)` | a headless browser session |
| `ctx.graph` | read-only Neo4j queries (`query`, `scalar`, `count_nodes`) |
| `ctx.shared` | a dict shared by all scenarios in the run |
| `ctx.attach(path)`, `ctx.write_artifact(name, text)` | evidence |

`qalib.fixtures.runtime_fixtures(ctx, space_id)` returns the fuzzer's fixture sequences
for a space, authoring them once.

## Several personas in parallel

Each persona works on its own machine, with its own local instance, and pushes to the same
branch. A persona only commits files in its own paths: `journal/<persona>.jsonl`,
`scenarios/<persona>/` and `artifacts/<persona>/`. Those never conflict.

```bash
qa-harness/run.sh --persona agency-owner
qa-harness/tools/sync.sh agency-owner "qa(agency-owner): onboarding and client spaces"
```

`sync.sh` commits the persona's paths, rebases onto the branch, runs `track.py rebuild`
so the ledger and report include everyone's journals, commits those two derived files
separately, and pushes. If another persona pushed in the meantime it drops its derived
commit, pulls again and rebuilds. Never commit `qa_ledger.db` or `QA_REPORT.md` by hand
and never edit another persona's journal.

If two personas log the same bug with the same `--key` before they have seen each other's
journal, the rebuild keeps the earlier one and marks the later one `duplicate` of it.

Fixes to the shared tools (`tools/`, `run.py`, `track.py`) do conflict if two personas
make them at once. Keep them small, and pull before changing one.

## Secret values

This environment registers some configuration as secrets, the API keys but also the chat
provider, the embedding provider and the embedding model, and its commit hook refuses any
commit whose added lines contain one of those values. It compares without regard to case
and as a plain substring, so a provider name inside a URL or a longer word counts.

`sanitize()` in `track.py` masks the same way. It takes the names from the
`CLOUD_AGENT_*_SECRET_NAMES` variables (values under 4 characters are skipped, as the hook
skips them) and replaces each value with the name of its variable in square brackets:

```
the [PONA_FLOW_CHAT_PROVIDER] provider answered 500 for model [PONA_FLOW_EMBED_MODEL]
```

The placeholder names the variable so the evidence stays readable: the reader sees which
configured value stood there, and anyone with the environment can put it back. Two
variables that hold the same value share the placeholder of the first by name.

It is applied to every journal row when written and again when read (so the ledger and
the report are clean even from an older row), to the report text, to `ctx.write_artifact()`
(text and file name), to artifact directory and screenshot names, to the runner's and the
tools' console output, and, after each run, to any other text file the run left in its
artifact directory. Screenshots are images and are not read; do not screenshot a screen
that shows a key.

```bash
python3 qa-harness/track.py secrets list                          # the variables that are masked
python3 qa-harness/track.py secrets check                         # journals, artifacts and report
python3 qa-harness/track.py secrets check --staged -- qa-harness  # what a commit would add
python3 qa-harness/track.py secrets scrub --persona agency-owner  # mask rows and artifacts in place
```

`sync.sh` runs the staged check before each of its commits and stops, naming the file,
the line and the variable, never the value. Rows written before this masking existed are
fixed with `secrets scrub`. In a scenario's own source, read the value from the
environment instead of writing it. The commit hook is never bypassed.

## Safety

- Local only. The clients, the browser and the Neo4j reader refuse non-loopback addresses,
  and `stack.sh fresh` refuses to wipe an instance that has a non-local Neo4j configured.
- `stack.sh fresh` (and `run.sh --fresh`) deletes every node in the local Neo4j and every
  row in the local `data.db`. It is for a QA machine.
- Secrets are never written down: passwords are left out of step traces, agent keys,
  session tokens and every injected secret value are masked in everything the harness
  stores (see "Secret values"), and model credentials are not passed to the authoring MCP
  process. The QA admin's password lives in `.state/`, which
  is git-ignored.
- The harness changes no product code. It does write QA data (spaces `QA_SMOKE`,
  `QA_OTHER`, fixture sequences, tickets) into the local instance.

## Not covered

- The conversational landing page's chat and the "get started" wizard talk to the hosted
  control plane (billing, provisioning), which is out of scope. The page shell is checked
  for rendering only.
- Clerk sign-in, hosted billing and Stripe.
- The success path of HTTP steps, and inbound event webhooks. The engine refuses loopback and
  private targets (`smoke.runtime.http-step-guard` checks that it does) and this instance has
  no public URL, so there is nothing local for a step to call or to be called by.
- Docker and the self-hosting compose path.
