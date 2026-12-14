#!/usr/bin/env python3
"""
API and state-machine fuzzer for the sequence runtime.

It authors one small sequence per runtime feature (through the authoring MCP), predicts
what each run must do from a model, then fires many runs at once and compares every
result with the prediction.

Fixtures (``build_fixtures``) and what the model says about them:

    linear    a -> b -> c                               trail "a.b.c."
    branch    start -> check($amount > 100) -> big|small  trail by amount; conditional edges
    wait      before -> WAIT 1s -> after                parks as "waiting", then finishes
    join      start -> (a | b) -> JOIN -> end           both branches once, join once, end last
    for       head <-> body, loop for count=3           exactly 3 passes
    while     gate -> head -> body -> tail -> head      for_while: 3 passes, or 0 when false at entry
    runaway   same cycle, condition never changes       stopped by max_iterations with status "error"
    create    saved create-INSTANCE query, required $title  pauses "pending" without title (HITL)
    for_each  read tickets -> [ -> ] cycle               one pass per ticket, collects every title

Every step appends a token to the run parameter ``trail``, so a run's ``resolved.trail``
is the exact order its steps executed in.

Library use::

    fixtures = build_fixtures(ctx.builder(space_id))
    report = fuzz(ctx.admin, space_id, fixtures, runs=40, concurrency=8, seed=7)
    ctx.check(not report.mismatches, report.summary())

Command line::

    qa-harness/.venv/bin/python qa-harness/tools/fuzz_runtime.py --runs 60 --concurrency 12
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from qalib.authoring import AuthoringMCP  # noqa: E402
from qalib.client import TERMINAL_STATUSES, ApiError, PonaClient  # noqa: E402
from qalib.flows import FlowBuilder  # noqa: E402
from qalib.redact import mask_output  # noqa: E402

FOR_COUNT = 3
WHILE_PASSES = 3
RUNAWAY_LIMIT = 5
WAIT_SECONDS = 1


@dataclass
class Fixtures:
    """Sequence ids of the authored fixtures, plus what the model needs to know about them."""

    space_id: str
    prefix: str
    sequences: dict[str, str]
    ticket_schema: str
    big_flag: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "prefix": self.prefix,
            "sequences": self.sequences,
            "ticket_schema": self.ticket_schema,
            "big_flag": self.big_flag,
        }


def build_fixtures(builder: FlowBuilder) -> Fixtures:
    """Author every fixture sequence in the builder's space."""
    b = builder
    ticket = b.schema("ticket", [{"key": "title", "value_type": "string", "is_required": True, "is_label": True}])

    # linear
    b.chain(b.mark("lin_a", "a."), b.mark("lin_b", "b."), b.mark("lin_c", "c."))
    b.sequence("linear", b.label("lin_a"))

    # conditional branch
    big_flag = f"{b.prefix}_big"
    start = b.mark("br_start", "start.")
    check = b.decide("br_check", big_flag, "$amount", ">", 100, mark="check.")
    big, small = b.mark("br_big", "big."), b.mark("br_small", "small.")
    b.link(start, check)
    b.link(check, big, when=(big_flag, True))
    b.link(check, small, when=(big_flag, False))
    b.sequence("branch", start)

    # wait
    b.chain(b.mark("w_before", "before."), b.wait("w_wait", WAIT_SECONDS), b.mark("w_after", "after."))
    b.sequence("wait", b.label("w_before"))

    # join diamond
    j_start, j_a, j_b = b.mark("j_start", "start."), b.mark("j_a", "a."), b.mark("j_b", "b.")
    j_join, j_end = b.join("j_join"), b.mark("j_end", "end.")
    b.link(j_start, j_a)
    b.link(j_start, j_b)
    b.link(j_a, j_join)
    b.link(j_b, j_join)
    b.link(j_join, j_end)
    b.sequence("join", j_start)

    # for (count)
    f_head, f_body = b.mark("f_head", "h"), b.mark("f_body", "b")
    b.link(f_head, f_body)
    b.link(f_body, f_head)
    b.sequence("for", f_head, loop={"type": "for", "count": FOR_COUNT})

    # for_while. The tested name must be a declared parameter, so a read STEP that takes
    # $keep_going is the entry; the tail flips it to "no" after WHILE_PASSES passes.
    def gate(name: str) -> str:
        return b.read_instances_operation(
            name,
            ticket,
            [{"expression": f"{ticket}.title", "alias": f"{name}_title"}],
            where=[{"property_key": "title", "operator": "=", "value": "$keep_going"}],
            parameters=[{"name": "keep_going", "is_required": True}],
            add_as_sequence=False,
        )["step_label"]

    condition = {"parameter": "keep_going", "operator": "=", "value": "yes"}
    w_gate = gate("wh_gate")
    w_head, w_body = b.mark("wh_head", "h"), b.mark("wh_body", "b")
    w_tail = b.decide(
        "wh_tail",
        f"{b.prefix}_wh_done",
        "$trail",
        "CONTAINS",
        "hb" * WHILE_PASSES,
        assignments=[{"when": "true", "type": "string", "key": "keep_going", "value": "no", "collision": "overwrite"}],
    )
    b.chain(w_gate, w_head, w_body, w_tail)
    b.link(w_tail, w_head)
    b.sequence("while", w_gate, loop={"type": "for_while", "condition": condition, "max_iterations": 20})

    r_gate = gate("rw_gate")
    r_head, r_body = b.mark("rw_head", "h"), b.mark("rw_body", "b")
    b.chain(r_gate, r_head, r_body)
    b.link(r_body, r_head)
    b.sequence(
        "runaway", r_gate, loop={"type": "for_while", "condition": condition, "max_iterations": RUNAWAY_LIMIT}
    )

    # create INSTANCE (required parameter -> human-in-the-loop pause)
    b.create_instance_operation(
        "create ticket", ticket, {"title": "$title"}, [{"name": "title", "is_required": True}]
    )

    # for_each over a read
    listing = b.read_instances_operation(
        "list tickets",
        ticket,
        [{"expression": f"{ticket}.title", "alias": "ticket_title"}],
        add_as_sequence=False,
    )["step_label"]
    e_open, e_close = b.mark("fe_open", "["), b.mark("fe_close", "]")
    b.chain(listing, e_open, e_close)
    b.link(e_close, e_open)
    b.sequence(
        "for_each",
        listing,
        loop={
            "type": "for_each",
            "source": "ticket_title",
            "collect": [{"from": "ticket_title", "as": "titles", "reduce": "list"}],
        },
    )

    return Fixtures(
        space_id=b.space_id,
        prefix=b.prefix,
        sequences=dict(b.sequences),
        ticket_schema=ticket,
        big_flag=big_flag,
    )


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@dataclass
class Case:
    fixture: str
    params: dict[str, Any] = field(default_factory=dict)
    resume: dict[str, Any] | None = None  # answers for a "pending" pause
    token: str = ""

    def describe(self) -> str:
        shown = {k: v for k, v in self.params.items() if k != "qa_token"}
        extra = f" then resume with {self.resume}" if self.resume else ""
        return f"{self.fixture} {json.dumps(shown, ensure_ascii=False)[:160]}{extra}"


