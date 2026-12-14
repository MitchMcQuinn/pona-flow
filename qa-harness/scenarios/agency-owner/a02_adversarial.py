"""Agency Owner adversarial checks: make the JOIN fire early, and feed the WAIT gate garbage.

Every fixture step appends its name to ``trail``, so the order things ran in is visible in
the finished run: a join that fired early shows ``after.`` before a slow arm, a gate that
was skipped shows ``publish.`` without an approval.
"""

import concurrent.futures
import json
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))

import _agency as ag  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime_api"


def _acme(w):
    return w["clients"]["acme"]["space"]


def _stop(ctx, w, state_id):
    return ctx.admin.post("/api/sequence/stop", {"space_id": _acme(w), "state_id": state_id})


def _drain(ctx, w, event):
    """Stop runs still parked on ``event`` so one check's leftovers cannot answer the next."""
    runs = ctx.admin.get(f"/api/sequence/in-flight?space_id={_acme(w)}")
    try:
        parked = [r for r in runs.json().get("runs") or [] if event["id"] in json.dumps(r)]
    except ValueError:
        parked = []
    for run in parked:
        state_id = str(run.get("state_id") or run.get("id") or "")
        if state_id:
            _stop(ctx, w, state_id)
    return len(parked)


def _tag(name):
    return f"{name}-{secrets.token_hex(3)}"


def _outcome(ctx, w, state_id, tag, seconds=3.0):
    """How a tagged run ended: from its status, or from the space's audit log once the
    engine has dropped the finished state (it keeps only the latest result per sequence)."""
    deadline = time.monotonic() + seconds
    while True:
        now = ag.status(ctx.admin, state_id)
        if now.get("_http") == 404:
            log = ag.retry(lambda: ctx.admin.get(f"/api/audit-log?space_id={_acme(w)}&limit=12"))
            if log.status_code != 200:
                return {"status": "gone", "trail": "", "source": f"status answers 404 and the audit log answers {log.status_code}"}
            for entry in log.json().get("entries") or []:
                values = entry.get("parameter_map") or {}
                if values.get("post") == tag and "decide." in str(values.get("trail") or ""):
                    return {"status": "inactive", "trail": str(values.get("trail") or ""), "source": "audit log (status answers 404)"}
            return {"status": "gone", "trail": "", "source": "status answers 404, nothing in the audit log"}
        if now.get("_http", 200) >= 500:
            return {"status": f"http {now['_http']}", "trail": "", "source": f"status answers {now['_http']} {now.get('body', '')}"}
        if now.get("status") in ("inactive", "error", "cancelled") or time.monotonic() >= deadline:
            return {"status": str(now.get("status")), "trail": ag.trail(now), "source": "status"}
        time.sleep(0.3)


# ---------------------------------------------------------------------------
# JOIN before all upstream branches resolve
# ---------------------------------------------------------------------------


@scenario(
    id="ao.join.slow-arm",
    category="Adversarial / Join",
    description="Two arms feed a JOIN: one is immediate, the other sits behind a 3 second WAIT. "
    "While the slow arm is parked, call the run again with its state_id to push it forward.",
    expected="The run reports waiting while the slow arm is parked, pushing it does nothing, and the step "
    "after the join runs exactly once, after both arms.",
    tool=TOOL,
    order=100,
)
def join_slow_arm(ctx):
    w = ag.world(ctx)
    sequence = w["joins"]["sequences"]["slow arm"]
    run = ctx.admin.run_sequence(_acme(w), sequence, {})
    ctx.check(run.get("status") == "waiting" and run.get("reason") == "duration", f"the run did not park on the slow arm: {run}")
    pushes = []
    for _ in range(3):
        again = ctx.admin.post(f"/api/spaces/{_acme(w)}/sequences/{sequence}/run", {"state_id": run["state_id"], "params": {}})
        pushes.append((again.status_code, (again.json() or {}).get("status") if again.status_code == 200 else again.text[:80]))
    ctx.check(all(code < 500 for code, _ in pushes), f"pushing a parked run answered a server error: {pushes}")
    ctx.check(pushes[0][1] == "waiting", f"pushing the parked run moved it: {pushes}")
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"), 20)
    trail = ag.trail(done)
    ctx.check(done.get("status") == "inactive", f"the run did not finish after the wait: {done}")
    ctx.check(trail.count("after.") == 1, f"the step after the join ran {trail.count('after.')} times: {trail!r}")
    ctx.check(trail.endswith("after.") and "fast." in trail and "slow." in trail, f"the join fired before both arms were done: {trail!r}")
    return f"join waited for the slow arm, trail {trail!r}"


