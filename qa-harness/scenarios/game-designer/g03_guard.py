"""Runaway loops: the loop-guard limit, how the failure reads, recovery, and what a tight
loop does to everyone else on the instance.

The engine has no wall-clock timeout for a run, so "the timeout" is measured as how long a
runaway loop holds its request and the instance; see ``gd.guard.instance-freeze``.
"""

import os
import sys
import threading
import time

import httpx

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _quest as quest  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime API + Neo4j"
RUNAWAY = {"go": "yes"}


def _timed_run(client, w, name: str, params: dict, timeout: float = 300.0):
    started = time.monotonic()
    response = client.post(
        f"/api/spaces/{w.space_id}/sequences/{w.sequences[name]}/run", {"params": params}, timeout=timeout
    )
    elapsed = time.monotonic() - started
    try:
        body = response.json()
    except ValueError:
        body = {"raw": response.text[:300]}
    return response, body if isinstance(body, dict) else {"raw": body}, elapsed


@scenario(
    id="gd.guard.default-limit",
    category="Loop guard",
    description="A 'while' loop whose exit condition never changes, saved with no maximum: run it and see where and how it stops, "
    "then run the same sequence again with an input that ends it.",
    expected="The run stops at the default cap of 1000 passes with status 'error' and a message that names the limit and "
    "what to do; the next run of the same sequence, with the exit condition false, finishes normally.",
    tool=TOOL,
    order=400,
)
def default_limit(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Guard")
    quest.spawn(ctx, w, hero)
    client = quest.bulk_client(ctx)
    ctx.step(f"POST .../sequences/<forever default>/run with {{'hero': {hero!r}, 'go': 'yes'}} (loop: for_while go = yes, no max_iterations)")
    response, body, elapsed = _timed_run(client, w, "forever default", {"hero": hero, **RUNAWAY})
    message = str(body.get("message") or body.get("error") or "")
    ctx.check(response.status_code == 200 and body.get("status") == "error",
              f"HTTP {response.status_code}, status {body.get('status')!r}: {message[:200]}")
    ctx.check(quest.passes(body) == 1000, f"the loop stopped after {quest.passes(body)} passes, expected the default cap of 1000")
    ctx.check("1000" in message and "maximum iterations" in message, f"the message does not name the limit and the fix: {message!r}")
    ctx.step("run the same sequence again with go = 'no' (recovery)")
    again = ctx.admin.run_sequence(w.space_id, w.sequences["forever default"], {"hero": hero, "go": "no"})
    ctx.check(again.get("status") == "inactive" and quest.passes(again) == 0,
              f"the recovery run ended {again.get('status')!r} after {quest.passes(again)} passes: {again.get('message')}")
    health = ctx.admin.healthz(deep=True)
    ctx.check(health.status_code == 200, f"/healthz?deep=1 answered {health.status_code} after the runaway run")
    return (
        f"stopped at 1000 passes (2000 steps) after {elapsed:.2f} s, {1000 / elapsed:.0f} passes/s, "
        f"{len(response.content) // 1024} kB response; message: {message!r}; recovery run finished"
    )


@scenario(
    id="gd.guard.explicit-limit-and-recovery",
    category="Loop guard",
    description="A runaway loop that changes the hero on every pass, capped at 5 passes: check the failure, what is left "
    "in Neo4j, and that the hero can keep playing.",
    expected="Status 'error' after exactly 5 passes with a message naming the limit of 5; the 5 completed turns stay on the "
    "hero (no rollback, no extra pass); a normal 5-turn run on the same hero then works.",
    tool=TOOL,
    order=410,
)
def explicit_limit(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Capped")
    quest.spawn(ctx, w, hero)
    response, body, elapsed = _timed_run(ctx.admin, w, "forever cap5", {"hero": hero, **RUNAWAY})
    message = str(body.get("message") or "")
    ctx.check(response.status_code == 200 and body.get("status") == "error",
              f"HTTP {response.status_code}, status {body.get('status')!r}: {message[:200]}")
    ctx.check(quest.passes(body) == 5 and " 5 " in message, f"{quest.passes(body)} passes; message {message!r}")
    state = quest.hero_state(ctx, w, hero)
    ctx.check(state["turns"] == 5, f"the hero has {state['turns']} turns after the failed run, expected the 5 completed passes")
    audited = quest.catalog(ctx).audit_runs(w.sequences["forever cap5"], hero)
    after = ctx.admin.run_sequence(w.space_id, w.sequences["play 5 turns"], {"hero": hero})
    ctx.check(after.get("status") == "inactive", f"the hero could not keep playing: {after.get('status')!r} {after.get('message')}")
    final = quest.hero_state(ctx, w, hero)
    ctx.check(final["turns"] == 10, f"the hero has {final['turns']} turns after 5 capped + 5 normal, expected 10")
    return (
        f"error after 5 passes in {int(elapsed * 1000)} ms; the 5 turns stayed on the hero; "
        f"{audited} audit row(s) for the failed run; 5 more turns then ran normally"
    )


@scenario(
    id="gd.guard.count-over-cap",
    category="Loop guard",
    description="A count loop of 2000 passes saved without raising the 1000-pass maximum (create_sequence accepts it): run it.",
    expected="A refusal the caller can act on: a 4xx answer or status 'error' with the reason. Not a server error.",
    tool=TOOL,
    order=420,
    defect={
        "key": "runtime:for-count-over-cap-saved-then-500",
        "severity": "P2",
        "component": "runtime",
        "title": "A count loop above the 1000-pass cap saves without complaint, then every run is HTTP 500",
        "area": "Loops",
        "leverage": 2,
    },
)
def count_over_cap(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Over")
    quest.spawn(ctx, w, hero)
    response, body, _ = _timed_run(ctx.admin, w, "count over cap", {"hero": hero, **RUNAWAY})
    ctx.check(
        response.status_code < 500,
        f"create_sequence accepted count 2000, then the run answered HTTP {response.status_code}: {response.text[:300]}",
    )
    return f"HTTP {response.status_code}, status {body.get('status')}"


@scenario(
    id="gd.guard.instance-freeze",
    category="Loop guard",
    description=f"While one runaway loop of {quest.FREEZE_CAP} passes is running, use the instance from a second connection: "
    "the health check, the list of runs in flight, and the stop request.",
    expected="The health check answers in under 2 seconds while the loop runs, the run is listed as in flight, and the stop "
    "request ends it. A loop cannot be saved with a limit that would run for days.",
    tool=TOOL,
    order=430,
    defect={
        "key": "runtime:run-blocks-whole-instance-no-timeout",
        "severity": "P1",
        "component": "runtime",
        "title": "While one loop runs the whole instance stops answering (health check, UI, stop button); there is no "
        "run timeout and no upper limit on a loop's cap",
        "area": "Run API / Loops",
        "leverage": 5,
    },
)
def instance_freeze(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Freeze")
    quest.spawn(ctx, w, hero)
    described = ctx.authoring(w.space_id).call("describe_sequence", space_id=w.space_id, sequence_id=w.sequences["forever huge"])
    huge = int(((described.get("sequence") or {}).get("loop_config") or {}).get("max_iterations") or 0)
    ctx.step(f"describe_sequence '{w.prefix} forever huge': loop_config.max_iterations = {huge} (saved, never run)")

    runner, probe = quest.bulk_client(ctx), quest.bulk_client(ctx)
    result: dict = {}

    def run_loop() -> None:
        try:
            response, body, elapsed = _timed_run(runner, w, "forever freeze", {"hero": hero, **RUNAWAY}, timeout=600)
            result.update(http=response.status_code, status=body.get("status"), passes=quest.passes(body),
                          seconds=elapsed, size=len(response.content))
        except Exception as err:  # noqa: BLE001 - recorded as the outcome
            result.update(error=repr(err))

    ctx.step(f"thread A: POST .../sequences/<forever freeze>/run with go = 'yes' (for_while, max_iterations {quest.FREEZE_CAP})")
    thread = threading.Thread(target=run_loop, daemon=True)
    thread.start()
    time.sleep(1.0)

    def timed(label: str, call) -> tuple[str, float]:
        started = time.monotonic()
        try:
            response = call()
            outcome = f"{response.status_code} {response.text[:120]}"
        except httpx.HTTPError as err:
            outcome = type(err).__name__
        seconds = time.monotonic() - started
        ctx.step(f"thread B, {started - begun:.1f} s after the loop started: {label} -> {outcome} after {seconds:.2f} s")
        return outcome, seconds

    begun = time.monotonic() - 1.0
    wait = 2.5  # seconds a designer's browser tab would reasonably wait for each of these
    health = [timed(f"GET /healthz ({wait} s timeout)", lambda: probe.get("/healthz", timeout=wait)) for _ in range(2)]
    in_flight = timed(f"GET /api/sequence/in-flight ({wait} s timeout)",
                      lambda: probe.get("/api/sequence/in-flight", params={"space_id": w.space_id}, timeout=wait))
    stop = timed(f"POST /api/sequence/stop for the sequence ({wait} s timeout)",
                 lambda: probe.post("/api/sequence/stop", {"space_id": w.space_id, "sequence_id": w.sequences["forever freeze"]}, timeout=wait))
    probes_done = time.monotonic() - begun
    thread.join(timeout=600)
    ctx.check(not thread.is_alive() and "error" not in result, f"the runaway run did not come back: {result}")
    ctx.step(
        f"thread A's answer: HTTP {result['http']}, status {result['status']!r}, {result['passes']} passes, "
        f"after {result['seconds']:.1f} s, {result['size'] // 1024} kB"
    )
    ctx.check(probes_done < result["seconds"], f"the probes took {probes_done:.1f} s, longer than the {result['seconds']:.1f} s loop; nothing was measured")
    after = probe.get("/healthz", timeout=30)
    ctx.check(after.status_code == 200, f"/healthz answered {after.status_code} after the loop ended")

    rate = result["passes"] / result["seconds"]
    problems = []
    if any(seconds >= 2.0 for _, seconds in health):
        problems.append(f"/healthz did not answer within {wait} s, twice, while the loop ran ({health[0][0]})")
    if not in_flight[0].startswith("200") or '"runs":[]' in in_flight[0].replace(" ", ""):
        problems.append(f"the list of runs in flight did not show the loop ({in_flight[0][:70]})")
    if result["passes"] >= quest.FREEZE_CAP:
        problems.append(f"the stop request got no answer ({stop[0][:60]}) and the loop ran all {result['passes']} passes, {result['seconds']:.1f} s")
    if huge >= quest.HUGE_CAP:
        problems.append(f"a loop was saved with max_iterations {huge}: at the measured {rate:.0f} passes/s that is "
                        f"{huge / rate / 86400:.1f} days in which nothing else is served, and no run timeout exists")
    ctx.check(not problems, "; ".join(problems))
    return f"instance stayed responsive during a {result['seconds']:.1f} s loop"