@dataclass
class Expected:
    final_status: str = "inactive"
    trail: str | None = None  # exact trail, or None when checked by ``trail_check``
    trail_check: Callable[[str], str] | None = None  # returns "" or a complaint
    statuses: tuple[str, ...] = ()  # statuses that must appear before the final one, in order
    executed: int | None = None
    flags: dict[str, Any] = field(default_factory=dict)  # resolved[name] == value


def _join_trail(trail: str) -> str:
    parts = [p for p in trail.split(".") if p]
    if sorted(parts) != ["a", "b", "end", "start"]:
        return f"expected start, a, b, end exactly once each, got {parts}"
    if parts[0] != "start" or parts[-1] != "end":
        return f"expected start first and end last, got {parts}"
    return ""


def expect(case: Case, fixtures: Fixtures) -> Expected:
    """What the runtime must do for ``case``, derived from the fixture definitions."""
    name, params = case.fixture, case.params
    if name == "linear":
        return Expected(trail="a.b.c.", executed=3)
    if name == "branch":
        is_big = float(params["amount"]) > 100
        return Expected(
            trail="start.check.big." if is_big else "start.check.small.",
            executed=3,
            flags={fixtures.big_flag: is_big},
        )
    if name == "wait":
        return Expected(trail="before.after.", statuses=("waiting",))
    if name == "join":
        return Expected(trail_check=_join_trail, executed=5)
    if name == "for":
        return Expected(trail="hb" * FOR_COUNT, executed=2 * FOR_COUNT)
    if name == "while":
        if params.get("keep_going") == "yes":
            return Expected(trail="hb" * WHILE_PASSES, executed=1 + 3 * WHILE_PASSES, flags={"keep_going": "no"})
        return Expected(trail="", executed=1)
    if name == "runaway":
        return Expected(final_status="error", trail="hb" * RUNAWAY_LIMIT, executed=1 + 2 * RUNAWAY_LIMIT)
    if name == "create ticket":
        if "title" in params:
            return Expected(executed=1)
        return Expected(statuses=("pending",), executed=1)
    raise KeyError(f"no model for fixture {name!r}")


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