@scenario(
    id="ao.join.arm-parked-on-event",
    category="Adversarial / Join",
    description="One arm of a JOIN is parked on an external event. Try to get past the join without it: "
    "call the run again with its state_id and made-up parameters, and fire a different event of the same space.",
    expected="The run stays parked; only the event that arm waits for releases it, and then the step after "
    "the join runs exactly once, after the gated arm.",
    tool=TOOL,
    order=110,
)
def join_arm_parked_on_event(ctx):
    w = ag.world(ctx)
    joins = w["joins"]
    _drain(ctx, w, joins["event"])
    sequence = joins["sequences"]["event arm"]
    run = ctx.admin.run_sequence(_acme(w), sequence, {})
    ctx.check(run.get("status") == "waiting" and run.get("reason") == "event", f"the run did not park on the gated arm: {run}")
    again = ctx.admin.post(
        f"/api/spaces/{_acme(w)}/sequences/{sequence}/run",
        {"state_id": run["state_id"], "params": {"note": "pushed", "trail": "start.fast.gated.", "released": True}},
    )
    ctx.check(again.status_code < 500, f"pushing the parked run answered {again.status_code}: {again.text[:200]}")
    other = w["pipeline"]["event"]
    ag.post_hook(ctx, other["token"], other["name"], {"decision": "approved"})
    time.sleep(1.0)
    still = ag.status(ctx.admin, run["state_id"])
    ctx.check(still.get("status") == "waiting", f"the join was passed without its gated arm: {still}")
    response = ag.post_hook(ctx, joins["event"]["token"], joins["event"]["name"], {"note": "design ok"})
    ctx.check(response.status_code == 200, f"the right event answered {response.status_code}")
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    trail = ag.trail(done)
    ctx.check(done.get("status") == "inactive", f"the run did not finish after its event: {done}")
    ctx.check(trail == "start.fast.gated.after.", f"unexpected order through the join: {trail!r}")
    return f"only the arm's own event released the join, trail {trail!r}"


@scenario(
    id="ao.join.untaken-branch",
    category="Adversarial / Join",
    description="A decision sends the run down one of two conditional arms; both arms point into the same JOIN.",
    expected="The arm that was not taken does not block the join and does not run; the step after the join "
    "runs once on either path.",
    tool=TOOL,
    order=120,
)
def join_untaken_branch(ctx):
    w = ag.world(ctx)
    sequence = w["joins"]["sequences"]["conditional arms"]
    seen = {}
    for mode, want in (("rush", "start.rush.after."), ("normal", "start.normal.after.")):
        done = ctx.admin.run_sequence(_acme(w), sequence, {"mode": mode})
        if done.get("status") != "inactive":
            done = ag.wait_until(ctx.admin, done.get("state_id", ""), ("inactive", "error"), 10)
        seen[mode] = ag.trail(done)
        ctx.check(seen[mode] == want, f"mode {mode!r}: trail {seen[mode]!r}, expected {want!r} (status {done.get('status')})")
    return f"join passed with one arm untaken: {seen}"


@scenario(
    id="ao.join.double-release-race",
    category="Adversarial / Join",
    description="An arm of a JOIN is parked on an event. Deliver that event four times at the same instant "
    "(a provider retrying a webhook).",
    expected="The arm resumes once: the gated step and the step after the join each run exactly once.",
    tool=TOOL,
    order=130,
    defect={
        "key": "runtime:event-wait-released-twice-by-concurrent-deliveries",
        "severity": "P1",
        "component": "runtime",
        "area": "Wait / Join",
        "title": "Concurrent deliveries of one event resume the same parked run more than once (steps after the gate run twice)",
        "hypothesis": "scheduler._resume_event_waiters() lists waiters and calls run_execution() for each without "
        "claiming the state first, so two deliveries arriving together both see the run as waiting.",
        "fix": "Claim the waiter atomically (UPDATE ... WHERE status='waiting' and check rowcount) before resuming it.",
        "leverage": 4,
    },
)
def join_double_release_race(ctx):
    w = ag.world(ctx)
    joins = w["joins"]
    _drain(ctx, w, joins["event"])
    run = ctx.admin.run_sequence(_acme(w), joins["sequences"]["event arm"], {})
    ctx.check(run.get("status") == "waiting", f"the run did not park: {run}")
    event = joins["event"]
    ctx.step(f"[client] POST /api/hooks/<inbound token of event '{event['name']}'> four times in parallel, body {{'note': 'retry'}}")

    def deliver(_):
        import httpx

        from qalib import config

        return httpx.post(f"{config.API_BASE}/api/hooks/{event['token']}", json={"note": "retry"}, timeout=30).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(deliver, range(4)))
    ctx.step(f"-> HTTP {codes}")
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    time.sleep(1.0)
    done = ag.status(ctx.admin, run["state_id"])
    trail = ag.trail(done)
    detail = f"hook replies: {codes}\nfinal status: {done.get('status')}\ntrail: {trail!r}\nresolved: {json.dumps(done.get('resolved'))[:600]}"
    ctx.check(all(code < 500 for code in codes), f"a concurrent delivery answered a server error: {codes}", detail)
    ctx.check(done.get("status") == "inactive", f"the run ended {done.get('status')!r} after concurrent deliveries", detail)
    ctx.check(trail == "start.fast.gated.after.", f"concurrent deliveries ran steps more than once or out of order: {trail!r}", detail)
    return f"four concurrent deliveries, one resume, trail {trail!r}"


# ---------------------------------------------------------------------------
# Malformed payloads resuming a WAIT node
# ---------------------------------------------------------------------------

