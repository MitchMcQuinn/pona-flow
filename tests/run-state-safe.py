"""Regression tests for run state that is safe to retry and to share.

Covers the launch-report contract:

  - a finished state_id returns its stored result and does not run again;
  - one pending run is claimed once, so two resumes and a late third call
    write once;
  - finished results stay until they are read, not one slot per sequence;
  - an event resumes only the run it is for, and only when it carries the
    fields the gate reads;
  - an agent key can read a run's status, and a key for another space cannot.

No remote services. The catalog is a throwaway SQLite file. Run from the repo
root: ``python tests/run-state-safe.py``.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["PONA_FLOW_AUTH_MODE"] = "local"
os.environ["PONA_FLOW_DISABLE_AUTH"] = ""
os.environ.pop("SUPERADMIN_EMAIL", None)
os.environ.pop("SUPERADMIN_CLERK_ID", None)

from Engine.server import (  # noqa: E402
    agent_keys,
    catalog,
    config,
    execution,
    execution_run,
    execution_wait,
    external_triggers,
    migrations,
    sequence_service,
)

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def package(steps: list[dict], sequence_id: str, space_id: str = "SP_TEST") -> dict:
    return {
        "steps": steps,
        "response_parameters": [],
        "sequence_query_id": sequence_id,
        "space_id": space_id,
        "owner_id": "userA",
    }


def plain_step(step_id: str) -> dict:
    return {
        "id": step_id,
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
    }


def wait_step(step_id: str, event_id: str, target: str) -> dict:
    return {
        "id": step_id,
        "kind": "wait",
        "query_id": "",
        "endpoint": "",
        "parameters": [
            {"name": "post", "is_required": False, "value_type": "string"},
        ],
        "wait_mode": "event",
        "event_id": event_id,
        "next": [{"id": target, "condition_parameter": ""}],
    }


def decide_step(step_id: str, param: str) -> dict:
    return {
        "id": step_id,
        "kind": "operation",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
        "evaluation": {
            "name": "approved",
            "collision": "overwrite",
            "group_junction": "AND",
            "groups": [
                {
                    "statement_junction": "AND",
                    "statements": [{"x": f"${param}", "operator": "=", "y": "approved"}],
                }
            ],
        },
        "assignments": [],
    }


tmpdir = tempfile.mkdtemp(prefix="pona-flow-run-state-")
tmp_db = Path(tmpdir) / "data.db"
_original_path = config.catalog_sqlite_path
config.catalog_sqlite_path = lambda: tmp_db  # type: ignore[assignment]

calls: list[str] = []
_original_execute = execution_run._execute_step


def counting_execute(space_id: str, step: dict, resolved: dict) -> dict:
    calls.append(str(step.get("id") or ""))
    return _original_execute(space_id, step, resolved)


execution_run._execute_step = counting_execute  # type: ignore[assignment]


def ids() -> set[str]:
    conn = catalog.catalog_conn()
    try:
        return {row[0] for row in conn.execute("SELECT id FROM state").fetchall()}
    finally:
        conn.close()


def read_flag(state_id: str) -> int:
    conn = catalog.catalog_conn()
    try:
        row = conn.execute(
            "SELECT COALESCE(result_read, 0) FROM state WHERE id = ?", (state_id,)
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else -1


try:
    # --- a finished state_id does not run again --------------------------------
    calls.clear()
    first = execution.run_execution(
        "SP_TEST",
        catalog.insert_state_package(package([plain_step("A")], "SEQ_ONCE")),
        params=None,
    )
    state_id = str(first.get("state_id") or "")
    check("first run finishes", first.get("status") == "inactive" and bool(state_id))
    check("first run executed its step", calls == ["A"])
    again = execution.run_execution("SP_TEST", state_id, params={"title": "twice"})
    check(
        "re-sending the finished state_id returns the stored result",
        again.get("status") == "inactive" and again.get("state_id") == state_id,
    )
    check("re-sending the finished state_id does not execute again", calls == ["A"])
    check("reading the finished result marks it read", read_flag(state_id) == 1)

    # An error that kept its queue is not finished: the same state_id retries.
    calls.clear()
    crashed_id = catalog.insert_state_package(package([plain_step("R")], "SEQ_RETRY"))
    exploded = {"n": 0}

    def explode_once(space_id: str, step: dict, resolved: dict) -> dict:
        exploded["n"] += 1
        if exploded["n"] == 1:
            raise RuntimeError("simulated crash")
        return counting_execute(space_id, step, resolved)

    execution_run._execute_step = explode_once  # type: ignore[assignment]
    try:
        crashed = execution.run_execution("SP_TEST", crashed_id, params=None)
        retried = execution.run_execution("SP_TEST", crashed_id, params=None)
    finally:
        execution_run._execute_step = counting_execute  # type: ignore[assignment]
    check(
        "a crashed step reports the error",
        crashed.get("status") == "error" and "simulated crash" in str(crashed.get("message") or ""),
    )
    check("retrying a crashed state_id finishes the run", retried.get("status") == "inactive")
    check("the retry executed the step", calls == ["R"])
    check("the retry did not return the stored error", read_flag(crashed_id) == 0)

    # --- one pending run is claimed once ---------------------------------------
    calls.clear()
    pending_step = plain_step("P")
    pending_step["parameters"] = [
        {"name": "sku", "is_required": False, "value_type": "string"},
    ]
    pending_pkg = package([pending_step], "SEQ_PENDING")
    pending_id = catalog.insert_state_package(
        pending_pkg, status="pending", run_start_date="2026-01-01T00:00:00"
    )
    catalog.update_state_progress(
        pending_id, {"queue": ["P"], "resolved": {}, "visited": []}
    )
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def resume(sku: str) -> None:
        barrier.wait()
        results.append(
            execution.run_execution("SP_TEST", pending_id, params={"sku": sku})
        )

    threads = [threading.Thread(target=resume, args=(sku,)) for sku in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    late = execution.run_execution("SP_TEST", pending_id, params={"sku": "three"})
    check("two racing resumes executed the step once", calls == ["P"])
    check(
        "the late third call did not execute",
        calls == ["P"] and late.get("status") == "inactive",
    )
    check(
        "a racing resume that loses the claim does not run the step",
        calls == ["P"] and any(row.get("status") == "inactive" for row in results),
    )

    # --- unread finished results are kept; read ones collapse ------------------
    kept = package([plain_step("K")], "SEQ_KEEP")
    older_id = catalog.insert_state_package(
        kept, status="inactive", run_start_date="2026-02-01T00:00:00"
    )
    newer_id = catalog.insert_state_package(
        kept, status="inactive", run_start_date="2026-02-02T00:00:00"
    )
    check("purge keeps both unread finished runs", catalog.purge_finished_state_packages() == 0 or older_id in ids())
    check("older unread run is still stored", older_id in ids() and newer_id in ids())
    catalog.mark_state_result_read(older_id)
    catalog.purge_finished_state_packages()
    check("a read older run is dropped", older_id not in ids())
    check("the latest finished run is kept", newer_id in ids())

    # --- two starts of one sequence cannot delete each other's row ------------
    calls.clear()
    original_compose = execution.compose_and_store

    def racing_compose(space_id, sequence_query_id, owner_id=None):
        catalog.delete_unrun_state_packages(
            sequence_query_id, owner_id=owner_id, space_id=space_id
        )
        pkg = package([plain_step("C")], sequence_query_id, space_id)
        if owner_id:
            pkg["owner_id"] = owner_id
        created = catalog.insert_state_package(pkg, status="inactive", run_start_date=None)
        # The gap a second compose used to delete this row in, before claim.
        time.sleep(0.15)
        return {"state_id": created, "package": pkg}

    execution.compose_and_store = racing_compose  # type: ignore[assignment]
    start_gate = threading.Barrier(2)
    raced: list[dict] = []

    def start_one() -> None:
        start_gate.wait()
        raced.append(
            sequence_service.run_sequence_once(
                "SP_TEST", "SEQ_CONCURRENT", {}, owner_id="userA"
            )
        )

    try:
        pair = [threading.Thread(target=start_one, daemon=True) for _ in range(2)]
        for thread in pair:
            thread.start()
        for thread in pair:
            thread.join(timeout=5)
    finally:
        execution.compose_and_store = original_compose
    raced_ids = [str(row.get("state_id") or "") for row in raced]
    check(
        "two concurrent starts both returned",
        len(pair) == 2 and all(not thread.is_alive() for thread in pair),
    )
    check(
        "two concurrent starts both finished",
        len(raced) == 2 and all(row.get("status") == "inactive" for row in raced),
    )
    check(
        "two concurrent starts kept both state ids",
        len(set(raced_ids)) == 2 and set(raced_ids) <= ids(),
    )
    check("two concurrent starts each executed", calls.count("C") == 2)

    # --- an event resumes only the run it is for ------------------------------
    def park(event_id: str, post: str) -> str:
        result = execution.run_execution(
            "SP_TEST",
            catalog.insert_state_package(
                package(
                    [wait_step("W", event_id, "D"), decide_step("D", "decision")],
                    f"SEQ_{event_id}",
                )
            ),
            params={"post": post},
        )
        check(
            f"{event_id} {post} parks on the event",
            result.get("status") == "waiting" and result.get("event_id") == event_id,
        )
        return str(result.get("state_id") or "")

    def fire(event_id: str, body: dict) -> None:
        external_triggers.dispatch_external_event(
            {
                "id": event_id,
                "space_id": "SP_TEST",
                "sequences": [],
                "external_package": {
                    "param_mappings": [
                        {"source_path": "decision", "parameter": "decision"}
                    ]
                },
            },
            body,
        )

    def status_of(state_id: str) -> str:
        row = catalog.fetch_state_package(state_id) or {}
        return str(row.get("status") or "")

    missing = park("EVT_MISSING", "only")
    fire("EVT_MISSING", {})
    fire("EVT_MISSING", {"raw": "ping"})
    fire("EVT_MISSING", {"state_id": missing, "post": "only"})
    check(
        "a delivery without the gate field leaves the run parked",
        status_of(missing) == "waiting",
    )

    named_a = park("EVT_NAMED", "A")
    named_b = park("EVT_NAMED", "B")
    fire(
        "EVT_NAMED",
        {"post": "A", "decision": "approved", "state_id": named_a},
    )
    row_a = catalog.fetch_state_package(named_a) or {}
    check("the named run finished", status_of(named_a) == "inactive")
    check(
        "the named run took the approval",
        ((row_a.get("result") or {}).get("resolved") or {}).get("approved") is True,
    )
    check("the other run stayed parked", status_of(named_b) == "waiting")

    corr_a = park("EVT_CORR", "A")
    corr_b = park("EVT_CORR", "B")
    fire("EVT_CORR", {"post": "A", "decision": "approved"})
    check("a matching post id resumes that run", status_of(corr_a) == "inactive")
    check("a different post id stays parked", status_of(corr_b) == "waiting")

    fan_a = park("EVT_FAN", "A")
    fan_b = park("EVT_FAN", "B")
    fire("EVT_FAN", {"decision": "rejected"})
    check(
        "a decision with no run identity resumes every waiter",
        status_of(fan_a) == "inactive" and status_of(fan_b) == "inactive",
    )

    # --- an agent key can read the run's status --------------------------------
    migrations.run_startup_migrations()
    from fastapi.testclient import TestClient  # noqa: E402

    from Engine.server.app import app  # noqa: E402

    client = TestClient(app, base_url="http://127.0.0.1")
    setup = client.post(
        "/api/auth/setup",
        json={
            "email": "admin@example.com",
            "password": "a strong password",
            "display_name": "Admin",
        },
    )
    check("local admin can be created for the status test", setup.status_code == 200)

    visible = catalog.insert_state_package(
        package([plain_step("S")], "SEQ_STATUS", space_id="SP_AGENT"),
        status="inactive",
        run_start_date="2026-03-01T00:00:00",
    )
    catalog.update_state_result(
        visible,
        {"status": "inactive", "state_id": visible, "resolved": {"ok": True}, "executed": []},
    )
    own = agent_keys.mint_key("SP_AGENT", "reader")
    other = agent_keys.mint_key("SP_OTHER", "intruder")
    header = "X-Pona-Flow-Key"

    as_agent = client.get(
        "/api/sequence/status",
        params={"state_id": visible},
        headers={header: own["token"]},
    )
    check("an agent key reads its space's finished run", as_agent.status_code == 200)
    check(
        "the agent receives the stored result",
        as_agent.json().get("state_id") == visible and as_agent.json().get("resolved") == {"ok": True},
    )
    check("the status read marks the result read", read_flag(visible) == 1)

    as_other = client.get(
        "/api/sequence/status",
        params={"state_id": visible},
        headers={header: other["token"]},
    )
    check("an agent key for another space is refused", as_other.status_code == 403)

    anonymous = TestClient(app, base_url="http://127.0.0.1")
    as_anon = anonymous.get("/api/sequence/status", params={"state_id": visible})
    check("a caller with no session and no key is refused", as_anon.status_code == 401)

    as_admin = client.get("/api/sequence/status", params={"state_id": visible})
    check("a signed-in user can still read the run", as_admin.status_code == 200)
finally:
    execution_run._execute_step = _original_execute  # type: ignore[assignment]
    config.catalog_sqlite_path = _original_path  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("All checks passed.")
