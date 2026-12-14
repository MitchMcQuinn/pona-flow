"""Runtime smoke: every step kind once, then the same fixtures under concurrency."""

import fuzz_runtime as fz
from qalib import scenario
from qalib.fixtures import runtime_fixtures, smoke_space

TOOL = "fuzz_runtime"


@scenario(
    id="smoke.stack.health",
    category="Environment",
    description="The local stack answers: API deep health, local auth mode, Neo4j over Bolt.",
    expected="GET /healthz?deep=1 is 200, auth mode is local, and Neo4j answers RETURN 1.",
    tool="client",
    order=5,
)
def stack_health(ctx):
    anonymous = ctx.anonymous()
    health = anonymous.healthz(deep=True)
    ctx.check(health.status_code == 200, f"/healthz?deep=1 answered {health.status_code}: {health.text[:200]}")
    mode = anonymous.auth_status().get("mode")
    ctx.check(mode == "local", f"auth mode is {mode!r}")
    ctx.step("RETURN 1 on the local Neo4j")
    ctx.check(ctx.graph.scalar("RETURN 1 AS one") == 1, "Neo4j did not answer RETURN 1")
    return "API healthy, auth mode local, Neo4j reachable"


@scenario(
    id="smoke.runtime.step-kinds",
    category="Runtime / State machine",
    description="Run each fixture once: linear, conditional branch (both sides and the boundary), "
    "WAIT, JOIN, for-count, for-while (three passes and zero passes), the max_iterations guard, "
    "and a human-in-the-loop pause that is resumed.",
    expected="Every run ends in the status the model predicts and its trail lists exactly the steps "
    "the model predicts, in order.",
    tool=TOOL,
    order=100,
)
def step_kinds(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    tag = ctx.run_id[-13:]
    cases = [
        fz.Case("linear"),
        fz.Case("branch", {"amount": 250}),
        fz.Case("branch", {"amount": 100}),
        fz.Case("branch", {"amount": 101}),
        fz.Case("branch", {"amount": -5}),
        fz.Case("wait"),
        fz.Case("join"),
        fz.Case("for"),
        fz.Case("while", {"keep_going": "yes"}),
        fz.Case("while", {"keep_going": "no"}),
        fz.Case("runaway", {"keep_going": "yes"}),
        fz.Case("create ticket", {"title": f"{tag} direct"}),
        fz.Case("create ticket", {}, resume={"title": f"{tag} resumed"}),
    ]
    client = ctx.admin
    problems = []
    for case in cases:
        ctx.step(f"run {case.describe()}")
        outcome = fz.drive(client, space_id, fixtures.sequences[case.fixture], case)
        fz.verify(outcome, fixtures)
        if outcome.problems:
            problems.append(f"{case.describe()} [{outcome.state_id}]: {'; '.join(outcome.problems)}")
    ctx.check(not problems, f"{len(problems)} of {len(cases)} runs disagreed with the model", "\n".join(problems))
    return f"{len(cases)} runs across 8 fixtures matched the model"


@scenario(
    id="smoke.runtime.concurrent",
    category="Runtime / Concurrency",
    description="Fire 44 mixed runs, 8 at a time (branches, joins, loops, HITL pauses, record "
    "creation), each carrying a token only that run should ever see.",
    expected="Every run matches the model, no run sees another run's token, no state_id is handed "
    "out twice, and nothing answers HTTP 5xx.",
    tool=TOOL,
    order=110,
)
def concurrent(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    # WAIT is exercised on its own (see regressions): concurrent waits currently lose results.
    report = fz.fuzz(ctx.admin, space_id, fixtures, runs=44, concurrency=8, exclude={"wait"})
    ctx.shared["fuzz_created_titles"] = report.created_titles
    if report.mismatches:
        ctx.write_artifact("fuzz-report.json", __import__("json").dumps(report.to_dict(), indent=2))
    ctx.check(not report.mismatches, report.summary().splitlines()[0], report.summary())
    return report.summary().splitlines()[0]


@scenario(
    id="smoke.runtime.graph-consistency",
    category="Runtime / Graph",
    description="Compare what the concurrent runs reported with what is in Neo4j, and with what a "
    "for_each sequence reads back.",
    expected="Each ticket a finished run created exists exactly once in Neo4j, and the for_each "
    "loop makes one pass per ticket and collects every title.",
    tool=TOOL,
    order=120,
)
def graph_consistency(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    created = ctx.shared.get("fuzz_created_titles")
    if not created:
        report = fz.fuzz(ctx.admin, space_id, fixtures, runs=8, concurrency=4, only={"create ticket"})
        ctx.check(not report.mismatches, report.summary())
        created = report.created_titles
    ctx.step(f"read every {fixtures.ticket_schema} title straight from Neo4j")
    rows = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label}) RETURN n.title AS title", label=fixtures.ticket_schema
    )
    in_graph = [row["title"] for row in rows]
    missing = [t for t in created if in_graph.count(t) == 0]
    duplicated = [t for t in created if in_graph.count(t) > 1]
    ctx.check(not missing, f"{len(missing)} ticket(s) a run reported as created are not in Neo4j: {missing[:5]}")
    ctx.check(not duplicated, f"{len(duplicated)} ticket(s) exist more than once in Neo4j: {duplicated[:5]}")

    ctx.step("run the for_each fixture")
    result = ctx.admin.run_sequence(space_id, fixtures.sequences["for_each"], {})
    resolved = result.get("resolved") or {}
    titles = resolved.get("titles") or []
    ctx.check(result.get("status") == "inactive", f"for_each ended {result.get('status')!r}")
    ctx.check(
        sorted(titles) == sorted(in_graph),
        f"for_each collected {len(titles)} titles but Neo4j holds {len(in_graph)}",
    )
    ctx.check(
        resolved.get("trail") == "[]" * len(in_graph),
        f"for_each made {str(resolved.get('trail')).count('[')} passes for {len(in_graph)} tickets",
    )
    return f"{len(created)} created tickets found once each; for_each made {len(in_graph)} passes"