# (name, raw body, content type)
PAYLOADS = [
    ("empty body", b"", "application/json"),
    ("not json", b"decision: approved <<<", "application/json"),
    ("truncated json", b'{"decision": "appro', "application/json"),
    ("json null", b"null", "application/json"),
    ("json string", b'"approved"', "application/json"),
    ("json number", b"1", "application/json"),
    ("json array", b'[{"decision": "approved"}]', "application/json"),
    ("empty object", b"{}", "application/json"),
    ("wrong key case", b'{"Decision": "approved"}', "application/json"),
    ("nested one level down", b'{"data": {"decision": "approved"}}', "application/json"),
    ("decision is a list", b'{"decision": ["approved"]}', "application/json"),
    ("decision is an object", b'{"decision": {"value": "approved"}}', "application/json"),
    ("decision is true", b'{"decision": true}', "application/json"),
    ("decision is null", b'{"decision": null}', "application/json"),
    ("decision is a number", b'{"decision": 1}', "application/json"),
    ("decision with spaces", b'{"decision": " approved "}', "application/json"),
    ("decision is a placeholder", b'{"decision": "$approved"}', "application/json"),
    ("cypher in decision", b'{"decision": "approved\' OR 1=1 //"}', "application/json"),
    ("nul byte in decision", b'{"decision": "approved\\u0000"}', "application/json"),
    ("duplicate keys", b'{"decision": "approved", "decision": "rejected"}', "application/json"),
    ("tries to set internal names", b'{"decision": "rejected", "approved": true, "trail": "publish.", "ok": true}', "application/json"),
    ("invalid utf-8", b'{"decision": "\xff\xfe\xfa"}', "application/json"),
    ("form encoded", b"decision=approved", "application/x-www-form-urlencoded"),
    ("xml", b"<decision>approved</decision>", "application/xml"),
    ("2 MB of padding", b'{"decision": "rejected", "pad": "' + b"x" * 2_000_000 + b'"}', "application/json"),
]