@dataclass
class Outcome:
    case: Case
    state_id: str = ""
    statuses: list[str] = field(default_factory=list)
    final: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    http_error: str = ""
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "case": self.case.describe(),
            "state_id": self.state_id,
            "statuses": self.statuses,
            "problems": self.problems,
            "http_error": self.http_error,
            "duration_ms": self.duration_ms,
            "resolved": self.final.get("resolved"),
            "error": self.final.get("error") or self.final.get("message"),
        }


def drive(client: PonaClient, space_id: str, sequence_id: str, case: Case, timeout: float = 45.0) -> Outcome:
    """Run one case to a terminal status: answer the pause, poll a parked wait."""
    outcome = Outcome(case=case)
    started = time.monotonic()
    try:
        response = client.run_sequence(space_id, sequence_id, case.params)
        outcome.state_id = str(response.get("state_id") or "")
        outcome.statuses.append(str(response.get("status")))
        deadline = started + timeout
        while response.get("status") not in TERMINAL_STATUSES and time.monotonic() < deadline:
            status = response.get("status")
            if status == "pending":
                if not case.resume:
                    break
                response = client.run_sequence(space_id, sequence_id, case.resume, state_id=outcome.state_id)
            else:
                time.sleep(0.4)
                polled = client.sequence_status(outcome.state_id)
                if polled.status_code >= 400:
                    outcome.http_error = f"GET /api/sequence/status -> {polled.status_code}: {polled.text[:300]}"
                    break
                response = polled.json()
            if str(response.get("status")) != outcome.statuses[-1]:
                outcome.statuses.append(str(response.get("status")))
            if response.get("state_id") and str(response["state_id"]) != outcome.state_id:
                outcome.problems.append(
                    f"state_id changed mid-run: {outcome.state_id} -> {response['state_id']}"
                )
        outcome.final = response
    except ApiError as err:
        outcome.http_error = f"{err.method} {err.path} -> HTTP {err.status}: {err.body[:300]}"
    except Exception as err:  # transport failure under load is a finding too
        outcome.http_error = f"{type(err).__name__}: {err}"
    outcome.duration_ms = int((time.monotonic() - started) * 1000)
    return outcome


def verify(outcome: Outcome, fixtures: Fixtures) -> None:
    """Compare an outcome with the model; append every disagreement to ``outcome.problems``."""
    case = outcome.case
    if outcome.http_error:
        outcome.problems.append(outcome.http_error)
        return
    want = expect(case, fixtures)
    if case.fixture == "create ticket" and "title" not in case.params and not case.resume:
        want.final_status = "pending"
    final = outcome.final
    resolved = final.get("resolved") or {}
    status = str(final.get("status"))
    if status != want.final_status:
        outcome.problems.append(
            f"final status {status!r}, expected {want.final_status!r} "
            f"(error: {final.get('error') or final.get('message')})"
        )
    seen = outcome.statuses[:-1] if len(outcome.statuses) > 1 else []
    for needed in want.statuses:
        if want.final_status == needed:
            continue
        if needed not in seen:
            outcome.problems.append(f"never reported status {needed!r}; saw {outcome.statuses}")
    trail = str(resolved.get("trail") or "")
    if want.trail is not None and trail != want.trail:
        outcome.problems.append(f"trail {trail!r}, expected {want.trail!r}")
    if want.trail_check is not None:
        complaint = want.trail_check(trail)
        if complaint:
            outcome.problems.append(complaint)
    for name, value in want.flags.items():
        if resolved.get(name) != value:
            outcome.problems.append(f"resolved[{name!r}] = {resolved.get(name)!r}, expected {value!r}")
    executed = final.get("executed")
    if want.executed is not None and status in TERMINAL_STATUSES and isinstance(executed, list):
        if len(executed) != want.executed:
            outcome.problems.append(f"{len(executed)} steps executed, expected {want.executed}")
    # A run must only ever see its own inputs.
    if case.token and status in TERMINAL_STATUSES and resolved.get("qa_token") != case.token:
        outcome.problems.append(
            f"run state leak: resolved.qa_token = {resolved.get('qa_token')!r}, this run sent {case.token!r}"
        )