@scenario(
    id="smoke.runtime.bad-input",
    category="Runtime / Robustness",
    description="Send malformed and hostile run requests: broken JSON, wrong types, unknown ids, "
    "a 200 kB value, control characters.",
    expected="No request produces an HTTP 5xx.",
    tool=TOOL,
    order=130,
)
def bad_input(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    results = fz.probe_bad_inputs(ctx.admin, space_id, fixtures)
    # The unknown-space 500 is tracked by its own regression scenario.
    crashes = [r for r in results if (r["status"] >= 500 or r["status"] == 0) and r["name"] != "unknown space"]
    ctx.check(
        not crashes,
        f"{len(crashes)} malformed request(s) crashed the API: {[(r['name'], r['status']) for r in crashes]}",
        "\n".join(f"{r['name']}: HTTP {r['status']} {r['body']}" for r in crashes),
    )
    lenient = [r["name"] for r in results if not r["ok"] and r["status"] < 500]
    return f"{len(results)} malformed requests, none crashed; accepted without complaint: {lenient}"


@scenario(
    id="smoke.runtime.http-step-guard",
    category="Runtime / Security",
    description="Author HTTP steps that point at this machine and at the cloud metadata address "
    "(127.0.0.1, localhost, 169.254.169.254), then run them.",
    expected="Each run ends in an error that says the address is blocked; no request is made.",
    tool=TOOL,
    order=140,
)
def http_step_guard(ctx):
    space_id = smoke_space(ctx)
    builder = ctx.builder(space_id)
    targets = {
        "loopback": "http://127.0.0.1:8765/healthz",
        "localhost": "http://localhost:8765/healthz",
        "metadata": "http://169.254.169.254/latest/meta-data/",
    }
    reached = []
    for name, endpoint in targets.items():
        builder.http(f"http_{name}", endpoint, as_sequence=True)
        response = ctx.admin.post(
            f"/api/spaces/{space_id}/sequences/{builder.sequences[f'http_{name}']}/run", {"params": {}}
        )
        body = response.json() if response.status_code == 200 else {}
        if body.get("status") != "error" or "blocked" not in str(body.get("message") or "").lower():
            reached.append(f"{endpoint}: HTTP {response.status_code} {response.text[:200]}")
    ctx.check(not reached, f"{len(reached)} internal address(es) were not refused: {reached}")
    return f"{len(targets)} internal targets refused as blocked addresses"