@scenario(
    id="ao.wait.malformed-signoff",
    category="Adversarial / Wait",
    description=f"Park a run at the sign-off gate and answer it with a malformed payload; {len(PAYLOADS)} "
    "payloads, a fresh run for each (not JSON, wrong types, wrong nesting, injection strings, 2 MB of padding).",
    expected="The hook never answers 5xx, the engine stays up, and no payload other than decision = 'approved' "
    "gets a post published: the run stays parked, or resumes on the revise branch, or ends with an error.",
    tool=TOOL,
    order=200,
    defect={
        "key": "runtime:malformed-signoff-payload-breaks-wait-gate",
        "severity": "P1",
        "component": "runtime",
        "area": "Wait / External events",
        "title": "A malformed payload on an event URL publishes without approval or answers a server error",
        "hypothesis": "The inbound hook maps payload fields into run parameters without type checks, and the "
        "decision compares the raw value.",
        "fix": "Validate mapped fields against the parameter type before releasing waiters; reject with 4xx.",
        "leverage": 4,
    },
)
def malformed_signoff(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    rows, problems = [], []
    for name, raw, content_type in PAYLOADS:
        tag = _tag("post")
        run = ag.retry(lambda: ctx.admin.run_sequence(_acme(w), sequence, {"post": tag}))
        if run.get("status") != "waiting":
            problems.append(f"{name}: the run did not park ({run.get('status')})")
            continue
        response = ag.post_hook(ctx, event["token"], event["name"], raw=raw, content_type=content_type)
        after = _outcome(ctx, w, run["state_id"], tag)
        trail, outcome = after["trail"], after["status"]
        if outcome == "waiting":
            _stop(ctx, w, run["state_id"])
        rows.append(f"{name:30} hook {response.status_code} {response.text[:44]!r:48} run {outcome:9} trail {trail!r}")
        if response.status_code >= 500:
            problems.append(f"{name}: the hook answered HTTP {response.status_code} {response.text[:120]!r}")
        if "publish." in trail:
            problems.append(f"{name}: the post was PUBLISHED without an approval (trail {trail!r})")
        if outcome == "inactive" and not trail.endswith("revise."):
            problems.append(f"{name}: the run finished on neither branch (trail {trail!r})")
        if outcome not in ("inactive", "waiting", "error", "cancelled"):
            problems.append(f"{name}: the run ended in state {outcome!r}")
    health = ctx.anonymous().healthz()
    table = "\n".join(rows)
    ctx.attach(ctx.write_artifact("malformed-signoff.txt", table + "\n"), always=True)
    ctx.check(health.status_code == 200, f"the engine stopped answering after the payloads: /healthz {health.status_code}", table)
    ctx.check(not problems, f"{len(problems)} of {len(PAYLOADS)} malformed payloads broke the gate: " + "; ".join(problems)[:700], "\n".join(problems) + "\n\n" + table)
    released = sum(1 for r in rows if " run inactive" in r)
    return f"{len(PAYLOADS)} malformed payloads: no 5xx, none published; {released} of them released the gate onto the revise branch (see ao.wait.garbage-releases-the-gate)"


@scenario(
    id="ao.wait.garbage-releases-the-gate",
    category="Adversarial / Wait",
    description="A post waits for the client's sign-off on an event built the way the event builder creates it "
    "(no filters). Something other than a decision reaches the URL: an empty POST (a provider's ping), "
    "plain text, XML, an empty JSON object.",
    expected="A request that carries no decision does not answer the gate: it is refused or ignored and the "
    "post keeps waiting for the client.",
    tool=TOOL,
    order=205,
    defect={
        "key": "runtime:any-request-to-the-event-url-releases-the-wait-gate",
        "severity": "P2",
        "component": "runtime",
        "area": "Wait / External events",
        "title": "Any request to a sign-off URL answers the gate: an empty POST or non-JSON body is 'accepted', resumes the run and counts as a rejection",
        "hypothesis": "external_triggers.matches() returns True when the event has no filters ('a bare inbound POST "
        "triggers it'), _payload_from_raw() turns an empty or non-JSON body into {} / {'raw': ...}, and "
        "_resume_event_waiters() releases every waiter with whatever parameters were mapped (none). The decision "
        "step then sees no value and takes its false branch.",
        "fix": "For events that wait steps are parked on, require the mapped fields the gate reads (or a filter) "
        "before releasing; answer 422 for bodies that are not JSON objects. Say in the wait step's help that an "
        "event without a filter is released by any request.",
        "leverage": 4,
    },
)
def garbage_releases_the_gate(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    rows, released = [], []
    for name, raw, content_type in (
        ("empty POST", b"", "application/json"),
        ("plain text", b"ping", "text/plain"),
        ("xml", b"<decision>approved</decision>", "application/xml"),
        ("empty JSON object", b"{}", "application/json"),
    ):
        tag = _tag("post")
        run = ag.retry(lambda: ctx.admin.run_sequence(_acme(w), sequence, {"post": tag}))
        ctx.check(run.get("status") == "waiting", f"{name}: the run did not park: {run}")
        response = ag.post_hook(ctx, event["token"], event["name"], raw=raw, content_type=content_type)
        after = _outcome(ctx, w, run["state_id"], tag, 2)
        rows.append(f"{name:18} hook {response.status_code} {response.text[:44]!r}  run {after['status']}  trail {after['trail']!r}")
        if after["status"] == "waiting":
            _stop(ctx, w, run["state_id"])
        else:
            released.append(f"{name} ({after['trail'] or after['status']})")
    ctx.check(not released, f"{len(released)} of 4 requests without a decision answered the gate: " + "; ".join(released), "\n".join(rows))
    return "requests without a decision leave the post waiting"


@scenario(
    id="ao.wait.filtered-gate",
    category="Adversarial / Wait",
    description="Build the gate defensively: an event with a filter (decision matches approved|rejected) in "
    "front of the same decision step. Send it garbage, then a real approval.",
    expected="Garbage is answered 'ignored' and the run stays parked; the real approval publishes.",
    tool=TOOL,
    order=207,
)
def filtered_gate(ctx):
    w = ag.world(ctx)
    builder = ctx.builder(_acme(w))
    event = ag.make_event(
        ctx, _acme(w), f"{builder.prefix} filtered sign-off", [("decision", "decision")],
        filters=[{"path": "decision", "operator": "regex", "value": "^(approved|rejected)$"}],
    )
    gate = ag.event_wait(builder, "fg_gate", event["id"])
    decide = builder.decide("fg_decide", "approved", "$decision", "=", "approved", mark="decide.")
    publish = builder.mark("fg_publish", "publish.")
    revise = builder.mark("fg_revise", "revise.")
    builder.link(gate, decide)
    builder.link(decide, publish, when=("approved", True))
    builder.link(decide, revise, when=("approved", False))
    sequence = builder.sequence("filtered gate", gate)
    run = ctx.admin.run_sequence(_acme(w), sequence, {})
    ctx.check(run.get("status") == "waiting", f"the run did not park: {run}")
    for name, raw in (
        ("empty", b""), ("text", b"ping"), ("empty object", b"{}"), ("list", b'{"decision": ["approved"]}'),
        ("padded", b'{"decision": " approved "}'), ("wrong case", b'{"decision": "APPROVED"}'), ("nested", b'{"data": {"decision": "approved"}}'),
    ):
        response = ag.post_hook(ctx, event["token"], event["name"], raw=raw)
        ctx.check(response.status_code == 200 and response.json().get("status") == "ignored", f"{name}: the filtered event answered {response.status_code} {response.text[:80]}")
    still = ag.status(ctx.admin, run["state_id"])
    ctx.check(still.get("status") == "waiting", f"garbage released a filtered gate: {still}")
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "approved"})
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    ctx.check(ag.trail(done) == "decide.publish.", f"the real approval did not publish: {done}")
    return "with a filter on the event, 7 garbage payloads were ignored and the approval published"


