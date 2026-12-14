"""Runtime defects found while building the harness."""

import json

import fuzz_runtime as fz
from qalib import scenario
from qalib.authoring import ToolError
from qalib.fixtures import runtime_fixtures, smoke_space


@scenario(
    id="reg.runtime.duplicate-resume",
    category="Runtime / Idempotency",
    description="Two ways a caller re-sends a state_id after the run has finished. (1) A run pauses for "
    "a required value; the resume request is sent, then the identical request is sent again, as after "
    "a lost response. (2) A run parks on a 1 second WAIT and finishes in the background; the caller then "
    "calls run again with the same state_id, which is how the API guide says to collect a waiting run.",
    expected="In both cases the finished result comes back (or a clear 'already finished' error) and "
    "nothing runs twice: one record exists, and the WAIT run stays finished.",
    tool="fuzz_runtime",
    order=500,
    defect={
        "key": "runtime:finished-state-id-reruns-sequence",
        "severity": "P1",
        "component": "runtime",
        "title": "Re-sending a finished run's state_id runs the whole sequence again and duplicates its writes",
        "area": "Run state",
        "hypothesis": "run_execution() treats any stored state as resumable: for a state whose status is "
        "already 'inactive' it restarts from the entry step instead of returning the stored result. "
        "Retries are therefore not idempotent, and an agent key holder has no safe way to collect a "
        "waiting run: GET /api/sequence/status needs a human session, and the documented alternative "
        "('call run again with the same state_id after the wait') restarts the run once it has finished.",
        "fix": "When the state is finished (inactive/cancelled with a run_start_date), return the stored result "
        "and do not execute; only pending/waiting states may be resumed.",
        "leverage": 5,
    },
)
def duplicate_resume(ctx):
    import time

    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    client = ctx.admin
    title = f"resume twice {ctx.run_id[-13:]}"
    result = fz.replay_finished_run(client, space_id, fixtures, title)
    ctx.step(f"read the tickets back: {result['tickets_named_title']} titled {title!r}")

    wait_id = fixtures.sequences["wait"]
    parked = client.run_sequence(space_id, wait_id, {})
    state_id = str(parked.get("state_id"))
    finished: dict = {}
    for _ in range(40):
        time.sleep(0.4)
        polled = client.sequence_status(state_id)
        if polled.status_code == 200 and polled.json().get("status") == "inactive":
            finished = polled.json()
            break
    ctx.check(finished, f"the WAIT run {state_id} did not finish within 16 s (first answer: {parked.get('status')!r})")
    again = client.post(f"/api/spaces/{space_id}/sequences/{wait_id}/run", {"params": {}, "state_id": state_id})
    again_body = again.json() if again.status_code == 200 else {}
    wait_restarted = again_body.get("status") != "inactive"

    problems = []
    if result["re_executed"]:
        problems.append(
            f"the repeated resume answered {result['replay_http']} {result['replay_status']!r} after executing "
            f"{result['replay_executed_steps']} step(s) again; {result['tickets_named_title']} records titled {title!r} exist"
        )
    if wait_restarted:
        problems.append(
            f"calling run again on the finished WAIT run answered HTTP {again.status_code} "
            f"status {again_body.get('status')!r}: the run started over instead of returning its result"
        )
    ctx.check(
        not problems,
        "; ".join(problems),
        json.dumps({"duplicate_resume": result, "finished_wait": finished, "run_again": again_body or again.text}, indent=2)[:4000],
    )
    return "re-sent state_ids returned the finished result without running anything again"


