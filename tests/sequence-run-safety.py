"""Regression tests for DEF-game-designer-013 sequence execution safety.

No remote services are used: the catalog is a temporary SQLite database and step
execution is stubbed. Run from the repository root:

    python tests/sequence-run-safety.py
"""

from __future__ import annotations

import asyncio
import inspect
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import (  # noqa: E402
    catalog,
    config,
    execution,
    execution_loop,
    execution_run,
    execution_workers,
)
from Engine.server import mcp_gateway  # noqa: E402
from Engine.server.routes import consoles as console_routes  # noqa: E402
from Engine.server.routes import execution as execution_routes  # noqa: E402
from Engine.server.routes import simulation as simulation_routes  # noqa: E402
from Engine.server.routes import webhooks as webhook_routes  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def step(step_id: str, targets: list[str] | None = None) -> dict:
    return {
        "id": step_id,
        "query_id": f"Q_{step_id}",
        "endpoint": "",
        "parameters": [],
        "next": [{"id": target, "condition_parameter": ""} for target in targets or []],
    }


def loop_package(*, count: int, maximum: int) -> dict:
    return {
        "steps": [step("A", ["B"]), step("B", ["B", "C"]), step("C")],
        "response_parameters": [],
        "sequence_query_id": "SEQ_SAFETY",
        "space_id": "SP_TEST",
        "loop": {
            "type": "for",
            "count": count,
            "max_iterations": maximum,
            "back_edge": {"from": "B", "to": "B"},
            "body": ["B"],
        },
    }


def start(package: dict) -> tuple[str, dict, threading.Thread]:
    state_id = catalog.insert_state_package(package, status="inactive", run_start_date=None)
    result: dict = {}

    def target() -> None:
        result.update(execution.run_execution("SP_TEST", state_id, trigger="webhook"))

    thread = threading.Thread(target=target)
    thread.start()
    return state_id, result, thread


tmpdir = tempfile.mkdtemp(prefix="pona-flow-run-safety-")
original_path = config.catalog_sqlite_path
original_execute = execution_run._execute_step
original_timeout = config.sequence_run_timeout_seconds
original_trace_limit = config.sequence_executed_trace_limit
config.catalog_sqlite_path = lambda: Path(tmpdir) / "data.db"  # type: ignore[assignment]

step_calls: list[str] = []
step_delay = 0.0


def fake_execute(_space_id: str, row: dict, _resolved: dict) -> dict:
    step_calls.append(str(row.get("id") or ""))
    if step_delay:
        time.sleep(step_delay)
    return {}


execution_run._execute_step = fake_execute  # type: ignore[assignment]