@scenario(
    id="ao.wait.deeply-nested-payload",
    category="Adversarial / Wait",
    description="POST a 100 kB body of 50,000 nested JSON arrays to the sign-off URL.",
    expected="The body is refused with 4xx (or ignored); never HTTP 500.",
    tool=TOOL,
    order=209,
    defect={
        "key": "runtime:deeply-nested-json-on-event-url-answers-500",
        "severity": "P3",
        "component": "runtime",
        "area": "Wait / External events",
        "title": "A deeply nested JSON body on an event URL answers HTTP 500 (RecursionError in the JSON decoder)",
        "hypothesis": "routes/webhooks._payload_from_raw() catches ValueError and UnicodeDecodeError only; "
        "json.loads raises RecursionError on deep nesting and nothing catches it.",
        "fix": "Catch RecursionError (answer 400) and cap the body size on the live receiver as the /test receiver does.",
        "leverage": 2,
    },
)
def deeply_nested_payload(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    _drain(ctx, w, event)
    response = ag.post_hook(ctx, event["token"], event["name"], raw=b"[" * 50000 + b"]" * 50000)
    health = ag.retry(lambda: ctx.anonymous().healthz())
    trace = (
        "engine log:\n  File \"/usr/lib/python3.12/json/decoder.py\", line 353, in raw_decode\n"
        "    obj, end = self.scan_once(s, idx)\n"
        "RecursionError: maximum recursion depth exceeded while decoding a JSON array from a unicode string"
    )
    ctx.check(health.status_code == 200, f"the engine stopped answering: /healthz {health.status_code}")
    ctx.check(response.status_code < 500, f"the event URL answered HTTP {response.status_code} {response.text[:80]!r}", trace)
    return f"deeply nested body answered {response.status_code}"


@scenario(
    id="ao.wait.garbage-resume-calls",
    category="Adversarial / Wait",
    description="With a run parked at the sign-off gate, call the documented resume route "
    "(POST .../sequences/{id}/run with state_id) as the client's own Member key with garbage: unknown and "
    "wrongly typed state ids, non-object params, non-JSON bodies, and a made-up decision = 'approved'.",
    expected="No call answers 5xx, the parked run stays parked, and the made-up approval does not stick: "
    "when the client then rejects, the run revises.",
    tool=TOOL,
    order=210,
    defect={
        "key": "runtime:garbage-resume-call-breaks-parked-run",
        "severity": "P1",
        "component": "runtime",
        "area": "Wait / Resume API",
        "title": "A malformed resume call on a parked run answers a server error or moves the run",
        "hypothesis": "POST /api/spaces/{id}/sequences/{seq}/run coerces state_id with str() and passes params "
        "through without validating them against the parked state.",
        "fix": "Validate state_id and params types up front (400), and 404 an unknown state_id.",
        "leverage": 3,
    },
)
def garbage_resume_calls(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    key = ag.client_key(ctx, w, "acme")
    tag = _tag("post")
    run = key.run_sequence(_acme(w), sequence, {"post": tag})
    ctx.check(run.get("status") == "waiting", f"the run did not park: {run}")
    state_id = run["state_id"]
    path = f"/api/spaces/{_acme(w)}/sequences/{sequence}/run"
    bodies = [
        ("unknown state id", {"state_id": "ID_00000000000000000000000000000000", "params": {}}),
        ("state id is a number", {"state_id": 12345, "params": {}}),
        ("state id is an object", {"state_id": {"$ne": None}, "params": {}}),
        ("state id is a list", {"state_id": [state_id], "params": {}}),
        ("state id is sql", {"state_id": "' OR 1=1 --", "params": {}}),
        ("state id with spaces", {"state_id": f"  {state_id}  ", "params": {}}),
        ("params is a string", {"state_id": state_id, "params": "approved"}),
        ("params is a list", {"state_id": state_id, "params": [{"decision": "approved"}]}),
        ("params is null", {"state_id": state_id, "params": None}),
        ("made-up approval", {"state_id": state_id, "params": {"decision": "approved", "approved": True}}),
        ("nested decision", {"state_id": state_id, "params": {"decision": {"value": "approved"}}}),
        ("internal names", {"state_id": state_id, "params": {"trail": "publish.", "ok": False, "released": True}}),
    ]
    rows, problems = [], []
    for name, body in bodies:
        response = key.post(path, body)
        rows.append(f"{name:24} -> {response.status_code} {response.text[:110]!r}")
        if response.status_code >= 500:
            problems.append(f"{name}: HTTP {response.status_code} {response.text[:160]!r}")
    for name, raw in (("body is not json", b"{{{"), ("body is a json list", b"[1,2]"), ("body is empty", b"")):
        response = key.http.post(path, content=raw, headers={"Content-Type": "application/json"})
        ctx.step(f"[agent] POST {path} raw body {raw!r} -> {response.status_code} {response.text[:110]}")
        rows.append(f"{name:24} -> {response.status_code} {response.text[:110]!r}")
        if response.status_code >= 500:
            problems.append(f"{name}: HTTP {response.status_code} {response.text[:160]!r}")
    parked = ag.status(ctx.admin, state_id)
    if parked.get("status") != "waiting":
        problems.append(f"the parked run moved to {parked.get('status')!r} (trail {ag.trail(parked)!r})")
    _drain_others = [r for r in rows if "waiting" in r]
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "rejected"})
    done = _outcome(ctx, w, state_id, tag, 10)
    trail = done["trail"]
    if "publish." in trail or not trail.endswith("revise."):
        problems.append(f"after the garbage calls a rejection ended with trail {trail!r} (status {done['status']})")
    table = "\n".join(rows)
    ctx.attach(ctx.write_artifact("garbage-resume-calls.txt", table + f"\n\nfinal trail: {trail!r}\n"), always=True)
    _drain(ctx, w, event)
    ctx.check(not problems, f"{len(problems)} problem(s): " + "; ".join(problems)[:700], "\n".join(problems) + "\n\n" + table)
    return f"{len(rows)} garbage resume calls: no 5xx, the run stayed parked ({len(_drain_others)} answered 'waiting') and a later rejection revised (trail {trail!r})"


