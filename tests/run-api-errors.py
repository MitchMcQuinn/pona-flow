#!/usr/bin/env python3
"""Clear errors for a missing sequence, a non-object params body, and an unknown space.

Covers DEF-harness-011, DEF-harness-013, and DEF-harness-012:

  - POST .../sequences/{id}/run with an id that does not exist is HTTP 404
    and does not report success;
  - the same missing id through MCP tools/call is an error result;
  - a run body whose params is a list or a string is HTTP 400 and does not
    run the sequence; an object params, including {}, still runs;
  - POST .../spaces/{unknown}/sequences/{id}/run is HTTP 404 and keeps the
    Unknown space id message.

Local SQLite catalog. Local Neo4j is used for the live Welcome run.
One process starts the MCP session manager only once, so the checks share
a single TestClient lifespan.

Run from the repo root: ``python tests/run-api-errors.py``
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))

from fastapi.testclient import TestClient  # noqa: E402

from server import catalog, config, local_auth, mcp_gateway, migrations  # noqa: E402
from server.app import app  # noqa: E402

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def _neo4j_ready() -> bool:
    """True when the local graph answers. Never prints connection details."""
    config.load_env_files()
    uri = (os.environ.get("NEO4J_URI") or "").strip()
    password = os.environ.get("NEO4J_PASSWORD") or ""
    if not uri or not password:
        return False
    try:
        from neo4j import GraphDatabase

        user = (os.environ.get("NEO4J_USER") or "neo4j").strip() or "neo4j"
        driver = GraphDatabase.driver(uri, auth=(user, password), connection_timeout=3)
        try:
            driver.verify_connectivity()
        finally:
            driver.close()
        return True
    except Exception:
        return False


class RunApiErrorsTest(unittest.TestCase):
    BASE = "http://127.0.0.1"

    def test_run_api_errors_and_a_real_sequence_still_runs(self) -> None:
        if not mcp_gateway.MCP_AVAILABLE:
            self.skipTest("mcp SDK is not installed")
        config.load_env_files()
        neo4j_ready = _neo4j_ready()

        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        db_path = Path(tmpdir.name) / "catalog.db"
        os.environ["SQLITE_DATABASE_PATH"] = str(db_path)
        os.environ["PONA_FLOW_CATALOG_SQLITE_KEY"] = "SQLITE_DATABASE_PATH"
        os.environ["PONA_FLOW_DATA_DIR"] = tmpdir.name
        os.environ["PONA_FLOW_AUTH_MODE"] = "local"
        os.environ["PONA_FLOW_DISABLE_AUTH"] = ""
        os.environ["PONA_FLOW_ALLOW_OPEN_SIGNUP"] = ""
        os.environ.pop("SUPERADMIN_EMAIL", None)
        os.environ.pop("SUPERADMIN_CLERK_ID", None)
        config.catalog_sqlite_path = lambda: db_path  # type: ignore[assignment]
        catalog._ensured_catalog_paths.discard(str(db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()

        with TestClient(app, base_url=self.BASE, follow_redirects=False) as client:
            setup = client.post(
                "/api/auth/setup",
                json={
                    "email": "admin@example.com",
                    "password": "a strong password",
                    "display_name": "Admin",
                },
            )
            self.assertEqual(setup.status_code, 200, setup.text)
            created = client.post(
                "/api/spaces/create",
                json={"name": f"Run Errors {uuid.uuid4().hex[:8]}"},
                headers={"Origin": self.BASE},
            )
            self.assertEqual(created.status_code, 200, created.text)
            space_id = str(created.json()["id"])
            listed = client.get(f"/api/queries?space_id={space_id}")
            self.assertEqual(listed.status_code, 200, listed.text)
            sequences = [
                row
                for row in listed.json().get("queries") or []
                if row.get("kind") == "sequence"
            ]
            sequence_id = str(sequences[0]["id"]) if sequences else ""

            missing = "ID_doesnotexist"
            rest = client.post(
                f"/api/spaces/{space_id}/sequences/{missing}/run",
                json={"params": {}},
            )
            self.assertEqual(rest.status_code, 404, rest.text)
            body = rest.json()
            self.assertEqual(body.get("error"), "sequence not found")
            self.assertNotEqual(body.get("status"), "inactive")
            self.assertNotIn("executed", body)

            minted = client.post(
                f"/api/spaces/{space_id}/agent-keys",
                json={"name": "qa-run-errors"},
            )
            self.assertEqual(minted.status_code, 200, minted.text)
            token = str(minted.json().get("token") or "")
            self.assertTrue(token.startswith("stg_"))
            mcp = client.post(
                f"/api/spaces/{space_id}/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": missing, "arguments": {}},
                },
                headers={**MCP_HEADERS, "X-Pona-Flow-Key": token},
                follow_redirects=False,
            )
            self.assertEqual(mcp.status_code, 200, mcp.text)
            payload = mcp.json()
            result = payload.get("result") or {}
            error = payload.get("error")
            is_error = bool(result.get("isError")) or error is not None
            self.assertTrue(is_error, payload)
            text = ""
            for item in result.get("content") or []:
                if isinstance(item, dict):
                    text += str(item.get("text") or "")
            if error:
                text += str(error)
            self.assertNotIn('"status": "inactive"', text)
            self.assertNotIn('"status":"inactive"', text)

            def state_count() -> int:
                conn = sqlite3.connect(db_path)
                try:
                    row = conn.execute("SELECT COUNT(*) FROM state").fetchone()
                finally:
                    conn.close()
                return int(row[0] if row else 0)

            run_id = sequence_id or missing
            before = state_count()
            for label, params in (("list", [1, 2, 3]), ("string", "amount=5")):
                refused = client.post(
                    f"/api/spaces/{space_id}/sequences/{run_id}/run",
                    json={"params": params},
                )
                self.assertEqual(
                    refused.status_code, 400, f"{label}: {refused.text}"
                )
                self.assertIn("params must be an object", refused.text)
                self.assertEqual(state_count(), before, label)

            unknown = client.post(
                f"/api/spaces/NO_SUCH_SPACE/sequences/{run_id}/run",
                json={"params": {}},
            )
            self.assertEqual(unknown.status_code, 404, unknown.text)
            self.assertEqual(
                unknown.json().get("error"),
                "Unknown space id: 'NO_SUCH_SPACE'",
            )

            if neo4j_ready:
                self.assertTrue(sequence_id, listed.text)
                empty = client.post(
                    f"/api/spaces/{space_id}/sequences/{sequence_id}/run",
                    json={"params": {}},
                )
                self.assertEqual(empty.status_code, 200, empty.text)
                ran = empty.json()
                self.assertEqual(ran.get("status"), "inactive", ran)
                self.assertTrue(ran.get("executed"), ran)

                again = client.post(
                    f"/api/spaces/{space_id}/sequences/{sequence_id}/run",
                    json={"params": {}},
                )
                self.assertEqual(again.status_code, 200, again.text)
                self.assertEqual(again.json().get("status"), "inactive", again.text)

                try:
                    from server import graph
                    from server.starter_workflow import STARTER_SEQUENCE_NAME

                    graph.run_cypher_for_space(
                        space_id,
                        "MATCH (n:STEP {attributive_label: $label}) DETACH DELETE n",
                        {"label": STARTER_SEQUENCE_NAME},
                    )
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