@scenario(
    id="reg.runtime.concurrent-wait",
    category="Runtime / Concurrency",
    description="Start six runs of one sequence that contains a 1 second WAIT at the same time, then "
    "poll GET /api/sequence/status for each state_id until it finishes.",
    expected="Every caller can read its own run's final result.",
    tool="fuzz_runtime",
    order=510,
    defect={
        "key": "runtime:concurrent-wait-results-purged",
        "severity": "P1",
        "component": "runtime",
        "title": "Concurrent runs of a sequence with a WAIT lose their results: status polling returns 404 'state not found'",
        "area": "Run state",
        "hypothesis": "catalog.purge_finished_state_packages() (called from execution_run after a run "
        "finishes) keeps only the latest finished state per (sequence, owner, space). When several parked "
        "runs of the same sequence wake up, each finish deletes the earlier ones, so their callers poll a "
        "state_id that no longer exists and can never learn the outcome.",
        "fix": "Keep finished states for a retention window (or until read) instead of one per sequence, "
        "at least for runs that were ever in 'waiting'.",
        "leverage": 4,
    },
)
def concurrent_wait(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    report = fz.fuzz(ctx.admin, space_id, fixtures, runs=6, concurrency=6, only={"wait"})
    lost = [o for o in report.mismatches if "state not found" in " ".join(o.problems)]
    ctx.check(
        not report.mismatches,
        f"{len(lost)} of {len(report.outcomes)} waiting runs could not be read back (404 state not found); "
        f"{len(report.mismatches) - len(lost)} other mismatch(es)",
        report.summary(),
    )
    return f"all {len(report.outcomes)} concurrent waiting runs returned their result"


@scenario(
    id="reg.runtime.while-undeclared-500",
    category="Runtime / Loops",
    description="Save a for_while sequence whose condition tests a name that only an operation step "
    "reads ($keep_going), then run it.",
    expected="The save is refused with the reason, or the run answers a 4xx / an error status. Never HTTP 500.",
    tool="fuzz_runtime",
    order=520,
    defect={
        "key": "runtime:for-while-undeclared-parameter-500",
        "severity": "P2",
        "component": "runtime",
        "title": "for_while on a name that is not a declared parameter saves fine, then every run is HTTP 500",
        "area": "Loops",
        "hypothesis": "The loop condition is validated only when the run is composed. The run route "
        "(Engine/server/routes/webhooks.py) wraps every exception that is not a PermissionError as "
        "HTTPException(500), so this authoring mistake surfaces as a server error. create_sequence does not "
        "run the same check, although its description says the condition may test 'a sequence/step parameter'.",
        "fix": "Run the loop-condition check in create_sequence/update_sequence and return it as a tool error; "
        "map the compose-time error to 400. Consider accepting names read by operation steps.",
        "leverage": 3,
    },
)
def while_undeclared(ctx):
    space_id = smoke_space(ctx)
    builder = ctx.builder(space_id)
    head = builder.decide("uw_head", f"{builder.prefix}_go", "$keep_going", "=", "yes", mark="h")
    body = builder.mark("uw_body", "b")
    builder.link(head, body)
    builder.link(body, head)
    try:
        sequence_id = builder.sequence(
            "undeclared while",
            head,
            loop={
                "type": "for_while",
                "condition": {"parameter": "keep_going", "operator": "=", "value": "yes"},
                "max_iterations": 4,
            },
        )
    except ToolError as err:
        return f"create_sequence refused the loop: {err.message[:160]}"
    response = ctx.admin.post(
        f"/api/spaces/{space_id}/sequences/{sequence_id}/run", {"params": {"keep_going": "yes"}}
    )
    ctx.check(
        response.status_code < 500,
        f"create_sequence accepted the loop, then the run answered HTTP {response.status_code}: {response.text[:300]}",
        response.text[:3000],
    )
    return f"the run answered HTTP {response.status_code}"


@scenario(
    id="reg.runtime.unknown-sequence",
    category="Runtime / Robustness",
    description="Run a sequence id that does not exist, over REST and as an MCP tool call.",
    expected="REST answers 404 and the MCP call returns an error result.",
    tool="fuzz_runtime",
    order=530,
    defect={
        "key": "runtime:unknown-sequence-id-reports-success",
        "severity": "P2",
        "component": "runtime",
        "title": "Running a sequence id that does not exist reports success (200, status 'inactive', nothing executed)",
        "area": "Run API / MCP gateway",
        "hypothesis": "compose_and_store() builds an empty EXECUTION package for an unknown sequence id and "
        "run_execution() finishes it immediately. Nothing checks that the id names a saved sequence, so a "
        "typo or a deleted sequence looks like a successful run to a webhook or an agent.",
        "fix": "Look the sequence up before composing and answer 404 (REST) / isError (MCP) when it is missing.",
        "leverage": 3,
    },
)
def unknown_sequence(ctx):
    space_id = smoke_space(ctx)
    agent = ctx.agent(space_id, "qa-unknown")
    rest = agent.post(f"/api/spaces/{space_id}/sequences/ID_doesnotexist/run", {"params": {}})
    tool = agent.mcp_call(space_id, "ID_doesnotexist", {})
    ctx.check(
        rest.status_code == 404 and tool["is_error"],
        f"REST answered {rest.status_code} {rest.text[:160]}; the MCP call returned "
        f"{'an error' if tool['is_error'] else 'a success: ' + tool['message'][:160]}",
        json.dumps({"rest": rest.text, "mcp": tool["message"]}, indent=2)[:3000],
    )
    return "unknown sequence ids are rejected"


@scenario(
    id="reg.runtime.unknown-space-500",
    category="Runtime / Robustness",
    description="As the instance admin, run a sequence in a space id that does not exist.",
    expected="HTTP 404 (or 403).",
    tool="fuzz_runtime",
    order=540,
    defect={
        "key": "runtime:unknown-space-id-500",
        "severity": "P3",
        "component": "runtime",
        "title": "An unknown space id in the run URL answers HTTP 500 instead of 404",
        "area": "Run API",
        "hypothesis": "For a superadmin the access check passes without looking the space up; the later "
        "'Unknown space id' error is caught by the route's catch-all and returned as HTTPException(500).",
        "fix": "Map the unknown-space error to 404 in the sequence routes.",
        "leverage": 2,
    },
)
def unknown_space(ctx):
    fixtures = runtime_fixtures(ctx, smoke_space(ctx))
    response = ctx.admin.post(
        f"/api/spaces/NO_SUCH_SPACE/sequences/{fixtures.sequences['linear']}/run", {"params": {}}
    )
    ctx.check(response.status_code in (403, 404), f"HTTP {response.status_code}: {response.text[:200]}", response.text[:2000])
    return f"HTTP {response.status_code}"


@scenario(
    id="reg.runtime.params-type",
    category="Runtime / Robustness",
    description="Post a run whose params is a list, then a string, instead of an object.",
    expected="HTTP 400 or 422 naming the problem.",
    tool="fuzz_runtime",
    order=550,
    defect={
        "key": "runtime:non-object-params-silently-ignored",
        "severity": "P3",
        "component": "runtime",
        "title": "A run request whose params is not an object is accepted and runs with no parameters",
        "area": "Run API",
        "hypothesis": "Engine/server/routes/webhooks.py replaces a params value that is not a dict with {} "
        "instead of rejecting the body, so a caller that serialises its inputs wrongly gets a run on "
        "defaults and no error.",
        "fix": "Reject a non-object params with 400.",
        "leverage": 2,
    },
)
def params_type(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    path = f"/api/spaces/{space_id}/sequences/{fixtures.sequences['linear']}/run"
    as_list = ctx.admin.post(path, {"params": [1, 2, 3]})
    as_text = ctx.admin.post(path, {"params": "amount=5"})
    ctx.check(
        as_list.status_code in (400, 422) and as_text.status_code in (400, 422),
        f"params as a list answered {as_list.status_code}, as a string {as_text.status_code}; both ran the sequence",
    )
    return "non-object params are rejected"


@scenario(
    id="reg.runtime.compare-coercion",
    category="Runtime / State machine",
    description="A decision step tests '$amount > 100'. Run it with amount = 'abc', and with no amount at all.",
    expected="Neither run takes the 'big' branch as if the test had passed; a value that is not a "
    "number, or a missing input, is reported rather than silently routed.",
    tool="fuzz_runtime",
    order=560,
    defect={
        "key": "runtime:operation-step-compares-text-to-number",
        "severity": "P2",
        "component": "runtime",
        "title": "Decision steps silently mis-route bad input: 'abc' > 100 is true, a missing value is false",
        "area": "Operation steps",
        "hypothesis": "execution_loop.compare() compares numerically only when both sides look numeric and "
        "otherwise as text, so 'abc' > '100' is true lexically. execution_operation.statement_holds() "
        "returns False for an unresolved $name (documented in its docstring). Neither case is surfaced in "
        "the run result, so a workflow takes a branch on garbage or on a forgotten input.",
        "fix": "For ordered operators with a numeric side, fail the step (or evaluate false and record a "
        "warning in the run) when the other side is not numeric; treat an unresolved reference as a "
        "pending/required input or an explicit error.",
        "leverage": 3,
    },
)
def compare_coercion(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    branch = fixtures.sequences["branch"]
    text = ctx.admin.run_sequence(space_id, branch, {"amount": "abc"})
    missing = ctx.admin.run_sequence(space_id, branch, {})
    text_trail = (text.get("resolved") or {}).get("trail")
    missing_trail = (missing.get("resolved") or {}).get("trail")
    text_wrong = text.get("status") == "inactive" and text_trail == "start.check.big."
    missing_silent = missing.get("status") == "inactive" and missing_trail == "start.check.small."
    ctx.check(
        not text_wrong and not missing_silent,
        f"amount='abc' ended {text.get('status')!r} on trail {text_trail!r}; "
        f"no amount ended {missing.get('status')!r} on trail {missing_trail!r}",
        json.dumps({"abc": text, "missing": missing}, indent=2)[:3000],
    )
    return "bad and missing inputs to a numeric comparison are reported"