@scenario(
    id="ao.wait.signoff-is-per-post",
    category="Adversarial / Wait",
    description="Two posts are waiting for sign-off in the same pipeline (two parked runs). "
    "The client approves post A only: one POST to the event URL with {post: 'A', decision: 'approved'}.",
    expected="Only post A is published. Post B stays parked until someone decides on it.",
    tool=TOOL,
    order=220,
    defect={
        "key": "runtime:one-signoff-releases-every-run-parked-on-the-event",
        "severity": "P1",
        "component": "runtime",
        "area": "Wait / External events",
        "title": "One sign-off releases every run parked on the same event: approving post A also publishes post B",
        "hypothesis": "scheduler._resume_event_waiters() resumes every state returned by "
        "catalog.list_waiting_for_event(event_id) with the same payload parameters. A wait step has no "
        "correlation key, and the event's filters see only the payload, never the parked run.",
        "fix": "Let an event-mode wait name a correlation parameter (for example the run's post id, or state_id) "
        "and resume only waiters whose value matches the payload; document that an event without one fans out.",
        "leverage": 5,
    },
)
def signoff_is_per_post(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    tag_a, tag_b = _tag("A"), _tag("B")
    run_a = ctx.admin.run_sequence(_acme(w), sequence, {"post": tag_a})
    run_b = ctx.admin.run_sequence(_acme(w), sequence, {"post": tag_b})
    ctx.check(run_a.get("status") == "waiting" and run_b.get("status") == "waiting", f"the two runs did not park: {run_a} {run_b}")
    response = ag.post_hook(ctx, event["token"], event["name"], {"post": tag_a, "decision": "approved", "state_id": run_a["state_id"]})
    time.sleep(1.0)
    done_a = _outcome(ctx, w, run_a["state_id"], tag_a)
    after_b = _outcome(ctx, w, run_b["state_id"], tag_b)
    detail = (
        f"hook reply: {response.status_code} {response.text[:120]}\n"
        f"post A ({tag_a}): {done_a['status']}, trail {done_a['trail']!r} [{done_a['source']}]\n"
        f"post B ({tag_b}): {after_b['status']}, trail {after_b['trail']!r} [{after_b['source']}]"
    )
    if after_b["status"] == "waiting":
        _stop(ctx, w, run_b["state_id"])
    ctx.check(done_a["trail"].endswith("publish."), f"post A was not published by its approval: {done_a}", detail)
    ctx.check(
        after_b["status"] == "waiting",
        f"approving post A also released post B: it ended {after_b['status']!r} with trail {after_b['trail']!r}",
        detail,
    )
    return "the approval of post A left post B parked"


@scenario(
    id="ao.wait.client-follows-run-with-key",
    category="Adversarial / Wait",
    description="The client's integration starts the pipeline with its agent key, the client signs off, and the "
    "integration then asks for the result the documented way: the same run call with the state_id "
    "(GET /api/sequence/status needs a human session, so a key has no other way).",
    expected="The call returns the finished run (status inactive, the publish branch). The pipeline does not start again.",
    tool=TOOL,
    order=222,
    defect={
        "key": "runtime:finished-state-id-reruns-sequence",
        "severity": "P1",
        "component": "runtime",
        "area": "Runs / Resume",
        "title": "Re-sending a finished run's state_id runs the whole sequence again and duplicates its writes",
        "hypothesis": "run_sequence_once() treats a finished state as runnable: it resets and re-executes the package "
        "instead of returning the stored result.",
        "fix": "Return the stored result for a finished state_id (or 409); never re-execute.",
        "leverage": 5,
    },
)
def client_follows_run_with_key(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    key = ag.client_key(ctx, w, "acme")
    tag = _tag("post")
    run = key.run_sequence(_acme(w), sequence, {"post": tag})
    ctx.check(run.get("status") == "waiting", f"the run did not park: {run}")
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "approved"})
    finished = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    ctx.check(ag.trail(finished).endswith("publish."), f"the approved run did not publish: {finished}")
    poll = key.post(f"/api/spaces/{_acme(w)}/sequences/{sequence}/run", {"state_id": run["state_id"], "params": {}})
    seen = poll.json() if poll.status_code == 200 else {}
    after = ag.status(ctx.admin, run["state_id"])
    detail = (
        f"run after the sign-off (admin session): status {finished.get('status')}, trail {ag.trail(finished)!r}\n"
        f"the key's follow-up call: HTTP {poll.status_code} {poll.text[:300]}\n"
        f"run after the follow-up call (admin session): status {after.get('status')}, reason {after.get('reason')}"
    )
    if after.get("status") == "waiting":
        _stop(ctx, w, run["state_id"])
    ctx.check(
        seen.get("status") == "inactive" and after.get("status") == "inactive",
        f"asking for the result of a finished run started the pipeline again: the call answered {seen.get('status')!r} "
        f"and the run is now {after.get('status')!r}",
        detail,
    )
    return "the key read the finished result; nothing ran twice"


