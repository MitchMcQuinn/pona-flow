"""Regression tests for one bad event payload.

Covers DEF-agency-owner-015 and DEF-agency-owner-013:

  - NaN and Infinity on an event URL and on both run URLs are HTTP 400;
  - a body nested too deeply for the JSON decoder is HTTP 400 with a clear error;
  - a run's status and the space's audit log still answer HTTP 200 when a row
    that already contains NaN or Infinity is stored.

No Neo4j. Dispatch of a live hook is stubbed. The catalog is a throwaway
SQLite file. Run from the repo root:

    .venv/bin/python tests/event-payload-safety.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["PONA_FLOW_AUTH_MODE"] = "local"
os.environ["PONA_FLOW_DISABLE_AUTH"] = ""
os.environ.pop("SUPERADMIN_EMAIL", None)
os.environ.pop("SUPERADMIN_CLERK_ID", None)

from fastapi.testclient import TestClient  # noqa: E402

from Engine.server import catalog, config, external_triggers, migrations  # noqa: E402
from Engine.server.app import app  # noqa: E402
from Engine.server.routes import webhooks  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def error_of(response) -> str:
    try:
        body = response.json()
    except Exception:
        return response.text
    if isinstance(body, dict):
        return str(body.get("error") or "")
    return response.text


tmpdir = tempfile.mkdtemp(prefix="pona-flow-event-payload-")
tmp_db = Path(tmpdir) / "data.db"
config.catalog_sqlite_path = lambda: tmp_db  # type: ignore[assignment]

migrations.run_startup_migrations()

catalog.upsert_event(
    "EV_open",
    "SP_TEST",
    "Open hook",
    {},
    ["SEQ_OPEN"],
    [],
    type="external",
    enabled=1,
    external_package={"ingest_token": "evt_open", "filters": [], "parameters": {}},
)

calls: list[dict] = []


def _stub_dispatch(event, payload, trigger="external"):
    calls.append({"event_id": event.get("id"), "payload": payload, "trigger": trigger})
    return {"ran": [], "failed": []}


external_triggers.dispatch_external_event = _stub_dispatch  # type: ignore[assignment]

client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)

JSON = {"Content-Type": "application/json"}
NON_FINITE = "non-finite number"
TOO_DEEP = "nested too deeply"


def post_hook(body: bytes, path: str = "/api/hooks/evt_open"):
    return client.post(path, content=body, headers=JSON)


def refused_non_finite(response, label: str) -> None:
    check(f"{label} returns 400", response.status_code == 400)
    check(f"{label} names a non-finite number", NON_FINITE in error_of(response).lower())
    check(f"{label} is not a server error", response.status_code != 500)


# --- event URL: NaN and Infinity are refused --------------------------------
before = len(calls)
for label, body in (
    ("NaN", b'{"decision": NaN}'),
    ("Infinity", b'{"decision": Infinity}'),
    ("-Infinity", b'{"decision": -Infinity}'),
    ("1e999", b'{"decision": 1e999}'),
    ("nested NaN", b'{"decision": {"score": NaN}}'),
):
    refused_non_finite(post_hook(body), f"event URL {label}")
check("refused event payloads are not dispatched", len(calls) == before)

# A finite body still runs, including a moderately nested array.
calls.clear()
ok = post_hook(b'{"decision": "approved", "n": 1.5}')
check("finite event payload returns 200", ok.status_code == 200)
check("finite event payload is accepted", ok.json().get("status") == "accepted")
check("finite event payload is dispatched", len(calls) == 1 and calls[0]["payload"].get("n") == 1.5)

calls.clear()
moderate = ("[" * 20 + "1" + "]" * 20).encode()
nested_ok = post_hook(moderate)
check("moderately nested event payload returns 200", nested_ok.status_code == 200)
check("moderately nested event payload is dispatched", len(calls) == 1)

# Non-JSON stays raw text, the same as before this refusal.
calls.clear()
raw = post_hook(b"hello")
check("non-JSON event body returns 200", raw.status_code == 200)
check(
    "non-JSON event body is kept as raw text",
    len(calls) == 1 and (calls[0]["payload"] or {}).get("raw") == "hello",
)

# The test door uses the same parser, so a sample capture cannot store NaN.
sample = client.post("/api/hooks/evt_open/test", json={"ping": "ok"})
check("test capture of a finite body returns 200", sample.status_code == 200)
refused_non_finite(
    post_hook(b'{"decision": NaN}', "/api/hooks/evt_open/test"),
    "event test URL NaN",
)
kept = catalog.latest_event_test_capture("EV_open")
check(
    "refused test body does not replace the capture",
    isinstance(kept, dict) and (kept.get("payload") or {}).get("ping") == "ok",
)

# --- a deeply nested event body is a clear 400, not a 500 -------------------
calls.clear()
deep = ("[" * 20000 + "]" * 20000).encode()
check("deep body is under the size cap", len(deep) < webhooks._MAX_HOOK_BODY_BYTES)
deep_response = post_hook(deep)
check("deeply nested event body returns 400", deep_response.status_code == 400)
check("deeply nested event body names the nesting", TOO_DEEP in error_of(deep_response).lower())
check("deeply nested event body is not dispatched", len(calls) == 0)

over = client.post("/api/hooks/evt_open", content=b"x" * (webhooks._MAX_HOOK_BODY_BYTES + 1))
check("oversized live event body returns 413", over.status_code == 413)
check("oversized live event body is not dispatched", len(calls) == 0)

# --- run URLs: the same numbers are refused ---------------------------------
setup = client.post(
    "/api/auth/setup",
    json={
        "email": "admin@example.com",
        "password": "a strong password",
        "display_name": "Admin",
    },
)
check("local admin can be created", setup.status_code == 200)

RUN_BODIES = (
    ("NaN", b'{"params": {"decision": NaN}}'),
    ("Infinity", b'{"params": {"decision": Infinity}}'),
    ("-Infinity", b'{"params": {"decision": -Infinity}}'),
    ("1e999", b'{"params": {"n": 1e999}}'),
)
for label, body in RUN_BODIES:
    refused_non_finite(
        client.post(
            "/api/spaces/SP_TEST/sequences/SEQ_MISSING/run",
            content=body,
            headers=JSON,
        ),
        f"space run URL {label}",
    )
    state_body = body.replace(b"{", b'{"space_id": "SP_TEST", "state_id": "missing", ', 1)
    refused_non_finite(
        client.post("/api/sequence/run", content=state_body, headers=JSON),
        f"sequence run URL {label}",
    )

finite_space = client.post(
    "/api/spaces/SP_TEST/sequences/SEQ_MISSING/run",
    json={"params": {"decision": "approved", "n": 1}},
)
check("a finite space run reaches sequence lookup", finite_space.status_code == 404)
finite_state = client.post(
    "/api/sequence/run",
    json={"space_id": "SP_TEST", "state_id": "missing", "params": {"n": 1.5}},
)
check("a finite sequence run reaches state lookup", finite_state.status_code == 404)

# --- a row already stored with NaN or Infinity stays readable ----------------
finished = catalog.insert_state_package(
    {
        "steps": [],
        "response_parameters": [],
        "sequence_query_id": "SEQ_BAD",
        "space_id": "SP_TEST",
    },
    status="inactive",
    run_start_date="2026-03-01T00:00:00",
)
catalog.update_state_result(
    finished,
    {
        "status": "inactive",
        "state_id": finished,
        "resolved": {
            "decision": float("nan"),
            "post": "kept",
            "nested": {"score": float("inf")},
        },
        "final_result": {"n": float("-inf"), "label": "still here"},
        "executed": [],
    },
)
clean = catalog.insert_state_package(
    {
        "steps": [],
        "response_parameters": [],
        "sequence_query_id": "SEQ_CLEAN",
        "space_id": "SP_TEST",
    },
    status="inactive",
    run_start_date="2026-03-01T00:00:00",
)
catalog.update_state_result(
    clean,
    {"status": "inactive", "state_id": clean, "resolved": {"n": 1.5, "ok": True}, "count": 0},
)
pending = catalog.insert_state_package(
    {
        "steps": [],
        "response_parameters": [],
        "sequence_query_id": "SEQ_PENDING",
        "space_id": "SP_TEST",
    },
    status="pending",
)
catalog.update_state_progress(
    pending,
    {
        "resolved": {"hp": float("nan"), "name": "hero", "rows": [float("inf"), 2]},
        "queue": ["step-1"],
    },
)

finished_response = client.get("/api/sequence/status", params={"state_id": finished})
check("status of a stored NaN result returns 200", finished_response.status_code == 200)
check("status of a stored NaN result is valid JSON", "NaN" not in finished_response.text and "Infinity" not in finished_response.text)
finished_body = finished_response.json()
check("status keeps the finite fields", finished_body.get("resolved", {}).get("post") == "kept")
check("status keeps a nested finite field", finished_body.get("final_result", {}).get("label") == "still here")
check("status renders NaN as null", finished_body.get("resolved", {}).get("decision") is None)
check("status renders Infinity as null", finished_body.get("resolved", {}).get("nested", {}).get("score") is None)
check("status renders -Infinity as null", finished_body.get("final_result", {}).get("n") is None)

clean_response = client.get("/api/sequence/status", params={"state_id": clean})
clean_body = clean_response.json()
check("a finite stored result still returns 200", clean_response.status_code == 200)
check(
    "a finite stored number is unchanged",
    clean_body.get("resolved", {}).get("n") == 1.5 and clean_body.get("count") == 0 and clean_body.get("resolved", {}).get("ok") is True,
)

pending_response = client.get("/api/sequence/status", params={"state_id": pending})
pending_body = pending_response.json()
check("status of a stored NaN progress returns 200", pending_response.status_code == 200)
check("pending status keeps the step queue", pending_body.get("queue") == ["step-1"])
check("pending status keeps the finite name", pending_body.get("resolved", {}).get("name") == "hero")
check("pending status renders NaN as null", pending_body.get("resolved", {}).get("hp") is None)
check("pending status renders a list infinity as null", pending_body.get("resolved", {}).get("rows") == [None, 2])

bad_audit = catalog.record_audit(
    "SP_TEST",
    ["SEQ_BAD"],
    trigger="external",
    parameter_map={
        "decision": float("nan"),
        "post": "kept",
        "limit": float("inf"),
        "tags": [float("-inf"), "ok"],
    },
    detail={"note": "visible", "score": float("nan")},
)
good_audit = catalog.record_audit(
    "SP_TEST",
    ["SEQ_GOOD"],
    trigger="manual",
    parameter_map={"post": "clean"},
)
audit_response = client.get("/api/audit-log", params={"space_id": "SP_TEST", "limit": 10})
check("audit log with a stored NaN row returns 200", audit_response.status_code == 200)
check(
    "audit log with a stored NaN row is valid JSON",
    "NaN" not in audit_response.text and "Infinity" not in audit_response.text,
)
entries = {row.get("id"): row for row in audit_response.json().get("entries") or []}
bad_row = entries.get(bad_audit) or {}
good_row = entries.get(good_audit) or {}
bad_map = bad_row.get("parameter_map") or {}
check("audit log still returns the bad row", bool(bad_row))
check("audit log still returns the other row", (good_row.get("parameter_map") or {}).get("post") == "clean")
check("audit log keeps the finite parameter", bad_map.get("post") == "kept")
check("audit log renders NaN as null", bad_map.get("decision") is None)
check("audit log renders Infinity as null", bad_map.get("limit") is None)
check("audit log renders a list infinity as null", bad_map.get("tags") == [None, "ok"])
check("audit log keeps the finite detail", (bad_row.get("detail") or {}).get("note") == "visible")
check("audit log renders a detail NaN as null", (bad_row.get("detail") or {}).get("score") is None)

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("All checks passed.")