AMOUNTS = (-5, 0, 1, 99, 100, 100.5, 101, 250, 10**9)


def make_cases(
    runs: int,
    rng: random.Random,
    fixtures: Fixtures,
    tag: str,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
) -> list[Case]:
    """A shuffled mix of the fixtures. Each case carries a token only that run should see.

    ``only`` / ``exclude`` narrow the mix by fixture name (``{"wait"}``, ``{"branch", "for"}``).
    """
    makers: list[Callable[[int], Case]] = [
        lambda i: Case("linear"),
        lambda i: Case("branch", {"amount": rng.choice(AMOUNTS)}),
        lambda i: Case("branch", {"amount": rng.randint(-1000, 1000)}),
        lambda i: Case("join"),
        lambda i: Case("for"),
        lambda i: Case("while", {"keep_going": "yes"}),
        lambda i: Case("while", {"keep_going": "no"}),
        lambda i: Case("runaway", {"keep_going": "yes"}),
        lambda i: Case("create ticket", {"title": f"{tag} ticket {i}"}),
        lambda i: Case("create ticket", {}, resume={"title": f"{tag} resumed {i}"}),
        lambda i: Case("wait"),
    ]
    def wanted(case: Case) -> bool:
        if case.fixture not in fixtures.sequences:
            return False
        if only is not None and case.fixture not in only:
            return False
        return not (exclude and case.fixture in exclude)

    makers = [maker for maker in makers if wanted(maker(0))]
    if not makers:
        raise ValueError("no fixture left to run after only/exclude")
    cases: list[Case] = []
    for index in range(runs):
        maker = makers[index % len(makers)] if index < len(makers) else rng.choice(makers)
        case = maker(index)
        case.token = f"{tag}-{index}"
        case.params["qa_token"] = case.token
        cases.append(case)
    rng.shuffle(cases)
    return cases


@dataclass
class FuzzReport:
    seed: int
    concurrency: int
    outcomes: list[Outcome]
    wall_ms: int
    created_titles: list[str]

    @property
    def mismatches(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.problems]

    @property
    def server_errors(self) -> list[Outcome]:
        return [o for o in self.outcomes if " HTTP 5" in o.http_error]

    def by_fixture(self) -> dict[str, dict[str, int]]:
        table: dict[str, dict[str, int]] = {}
        for outcome in self.outcomes:
            row = table.setdefault(outcome.case.fixture, {"runs": 0, "mismatches": 0})
            row["runs"] += 1
            row["mismatches"] += 1 if outcome.problems else 0
        return table

    def summary(self) -> str:
        durations = sorted(o.duration_ms for o in self.outcomes) or [0]
        p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))]
        text = (
            f"{len(self.outcomes)} runs at concurrency {self.concurrency} (seed {self.seed}) in "
            f"{self.wall_ms} ms: {len(self.mismatches)} mismatched the model, "
            f"{len(self.server_errors)} HTTP 5xx; median {int(statistics.median(durations))} ms, p95 {p95} ms"
        )
        for outcome in self.mismatches[:5]:
            text += f"\n  - {outcome.case.describe()} [{outcome.state_id}]: {'; '.join(outcome.problems)[:400]}"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "concurrency": self.concurrency,
            "runs": len(self.outcomes),
            "wall_ms": self.wall_ms,
            "by_fixture": self.by_fixture(),
            "mismatches": [o.to_dict() for o in self.mismatches],
        }