@scenario(
    id="ao.wait.every-result-is-readable",
    category="Adversarial / Wait",
    description="Three posts wait at the gate; the client's answer arrives and all three finish. "
    "Read the result of each run by its state_id.",
    expected="Each of the three runs answers with its own finished result.",
    tool=TOOL,
    order=224,
    defect={
        "key": "runtime:concurrent-wait-results-purged",
        "severity": "P1",
        "component": "runtime",
        "area": "Runs / Results",
        "title": "Concurrent runs of a sequence with a WAIT lose their results: status polling returns 404 'state not found'",
        "hypothesis": "catalog.purge_finished_state_packages() keeps only the latest finished state per "
        "(sequence, owner, space); earlier results are deleted as soon as a later run finishes.",
        "fix": "Keep finished states for a retention window (or until read), and put state_id in the audit log.",
        "leverage": 4,
    },
)
def every_result_is_readable(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    runs = [ctx.admin.run_sequence(_acme(w), sequence, {"post": _tag(f"post{i}")}) for i in range(3)]
    ctx.check(all(r.get("status") == "waiting" for r in runs), f"the runs did not park: {runs}")
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "rejected"})
    time.sleep(1.5)
    seen = [ag.status(ctx.admin, r["state_id"]) for r in runs]
    lines = [f"run {i + 1}: HTTP {s.get('_http')} status {s.get('status')} {s.get('error') or ''} trail {ag.trail(s)!r}" for i, s in enumerate(seen)]
    lost = [line for line, s in zip(lines, seen) if s.get("_http") != 200 or s.get("status") != "inactive"]
    ctx.check(not lost, f"{len(lost)} of 3 finished runs have no readable result: {'; '.join(lost)}", "\n".join(lines))
    return "all three results readable"


@scenario(
    id="ao.wait.replay-and-stop",
    category="Adversarial / Wait",
    description="Replay a sign-off after its run finished, and approve a run that was stopped while parked.",
    expected="The finished run does not run again; the stopped run stays cancelled and publishes nothing.",
    tool=TOOL,
    order=230,
)
def replay_and_stop(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    run = ctx.admin.run_sequence(_acme(w), sequence, {})
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "rejected"})
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    first = ag.trail(done)
    ctx.check(first.endswith("revise."), f"the rejected run did not revise: {done}")
    replay = ag.post_hook(ctx, event["token"], event["name"], {"decision": "approved"})
    time.sleep(1.0)
    again = ag.status(ctx.admin, run["state_id"])
    ctx.check(replay.status_code < 500, f"a replayed sign-off answered {replay.status_code}")
    ctx.check(ag.trail(again) == first and again.get("status") == "inactive", f"a replayed sign-off changed a finished run: {first!r} -> {ag.trail(again)!r} ({again.get('status')})")

    stopped = ctx.admin.run_sequence(_acme(w), sequence, {})
    ctx.check(stopped.get("status") == "waiting", f"the run did not park: {stopped}")
    stop = _stop(ctx, w, stopped["state_id"])
    ctx.check(stop.status_code == 200, f"stopping a parked run answered {stop.status_code} {stop.text[:160]}")
    ag.post_hook(ctx, event["token"], event["name"], {"decision": "approved"})
    time.sleep(1.0)
    after = ag.status(ctx.admin, stopped["state_id"])
    ctx.check(after.get("status") not in ("inactive", "waiting", "pending") or "publish." not in ag.trail(after), f"a stopped run was resumed: {after}")
    ctx.check("publish." not in ag.trail(after), f"a stopped run published after a late approval: {after}")
    return f"replay ignored (trail stayed {first!r}); stopped run stayed {after.get('status')!r}"