try:
    # Both public run endpoints must explicitly leave the asyncio event loop.
    check(
        "manual run endpoint offloads blocking execution",
        "await execution_workers.run" in inspect.getsource(execution_routes.sequence_run)
        and "await asyncio.to_thread" in inspect.getsource(execution_routes.sequence_stop),
    )
    check(
        "webhook run endpoint offloads blocking execution",
        "await execution_workers.run"
        in inspect.getsource(webhook_routes.webhook_run_sequence),
    )
    check(
        "console and MCP run paths offload blocking execution",
        "await execution_workers.run"
        in inspect.getsource(console_routes.run_console_sequence)
        and "await execution_workers.run" in inspect.getsource(mcp_gateway._build_server),
    )
    check(
        "authenticated and public simulation tics use sequence workers",
        "await execution_workers.run"
        in inspect.getsource(simulation_routes.advance_session)
        and "await execution_workers.run"
        in inspect.getsource(simulation_routes.public_advance_session),
    )

    # A configured value cannot disable the safety ceiling.
    os.environ["PONA_FLOW_SEQUENCE_RUN_TIMEOUT_SECONDS"] = "999999"
    check("run timeout has a hard ceiling", config.sequence_run_timeout_seconds() == 300)
    os.environ.pop("PONA_FLOW_SEQUENCE_RUN_TIMEOUT_SECONDS", None)
    os.environ["PONA_FLOW_SEQUENCE_WORKERS"] = "999999"
    check("sequence worker pool has a hard ceiling", config.sequence_worker_count() == 32)
    os.environ.pop("PONA_FLOW_SEQUENCE_WORKERS", None)
    check(
        "authoring refuses a loop maximum above the hard cap",
        "cannot exceed"
        in str(
            execution_loop.iteration_limit_problem(
                {"type": "for", "count": 1, "max_iterations": 100_000_000}
            )
        ),
    )
    check(
        "authoring refuses a fixed count above its configured maximum",
        "2000 iterations"
        in str(
            execution_loop.iteration_limit_problem(
                {"type": "for", "count": 2000, "max_iterations": 1000}
            )
        ),
    )

    # Legacy packages are defended at execution time too, before their first step.
    step_calls.clear()
    legacy_id = catalog.insert_state_package(
        loop_package(count=1, maximum=100_000_000),
        status="inactive",
        run_start_date=None,
    )
    legacy = execution.run_execution("SP_TEST", legacy_id, trigger="webhook")
    check(
        "legacy over-cap package is refused before execution",
        legacy.get("reason") == "loop_iteration_limit" and step_calls == [],
    )

    # Active run is visible and Stop is cooperative. A completed step is kept;
    # no later step starts after cancellation (stop-at-boundary, not rollback).
    step_calls.clear()
    step_delay = 0.04
    sid, cancelled, worker = start(loop_package(count=500, maximum=500))
    deadline = time.monotonic() + 2
    in_flight = []
    while time.monotonic() < deadline:
        in_flight = catalog.list_in_flight_states("SP_TEST")
        if any(row.get("state_id") == sid for row in in_flight):
            break
        time.sleep(0.005)
    check("run is registered in-flight before its first step finishes", bool(in_flight))
    stop_started = time.monotonic()
    stop = catalog.request_state_cancel(sid)
    stop_latency = time.monotonic() - stop_started
    count_at_stop = len(step_calls)
    worker.join(2)
    check(
        "active stop responds immediately with its boundary contract",
        stop.get("status") == "cancelled"
        and stop.get("cancellation_semantics") == "stop_at_step_boundary"
        and stop_latency < 0.25,
    )
    check(
        "worker observes stop at a step boundary",
        not worker.is_alive()
        and cancelled.get("status") == "cancelled"
        and cancelled.get("cancellation_semantics") == "stop_at_step_boundary",
    )
    check(
        "cancellation keeps committed work but starts no later pass",
        len(step_calls) == count_at_stop,
    )

    # A second caller cannot run the same state concurrently.
    step_calls.clear()
    sid, first, worker = start(loop_package(count=50, maximum=50))
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if (catalog.fetch_state_package(sid) or {}).get("status") == "active":
            break
        time.sleep(0.005)
    second = execution.run_execution("SP_TEST", sid, trigger="webhook")
    check(
        "one state can be claimed by only one worker",
        second.get("status") == "active"
        and "already" in str(second.get("message") or "").lower(),
    )
    catalog.request_state_cancel(sid)
    worker.join(2)
    check("the claimed worker still stops cleanly", first.get("status") == "cancelled")

    # Stop wins atomically over a worker trying to park or finish.
    race_id = catalog.insert_state_package(
        loop_package(count=1, maximum=1), status="inactive", run_start_date=None
    )
    snapshot = {"queue": ["A"], "resolved": {}, "visited": []}
    claimed = catalog.claim_state_active(
        race_id,
        "inactive",
        None,
        None,
        snapshot,
        run_start_date="2026-01-01T00:00:00Z",
    )
    catalog.request_state_cancel(race_id)
    parked = catalog.transition_active_state(race_id, "waiting", snapshot)
    completed = catalog.finish_state_result(
        race_id, {"status": "inactive", "state_id": race_id}
    )
    race_row = catalog.fetch_state_package(race_id) or {}
    check(
        "Stop cannot be overwritten by a parking or completion race",
        claimed
        and not parked
        and completed.get("status") == "cancelled"
        and race_row.get("status") == "cancelled",
    )

    # A caller holding a stale waiting row cannot claim it after another worker has
    # claimed and parked it again (status-only compare-and-swap would admit both).
    aba_id = catalog.insert_state_package(
        loop_package(count=1, maximum=1), status="inactive", run_start_date=None
    )
    first_wait = {"queue": ["A"], "resolved": {}, "visited": [], "_claim_token": "one"}
    catalog.update_state_progress(aba_id, first_wait)
    catalog.update_state_status(
        aba_id, "waiting", run_start_date="2026-01-01T00:00:00Z", set_run_start=True
    )
    stale = catalog.fetch_state_package(aba_id) or {}
    worker_progress = {**first_wait, "_claim_token": "active"}
    first_claim = catalog.claim_state_active(
        aba_id,
        "waiting",
        first_wait,
        "2026-01-01T00:00:00Z",
        worker_progress,
    )
    second_wait = {**first_wait, "_claim_token": "two"}
    catalog.transition_active_state(aba_id, "waiting", second_wait)
    stale_claim = catalog.claim_state_active(
        aba_id,
        str(stale.get("status") or ""),
        stale.get("progress"),
        str(stale.get("run_start_date") or "") or None,
        {"queue": ["A"], "_claim_token": "stale-worker"},
    )
    check("stale ABA claimant is rejected", first_claim and not stale_claim)

    async def saturated_pool_probe() -> bool:
        gate = threading.Event()
        tasks = [
            asyncio.create_task(execution_workers.run(gate.wait))
            for _ in range(config.sequence_worker_count())
        ]
        await asyncio.sleep(0.03)
        try:
            # Stop uses the default executor, not the saturated sequence pool.
            return bool(
                await asyncio.wait_for(asyncio.to_thread(lambda: True), timeout=0.25)
            )
        finally:
            gate.set()
            await asyncio.gather(*tasks)

    check(
        "a saturated sequence pool cannot starve Stop workers",
        asyncio.run(saturated_pool_probe()),
    )

    # The event loop remains schedulable while execution occupies a worker.
    async def offload_probe() -> tuple[dict, float]:
        fresh = catalog.insert_state_package(
            loop_package(count=4, maximum=4), status="inactive", run_start_date=None
        )
        task = asyncio.create_task(
            execution_workers.run(
                execution.run_execution, "SP_TEST", fresh, None, "webhook"
            )
        )
        before = time.monotonic()
        await asyncio.sleep(0.01)
        heartbeat = time.monotonic() - before
        return await task, heartbeat

    recovered, heartbeat = asyncio.run(offload_probe())
    check("event loop heartbeat stays responsive during a run", heartbeat < 0.1)
    check("the next run completes after cancellation", recovered.get("status") == "inactive")

    # Active budget stops a runaway loop and the evidence remains bounded.
    step_calls.clear()
    step_delay = 0.015
    config.sequence_run_timeout_seconds = lambda: 1  # type: ignore[assignment]
    config.sequence_executed_trace_limit = lambda: 3  # type: ignore[assignment]
    timed_id = catalog.insert_state_package(
        loop_package(count=500, maximum=500), status="inactive", run_start_date=None
    )
    before = time.monotonic()
    timed = execution.run_execution("SP_TEST", timed_id, trigger="webhook")
    elapsed = time.monotonic() - before
    check(
        "wall-clock budget stops a runaway run understandably",
        timed.get("status") == "error"
        and timed.get("reason") == "execution_time_limit"
        and "1-second" in str(timed.get("message"))
        and elapsed < 1.5,
    )
    check(
        "step evidence is bounded while exact total is retained",
        len(timed.get("executed") or []) == 3
        and timed.get("executed_truncated") is True
        and int(timed.get("executed_count") or 0) > 3
        and timed.get("executed_omitted")
        == timed.get("executed_count") - len(timed.get("executed") or []),
    )
finally:
    execution_run._execute_step = original_execute  # type: ignore[assignment]
    config.catalog_sqlite_path = original_path  # type: ignore[assignment]
    config.sequence_run_timeout_seconds = original_timeout  # type: ignore[assignment]
    config.sequence_executed_trace_limit = original_trace_limit  # type: ignore[assignment]
    os.environ.pop("PONA_FLOW_SEQUENCE_RUN_TIMEOUT_SECONDS", None)

if failures:
    print(f"\n{len(failures)} failure(s): {', '.join(failures)}")
    raise SystemExit(1)
print("\nAll sequence run safety checks passed.")