def fuzz(
    client: PonaClient,
    space_id: str,
    fixtures: Fixtures,
    runs: int = 40,
    concurrency: int = 8,
    seed: int | None = None,
    cases: list[Case] | None = None,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
) -> FuzzReport:
    """Fire ``runs`` mixed sequence runs, ``concurrency`` at a time, and check each against the model.

    Also checks that no two runs were given the same ``state_id``.
    """
    seed = seed if seed is not None else random.randrange(1, 10**6)
    rng = random.Random(seed)
    tag = f"fz{seed}"
    cases = cases if cases is not None else make_cases(runs, rng, fixtures, tag, only=only, exclude=exclude)
    local = threading.local()
    clients: list[PonaClient] = []
    lock = threading.Lock()

    def worker(case: Case) -> Outcome:
        if not hasattr(local, "client"):
            local.client = client.clone()
            local.client.trace = []  # per-run request lines would drown the scenario's steps
            with lock:
                clients.append(local.client)
        outcome = drive(local.client, space_id, fixtures.sequences[case.fixture], case)
        verify(outcome, fixtures)
        return outcome

    started = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            outcomes = list(pool.map(worker, cases))
    finally:
        for extra in clients:
            extra.close()
    wall_ms = int((time.monotonic() - started) * 1000)

    seen: dict[str, Outcome] = {}
    for outcome in outcomes:
        if not outcome.state_id:
            continue
        if outcome.state_id in seen:
            outcome.problems.append(f"state_id {outcome.state_id} was also given to: {seen[outcome.state_id].case.describe()}")
        seen[outcome.state_id] = outcome

    created = []
    for outcome in outcomes:
        if outcome.case.fixture != "create ticket" or outcome.final.get("status") != "inactive":
            continue
        created.append(str(outcome.case.params.get("title") or (outcome.case.resume or {}).get("title")))
    client.trace.append(
        f"[fuzzer] start {len(outcomes)} runs, {concurrency} at a time (seed {seed}), each with "
        f"POST /api/spaces/{space_id}/sequences/<fixture id>/run and a private qa_token; answer 'pending' "
        "with the same URL plus state_id; poll 'waiting' with GET /api/sequence/status?state_id=<id> every 0.4 s"
    )
    for outcome in [o for o in outcomes if o.problems][:6]:
        params = {k: v for k, v in outcome.case.params.items() if k != "qa_token"}
        client.trace.append(
            f"[fuzzer] {outcome.case.fixture}: POST /api/spaces/{space_id}/sequences/"
            f"{fixtures.sequences[outcome.case.fixture]}/run body={json.dumps({'params': params})[:200]} "
            f"-> state_id {outcome.state_id or '-'}, statuses {outcome.statuses} -> {'; '.join(outcome.problems)[:300]}"
        )
    return FuzzReport(seed=seed, concurrency=concurrency, outcomes=outcomes, wall_ms=wall_ms, created_titles=created)


# ---------------------------------------------------------------------------
# Focused probes
# ---------------------------------------------------------------------------


def ticket_titles(client: PonaClient, space_id: str, fixtures: Fixtures) -> list[str]:
    """Every ticket title in the graph, read back through the for_each fixture."""
    result = client.run_sequence(space_id, fixtures.sequences["for_each"], {})
    titles = (result.get("resolved") or {}).get("titles") or []
    return [str(title) for title in titles] if isinstance(titles, list) else [str(titles)]


def replay_finished_run(client: PonaClient, space_id: str, fixtures: Fixtures, title: str) -> dict[str, Any]:
    """Deliver the same resume request twice (what a client does when a response is lost).

    The run pauses for ``title``, is resumed with it and finishes, creating one ticket.
    The identical resume request (same ``state_id``, same parameters) is then sent again.
    A finished run should stay finished, so exactly one ticket named ``title`` must exist.
    """
    sequence_id = fixtures.sequences["create ticket"]
    path = f"/api/spaces/{space_id}/sequences/{sequence_id}/run"
    paused = client.run_sequence(space_id, sequence_id, {})
    state_id = str(paused.get("state_id"))
    body = {"params": {"title": title}, "state_id": state_id}
    first = client.post(path, body)
    second = client.post(path, body)

    def decoded(response: Any) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    count = ticket_titles(client, space_id, fixtures).count(title)
    return {
        "state_id": state_id,
        "paused_status": paused.get("status"),
        "first_http": first.status_code,
        "first_status": decoded(first).get("status"),
        "replay_http": second.status_code,
        "replay_status": decoded(second).get("status"),
        "replay_executed_steps": len(decoded(second).get("executed") or []),
        "tickets_named_title": count,
        "re_executed": count > 1,
    }