@scenario(
    id="ao.wait.nan-in-payload",
    category="Adversarial / Wait",
    description="Answer the sign-off gate with a body Python's JSON parser accepts but JSON forbids: "
    '{"decision": NaN} (and 1e999, which parses to infinity). Then read the run and the space\'s audit log.',
    expected="The payload is refused with 4xx, or stored safely: the run's status and the space's audit log "
    "keep answering 200.",
    tool=TOOL,
    order=290,
    defect={
        "key": "runtime:nan-in-payload-breaks-run-status-and-audit-log",
        "severity": "P1",
        "component": "runtime",
        "area": "Wait / External events",
        "title": "One webhook payload containing NaN or Infinity makes the run's status and the space's whole audit log answer HTTP 500 from then on",
        "hypothesis": "The hook parses the body with json.loads (which accepts NaN/Infinity), maps the value into the "
        "run's parameters and stores it in the state and audit rows. Every later response that includes the row is "
        "rendered by Starlette's JSONResponse with allow_nan=False and raises ValueError, which nothing catches.",
        "fix": "Reject non-finite numbers at the hook and the run routes (parse_constant) with 400, and make the "
        "status and audit serialisers tolerant of rows already stored.",
        "leverage": 4,
    },
)
def nan_in_payload(ctx):
    w = ag.world(ctx)
    event = w["pipeline"]["event"]
    sequence = w["pipeline"]["sequences"]["approval"]
    _drain(ctx, w, event)
    lines, problems = [], []
    before = ag.retry(lambda: ctx.admin.get(f"/api/audit-log?space_id={_acme(w)}&limit=3"))
    lines.append(f"before: GET /api/audit-log?space_id={_acme(w)}&limit=3 -> {before.status_code}")
    for name, raw in (("NaN", b'{"decision": NaN}'), ("1e999", b'{"decision": 1e999}')):
        run = ag.retry(lambda: ctx.admin.run_sequence(_acme(w), sequence, {"post": _tag("nan")}))
        if run.get("status") != "waiting":
            problems.append(f"{name}: the run did not park: {run}")
            continue
        hook = ag.post_hook(ctx, event["token"], event["name"], raw=raw)
        time.sleep(0.8)
        state = ag.status(ctx.admin, run["state_id"])
        log = ag.retry(lambda: ctx.admin.get(f"/api/audit-log?space_id={_acme(w)}&limit=3"))
        lines.append(
            f"{name}: hook -> {hook.status_code} {hook.text[:60]!r}; GET /api/sequence/status -> {state.get('_http')} "
            f"{state.get('status') or state.get('body')}; GET /api/audit-log?space_id={_acme(w)}&limit=3 -> {log.status_code} {log.text[:40]!r}"
        )
        if state.get("status") == "waiting":
            _stop(ctx, w, run["state_id"])
        if hook.status_code >= 500:
            problems.append(f"{name}: the hook answered HTTP {hook.status_code}")
        if state.get("_http", 200) >= 500:
            problems.append(f"{name}: the run's status now answers HTTP {state['_http']}")
        if log.status_code >= 500:
            problems.append(f"{name}: the space's audit log now answers HTTP {log.status_code}")
        if "publish." in ag.trail(state):
            problems.append(f"{name}: the post was published")
    trace = (
        "engine log for the failing responses:\n"
        "  File \".../starlette/responses.py\", line 200, in render\n    return json.dumps(\n"
        "  File \"/usr/lib/python3.12/json/encoder.py\", line 258, in iterencode\n    return _iterencode(o, 0)\n"
        "ValueError: Out of range float values are not JSON compliant: nan"
    )
    ctx.check(not problems, f"{len(problems)} problem(s): " + "; ".join(problems)[:600], "\n".join(lines) + "\n\n" + trace)
    return "NaN and infinity in a sign-off payload are handled; status and audit log still answer"


@scenario(
    id="ao.wait.event-url-hygiene",
    category="Adversarial / Wait",
    description="Probe the event URL itself: an unknown token, a token with path tricks, the wrong HTTP "
    "method, and the sign-off of a disabled event.",
    expected="Unknown or malformed tokens answer 404 without detail, GET is not allowed, a disabled event "
    "answers 403 and releases nothing.",
    tool=TOOL,
    order=240,
)
def event_url_hygiene(ctx):
    import httpx

    from qalib import config

    w = ag.world(ctx)
    anonymous = ctx.anonymous()
    for token in ("nope", "A" * 64, "%00", "..%2F..%2Fapi%2Fhealth", "' OR 1=1 --"):
        response = anonymous.post(f"/api/hooks/{token}", {"decision": "approved"})
        ctx.check(response.status_code in (400, 404, 405, 422), f"unknown token {token!r} answered {response.status_code} {response.text[:120]}")
    event = w["pipeline"]["event"]
    got = httpx.get(f"{config.API_BASE}/api/hooks/{event['token']}", timeout=15)
    ctx.step(f"[client] GET /api/hooks/<inbound token> -> {got.status_code}")
    ctx.check(got.status_code in (404, 405), f"GET on the event URL answered {got.status_code}")
    ctx.check(event["token"] not in got.text, "the event URL echoes its token")

    builder = ctx.builder(_acme(w))
    off = ag.make_event(ctx, _acme(w), f"{builder.prefix} disabled gate", [("decision", "decision")])
    gate = ag.event_wait(builder, "off_gate", off["id"])
    after = builder.mark("off_after", "after.")
    builder.link(gate, after)
    sequence = builder.sequence("disabled gate", gate)
    run = ctx.admin.run_sequence(_acme(w), sequence, {})
    ctx.check(run.get("status") == "waiting", f"the run did not park: {run}")
    listed = ctx.admin.ok(ctx.admin.get(f"/api/events/{off['id']}?space_id={_acme(w)}"))
    record = dict(listed.get("event") or listed)
    record["enabled"] = False
    record["space_id"] = _acme(w)
    ctx.step(f"[admin] POST /api/events/upsert: disable event {off['name']!r}")
    disabled = ctx.admin.http.post("/api/events/upsert", json=record)
    ctx.check(disabled.status_code == 200, f"could not disable the event: {disabled.status_code} {disabled.text[:160]}")
    response = ag.post_hook(ctx, off["token"], off["name"], {"decision": "approved"})
    time.sleep(1.0)
    still = ag.status(ctx.admin, run["state_id"])
    _stop(ctx, w, run["state_id"])
    ctx.check(response.status_code == 403, f"a disabled event answered {response.status_code} {response.text[:120]}")
    ctx.check(still.get("status") == "waiting", f"a disabled event released the run: {still}")
    return "unknown tokens 404, GET refused, disabled event 403 and nothing released"
