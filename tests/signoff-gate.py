#!/usr/bin/env python3
"""A parked sign-off names its event and step, and approve/reject resumes that run.

Covers DEF-agency-owner-007:
  - in-flight listing names the event and the wait step;
  - a signed-in approve or reject resumes only that parked run;
  - the finished result carries the decision and the branch values;
  - the HTTP sign-off door requires a session and returns the outcome.

No Neo4j. The catalog is a throwaway SQLite file.

Run from the repo root: ``python tests/signoff-gate.py``
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from Engine.server import catalog, config, execution, local_auth, migrations, signoff  # noqa: E402
from Engine.server.app import app  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def wait_step(step_id: str, event_id: str, target: str, label: str) -> dict:
    return {
        "id": step_id,
        "label": label,
        "kind": "wait",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "wait_mode": "event",
        "event_id": event_id,
        "next": [{"id": target, "condition_parameter": ""}],
    }


def decide_step(step_id: str, yes: str, no: str) -> dict:
    return {
        "id": step_id,
        "label": "decide",
        "kind": "operation",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [
            {
                "id": yes,
                "condition_parameter": "approved",
                "condition_expected": True,
            },
            {
                "id": no,
                "condition_parameter": "approved",
                "condition_expected": False,
            },
        ],
        "evaluation": {
            "name": "approved",
            "collision": "overwrite",
            "group_junction": "AND",
            "groups": [
                {
                    "statement_junction": "AND",
                    "statements": [{"x": "$decision", "operator": "=", "y": "approved"}],
                }
            ],
        },
        "assignments": [],
    }


def mark_step(step_id: str, key: str, value: str) -> dict:
    return {
        "id": step_id,
        "label": step_id,
        "kind": "operation",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
        "evaluation": {
            "name": f"{step_id}_ok",
            "collision": "overwrite",
            "group_junction": "AND",
            "groups": [
                {
                    "statement_junction": "AND",
                    "statements": [{"x": "1", "operator": "=", "y": "1"}],
                }
            ],
        },
        "assignments": [
            {
                "when": "always",
                "type": "string",
                "key": key,
                "value": value,
                "collision": "overwrite",
            }
        ],
    }


def package(steps: list[dict], sequence_id: str, space_id: str = "SP_TEST") -> dict:
    return {
        "steps": steps,
        "response_parameters": [],
        "sequence_query_id": sequence_id,
        "space_id": space_id,
        "owner_id": "userA",
    }


def pipeline(event_id: str, sequence_id: str) -> dict:
    return package(
        [
            wait_step("W", event_id, "D", "wait_for_signoff"),
            decide_step("D", "PUB", "REJ"),
            mark_step("PUB", "status", "published"),
            mark_step("REJ", "status", "rejected"),
        ],
        sequence_id,
    )


def park(event_id: str, sequence_id: str) -> str:
    state_id = catalog.insert_state_package(
        pipeline(event_id, sequence_id), status="inactive", run_start_date=None
    )
    result = execution.run_execution("SP_TEST", state_id, params=None)
    check(
        f"{sequence_id} parks on the event",
        result.get("status") == "waiting" and result.get("event_id") == event_id,
    )
    return state_id


def run_engine_checks() -> None:
    tmpdir = tempfile.mkdtemp(prefix="pona-flow-signoff-")
    tmp_db = Path(tmpdir) / "data.db"
    original = config.catalog_sqlite_path
    config.catalog_sqlite_path = lambda: tmp_db  # type: ignore[assignment]
    seed = config.connect_sqlite(tmp_db)
    seed.execute("CREATE TABLE IF NOT EXISTS spaces (id TEXT PRIMARY KEY, name TEXT)")
    seed.commit()
    seed.close()
    try:
        catalog.upsert_event(
            "EV_SIGN",
            "SP_TEST",
            "client signed off",
            {},
            [],
            [],
            type="external",
            external_package={
                "param_mappings": [{"source_path": "decision", "parameter": "decision"}]
            },
        )
        first = park("EV_SIGN", "SEQ_A")
        second = park("EV_SIGN", "SEQ_B")
        listed = catalog.list_in_flight_states("SP_TEST")
        by_id = {item.get("state_id"): item for item in listed}
        parked = by_id.get(first) or {}
        check("in-flight lists the parked run", first in by_id)
        check("waiting state names the event", parked.get("event_name") == "client signed off")
        check("waiting state names the step", parked.get("step_name") == "wait_for_signoff")
        check("waiting reason is event", parked.get("reason") == "event")

        approved = signoff.sign_off_run("SP_TEST", first, "approve", comment="ship it")
        check("approve finishes the parked run", approved.get("status") == "inactive")
        check("approve records the decision", approved.get("decision") == "approved")
        resolved = approved.get("resolved") if isinstance(approved.get("resolved"), dict) else {}
        check("approve takes the published branch", resolved.get("status") == "published")
        check(
            "approve leaves the other waiter parked",
            (catalog.fetch_state_package(second) or {}).get("status") == "waiting",
        )

        one_wait = wait_step("WONLY", "EV_SIGN", "UNUSED", "wait_for_signoff")
        one_wait["next"] = []
        one_step_id = catalog.insert_state_package(
            package([one_wait], "SEQ_ONE"),
            status="inactive",
            run_start_date=None,
        )
        one_parked = execution.run_execution("SP_TEST", one_step_id, params=None)
        check("one-step wait parks", one_parked.get("status") == "waiting")
        one_done = signoff.sign_off_run("SP_TEST", one_step_id, "approved", comment="ship it")
        check("one-step wait finishes after approve", one_done.get("status") == "inactive")

        rejected = signoff.sign_off_run("SP_TEST", second, "rejected")
        rejected_resolved = (
            rejected.get("resolved") if isinstance(rejected.get("resolved"), dict) else {}
        )
        check("reject finishes the parked run", rejected.get("status") == "inactive")
        check("reject takes the rejected branch", rejected_resolved.get("status") == "rejected")

        try:
            signoff.sign_off_run("SP_TEST", first, "maybe")
            check("an unknown decision is refused", False)
        except ValueError:
            check("an unknown decision is refused", True)
    finally:
        config.catalog_sqlite_path = original  # type: ignore[assignment]


def _insert_space(db_path: Path, space_id: str) -> None:
    conn = config.connect_sqlite(db_path)
    conn.execute(
        "INSERT INTO spaces (id, name, neo4j_uri_key, neo4j_user_key, neo4j_password_key, "
        "sqlite_database_path_key) VALUES (?, ?, 'NEO4J_URI', 'NEO4J_USER', "
        "'NEO4J_PASSWORD', 'SQLITE_DATABASE_PATH')",
        (space_id, space_id),
    )
    conn.commit()
    conn.close()


class SignOffRouteTest(unittest.TestCase):
    BASE = "http://127.0.0.1"

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.db_path = Path(self._tmpdir.name) / "catalog.db"
        env = patch.dict(
            os.environ,
            {
                "SQLITE_DATABASE_PATH": str(self.db_path),
                "PONA_FLOW_CATALOG_SQLITE_KEY": "SQLITE_DATABASE_PATH",
                "PONA_FLOW_AUTH_MODE": "local",
                "PONA_FLOW_DISABLE_AUTH": "",
                "PONA_FLOW_DATA_DIR": self._tmpdir.name,
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        catalog_patch = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()
        self.client = TestClient(app, base_url=self.BASE)

    def test_sign_off_route_requires_a_session_and_returns_the_outcome(self) -> None:
        setup = self.client.post(
            "/api/auth/setup",
            json={
                "email": "admin@example.test",
                "password": "a strong password",
                "display_name": "Admin",
            },
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        _insert_space(self.db_path, "SP_TEST")
        catalog.upsert_event(
            "EV_HTTP",
            "SP_TEST",
            "client signed off",
            {},
            [],
            [],
            type="external",
            external_package={
                "param_mappings": [{"source_path": "decision", "parameter": "decision"}]
            },
        )
        state_id = catalog.insert_state_package(
            pipeline("EV_HTTP", "SEQ_HTTP"), status="inactive", run_start_date=None
        )
        parked = execution.run_execution("SP_TEST", state_id, params=None)
        self.assertEqual(parked.get("status"), "waiting")

        anonymous = TestClient(app, base_url=self.BASE)
        denied = anonymous.post(
            "/api/sequence/sign-off",
            json={"space_id": "SP_TEST", "state_id": state_id, "decision": "approved"},
        )
        self.assertEqual(denied.status_code, 401)

        listed = self.client.get("/api/sequence/in-flight?space_id=SP_TEST")
        self.assertEqual(listed.status_code, 200, listed.text)
        runs = listed.json().get("runs") or []
        match = next((row for row in runs if row.get("state_id") == state_id), None)
        self.assertIsNotNone(match)
        self.assertEqual(match.get("event_name"), "client signed off")
        self.assertEqual(match.get("step_name"), "wait_for_signoff")

        signed = self.client.post(
            "/api/sequence/sign-off",
            json={
                "space_id": "SP_TEST",
                "state_id": state_id,
                "decision": "approved",
                "comment": "looks good",
            },
        )
        self.assertEqual(signed.status_code, 200, signed.text)
        body = signed.json()
        self.assertEqual(body.get("status"), "inactive")
        self.assertEqual(body.get("decision"), "approved")
        self.assertEqual((body.get("resolved") or {}).get("status"), "published")


if __name__ == "__main__":
    run_engine_checks()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SignOffRouteTest)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if failures or not result.wasSuccessful():
        if failures:
            print("failed engine checks:", ", ".join(failures))
        sys.exit(1)
    print("sign-off gate: ok")