def probe_bad_inputs(client: PonaClient, space_id: str, fixtures: Fixtures) -> list[dict[str, Any]]:
    """Malformed and hostile run requests. None may produce an HTTP 5xx.

    Each entry: ``{"name", "status", "ok", "accepted", "body"}`` where ``ok`` means the
    status was in the accepted set for that probe (a 200 whose body says
    ``"status": "error"`` also counts as a refusal).
    """
    linear = fixtures.sequences["linear"]
    branch = fixtures.sequences["branch"]
    run = f"/api/spaces/{space_id}/sequences/{linear}/run"
    branch_run = f"/api/spaces/{space_id}/sequences/{branch}/run"
    probes: list[tuple[str, Callable[[], Any], tuple[int, ...]]] = [
        ("unknown sequence id", lambda: client.post(f"/api/spaces/{space_id}/sequences/ID_doesnotexist/run", {"params": {}}), (404,)),
        ("unknown space", lambda: client.post(f"/api/spaces/NO_SUCH_SPACE/sequences/{linear}/run", {"params": {}}), (403, 404)),
        ("params is a list", lambda: client.post(run, {"params": [1, 2, 3]}), (400, 422)),
        ("params is a string", lambda: client.post(run, {"params": "amount=5"}), (400, 422)),
        ("body is not JSON", lambda: client.request("POST", run, content="{not json", headers={"Content-Type": "application/json"}), (400, 422)),
        ("body is a JSON array", lambda: client.post(run, [1, 2]), (400, 422)),
        ("unknown state_id", lambda: client.post(run, {"params": {}, "state_id": "ID_00000000000000000000000000000000"}), (400, 404, 409)),
        ("state_id is an object", lambda: client.post(run, {"params": {}, "state_id": {"a": 1}}), (400, 422)),
        ("status of unknown state", lambda: client.get("/api/sequence/status", params={"state_id": "ID_nope"}), (400, 404)),
        ("status without state_id", lambda: client.get("/api/sequence/status"), (400, 404, 422)),
        ("200 kB parameter value", lambda: client.post(branch_run, {"params": {"amount": "9" * 200_000}}), (200, 400, 413, 422)),
        ("nested object as a number", lambda: client.post(branch_run, {"params": {"amount": {"$gt": 1}}}), (200, 400, 422)),
        ("null parameter value", lambda: client.post(branch_run, {"params": {"amount": None}}), (200, 400, 422)),
        ("control characters in a value", lambda: client.post(branch_run, {"params": {"amount": "1\u0000\u001f\U0001F600"}}), (200, 400, 422)),
    ]
    results = []
    for name, call, accepted in probes:
        try:
            response = call()
            refused_in_body = False
            if response.status_code == 200 and 200 not in accepted:
                try:
                    refused_in_body = response.json().get("status") == "error"
                except ValueError:
                    pass
            results.append(
                {
                    "name": name,
                    "status": response.status_code,
                    "ok": response.status_code in accepted or refused_in_body,
                    "accepted": list(accepted),
                    "body": response.text[:300],
                }
            )
        except Exception as err:
            results.append({"name": name, "status": 0, "ok": False, "accepted": list(accepted), "body": repr(err)})
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pona Flow runtime fuzzer")
    parser.add_argument("--space", default="QA Fuzz", help="space name (created when missing)")
    parser.add_argument("--runs", type=int, default=40)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    args = parser.parse_args(argv)
    mask_output()

    client = PonaClient()
    client.ensure_admin()
    space_id = str(client.ensure_space(args.space)["id"])
    with AuthoringMCP(session_token=client.session_token, space_id=space_id) as authoring:
        fixtures = build_fixtures(FlowBuilder(authoring, client, space_id))
    report = fuzz(client, space_id, fixtures, runs=args.runs, concurrency=args.concurrency, seed=args.seed)
    replay = replay_finished_run(client, space_id, fixtures, f"fz{report.seed} replay probe")
    bad = probe_bad_inputs(client, space_id, fixtures)
    if args.json:
        print(json.dumps({"fuzz": report.to_dict(), "replay": replay, "bad_inputs": bad}, indent=2))
    else:
        print(report.summary())
        for name, row in sorted(report.by_fixture().items()):
            print(f"  {name:<14} {row['runs']:>4} runs  {row['mismatches']:>3} mismatched")
        print(f"replay of a finished run re-executed its steps: {replay['re_executed']}")
        for entry in bad:
            if not entry["ok"]:
                print(f"bad input {entry['name']!r}: HTTP {entry['status']} (accepted {entry['accepted']}) {entry['body'][:160]}")
    client.close()
    return 1 if report.mismatches or any(e["status"] >= 500 for e in bad) else 0


if __name__ == "__main__":
    sys.exit(main())
