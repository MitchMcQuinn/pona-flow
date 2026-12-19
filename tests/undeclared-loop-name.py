#!/usr/bin/env python3
"""Refuse a for/while loop whose condition tests an undeclared name.

The undeclared-name remainder of DEF-harness-010:

  - create/update save (POST /api/queries/upsert, the door create_sequence and
    update_sequence use) is refused with the compose reason;
  - a sequence that already has the mistake answers HTTP 400 on compose and run,
    never HTTP 500;
  - a loop whose tested name is a declared parameter or a RETURN alias still
    saves and runs;
  - a count above the configured cap stays refused at save;
  - a count loop without a cycle still saves.

Local SQLite catalog. STEP entities and POINTS_TO edges are stubbed so the
checks do not need Neo4j. Operation steps run from the composed package.

Run from the repo root: ``python tests/undeclared-loop-name.py``
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))

from server import config  # noqa: E402

UNDECLARED = "hp_left"
ALIAS = "hp_now"
DECLARED = "flag"
REASON = (
    f"for/while tests {UNDECLARED!r}, which is not a parameter of this sequence "
    "or a RETURN alias projected by any of its steps."
)
COUNT_CAP_REASON = (
    "A for loop of 2000 iterations exceeds this sequence's maximum of 1000. "
    "Lower the count or raise the maximum."
)

STEP_LABEL = "uw_head"
STEP_ID = "STEP_HEAD"
OP_ID = "Q_HEAD"
SEQ_CYPHER = f"MATCH (n:STEP {{ attributive_label: '{STEP_LABEL}' }}) RETURN *"

ENTITIES = {
    STEP_ID: {
        "attributive_label": STEP_LABEL,
        "payload": {"query_id": OP_ID},
        "parameters": [],
    }
}

SELF_EDGE = {
    STEP_ID: [
        {
            "target": STEP_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        }
    ]
}


def _while(parameter: str, value: str = "1") -> dict:
    return {
        "type": "for_while",
        "condition": {"parameter": parameter, "operator": "=", "value": value},
        "max_iterations": 4,
    }


class UndeclaredLoopNameTest(unittest.TestCase):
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
                "PONA_FLOW_DATA_DIR": self._tmpdir.name,
                "PONA_FLOW_AUTH_MODE": "local",
                "PONA_FLOW_DISABLE_AUTH": "",
                "PONA_FLOW_ALLOW_OPEN_SIGNUP": "",
                "SUPERADMIN_EMAIL": "",
                "SUPERADMIN_CLERK_ID": "",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        catalog_path = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog_path.start()
        self.addCleanup(catalog_path.stop)

        from fastapi.testclient import TestClient

        from server import (
            catalog,
            execution_compose,
            local_auth,
            migrations,
            schema_workflow,
            starter_workflow,
        )
        from server.app import app

        catalog._ensured_catalog_paths.discard(str(self.db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()

        starter = patch.object(
            starter_workflow,
            "install_starter_workflow",
            return_value={"sequence_id": "", "name": ""},
        )
        starter.start()
        self.addCleanup(starter.stop)
        refresh = patch.object(schema_workflow, "refresh_after_sequence_save", return_value=None)
        refresh.start()
        self.addCleanup(refresh.stop)

        self.edges: dict = dict(SELF_EDGE)
        entities = patch.object(execution_compose, "_load_step_entities", return_value=ENTITIES)
        entities.start()
        self.addCleanup(entities.stop)
        adjacency = patch.object(
            execution_compose,
            "_load_step_adjacency",
            side_effect=lambda space_id, entities=None: self.edges,
        )
        adjacency.start()
        self.addCleanup(adjacency.stop)

        self.catalog = catalog
        self.client = TestClient(app, base_url=self.BASE, raise_server_exceptions=False)
        setup = self.client.post(
            "/api/auth/setup",
            json={"email": "admin@example.com", "password": "a strong password"},
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        created = self.client.post(
            "/api/spaces/create",
            json={"name": "Undeclared Loop"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = created.json()["id"]
        saved_op = self.client.post(
            "/api/queries/upsert",
            json={
                "id": OP_ID,
                "space_id": self.space_id,
                "name": "read hp",
                "kind": "operation",
                "operation": "read",
                "cypher": [f"RETURN 1 AS {ALIAS}"],
                "sqlite": [],
                "parameters": [],
                "runtime_enabled": 1,
            },
            headers={"Origin": self.BASE},
        )
        self.assertEqual(saved_op.status_code, 200, saved_op.text)

    def _upsert(
        self,
        query_id: str,
        name: str,
        loop_config: dict,
        parameters: list | None = None,
    ):
        return self.client.post(
            "/api/queries/upsert",
            json={
                "id": query_id,
                "space_id": self.space_id,
                "name": name,
                "kind": "sequence",
                "operation": "read",
                "cypher": [SEQ_CYPHER],
                "sqlite": [],
                "parameters": parameters or [],
                "loop_config": loop_config,
                "runtime_enabled": 1,
                "triggerable": 1,
            },
            headers={"Origin": self.BASE},
        )

    def _compose(self, query_id: str):
        return self.client.post(
            "/api/sequence/compose",
            json={"space_id": self.space_id, "query_id": query_id},
            headers={"Origin": self.BASE},
        )

    def _run(self, query_id: str, params: dict | None = None):
        return self.client.post(
            f"/api/spaces/{self.space_id}/sequences/{query_id}/run",
            json={"params": params or {}},
            headers={"Origin": self.BASE},
        )

    def _store_legacy(self, query_id: str, name: str, loop_config: dict) -> None:
        self.catalog.upsert_queries_catalog_row(
            query_id,
            self.space_id,
            name,
            [SEQ_CYPHER],
            [],
            [],
            kind="sequence",
            operation="read",
            runtime_enabled=1,
            author_selectable=1,
            triggerable=1,
            loop_config=json.dumps(loop_config),
        )

    def test_save_refuses_an_undeclared_name_with_the_compose_reason(self) -> None:
        created = self._upsert("SEQ_BAD", "undeclared while", _while(UNDECLARED))
        self.assertEqual(created.status_code, 400, created.text)
        self.assertEqual(created.json().get("error"), REASON)
        listed = self.client.get(f"/api/queries?space_id={self.space_id}")
        ids = [row.get("id") for row in listed.json().get("queries") or []]
        self.assertNotIn("SEQ_BAD", ids)

        ok = self._upsert("SEQ_OK", "alias while", _while(ALIAS))
        self.assertEqual(ok.status_code, 200, ok.text)
        updated = self._upsert("SEQ_OK", "alias while", _while(UNDECLARED))
        self.assertEqual(updated.status_code, 400, updated.text)
        self.assertEqual(updated.json().get("error"), REASON)
        stored = self.catalog.fetch_query_for_compose("SEQ_OK", self.space_id)
        self.assertEqual(
            (stored or {}).get("loop_config", {}).get("condition", {}).get("parameter"),
            ALIAS,
        )

    def test_declared_parameter_and_return_alias_still_save(self) -> None:
        declared = self._upsert(
            "SEQ_FLAG",
            "flag while",
            _while(DECLARED, "yes"),
            parameters=[{"name": DECLARED, "value": "no"}],
        )
        self.assertEqual(declared.status_code, 200, declared.text)
        alias = self._upsert("SEQ_ALIAS", "alias while", _while(ALIAS))
        self.assertEqual(alias.status_code, 200, alias.text)

    def test_legacy_undeclared_name_is_400_on_compose_and_run(self) -> None:
        self._store_legacy("SEQ_LEGACY", "legacy while", _while(UNDECLARED))
        composed = self._compose("SEQ_LEGACY")
        self.assertEqual(composed.status_code, 400, composed.text)
        self.assertNotEqual(composed.status_code, 500)
        self.assertEqual(composed.json().get("error"), REASON)

        ran = self._run("SEQ_LEGACY", {UNDECLARED: "1"})
        self.assertEqual(ran.status_code, 400, ran.text)
        self.assertNotEqual(ran.status_code, 500)
        self.assertEqual(ran.json().get("error"), REASON)

        missing = self.client.post(
            f"/api/spaces/{self.space_id}/sequences/ID_doesnotexist/run",
            json={"params": {}},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.json().get("error"), "sequence not found")

    def test_declared_parameter_loop_runs(self) -> None:
        saved = self._upsert(
            "SEQ_FLAG",
            "flag while",
            _while(DECLARED, "yes"),
            parameters=[{"name": DECLARED}],
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        composed = self._compose("SEQ_FLAG")
        self.assertEqual(composed.status_code, 200, composed.text)
        ran = self._run("SEQ_FLAG", {DECLARED: "no"})
        self.assertEqual(ran.status_code, 200, ran.text)
        self.assertEqual(ran.json().get("status"), "inactive", ran.text)

    def test_count_cap_still_refused_and_count_without_cycle_still_saves(self) -> None:
        over = self._upsert("SEQ_CAP", "over cap", {"type": "for", "count": 2000})
        self.assertEqual(over.status_code, 400, over.text)
        self.assertEqual(over.json().get("error"), COUNT_CAP_REASON)

        self.edges = {}
        no_cycle = self._upsert("SEQ_FIVE", "five turns", {"type": "for", "count": 5})
        self.assertEqual(no_cycle.status_code, 200, no_cycle.text)
        composed = self._compose("SEQ_FIVE")
        self.assertEqual(composed.status_code, 400, composed.text)
        self.assertIn("no cycle", composed.json().get("error") or "")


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


class LiveReturnAliasLoopTest(unittest.TestCase):
    """A RETURN alias loop still saves and runs against local Neo4j."""

    BASE = "http://127.0.0.1"

    def setUp(self) -> None:
        if not _neo4j_ready():
            self.skipTest("local neo4j is not reachable")
        config.load_env_files()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.db_path = Path(self._tmpdir.name) / "catalog.db"
        env = patch.dict(
            os.environ,
            {
                "SQLITE_DATABASE_PATH": str(self.db_path),
                "PONA_FLOW_CATALOG_SQLITE_KEY": "SQLITE_DATABASE_PATH",
                "PONA_FLOW_DATA_DIR": self._tmpdir.name,
                "PONA_FLOW_AUTH_MODE": "local",
                "PONA_FLOW_DISABLE_AUTH": "",
                "PONA_FLOW_ALLOW_OPEN_SIGNUP": "",
                "SUPERADMIN_EMAIL": "",
                "SUPERADMIN_CLERK_ID": "",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        catalog_path = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog_path.start()
        self.addCleanup(catalog_path.stop)

        from fastapi.testclient import TestClient

        from server import catalog, graph, local_auth, migrations
        from server.app import app
        from server.starter_workflow import STARTER_SEQUENCE_NAME

        catalog._ensured_catalog_paths.discard(str(self.db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()
        self.graph = graph
        self.starter_name = STARTER_SEQUENCE_NAME
        self.client = TestClient(app, base_url=self.BASE, raise_server_exceptions=False)
        setup = self.client.post(
            "/api/auth/setup",
            json={"email": "admin@example.com", "password": "a strong password"},
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        created = self.client.post(
            "/api/spaces/create",
            json={"name": "Alias Loop"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = created.json()["id"]
        nodes = self.client.get(
            "/api/graph/nodes-by-label",
            params={"space_id": self.space_id, "node_label": "STEP"},
        )
        self.assertEqual(nodes.status_code, 200, nodes.text)
        steps = nodes.json().get("nodes") or []
        self.assertTrue(steps, nodes.text)
        self.step_label = str(steps[0].get("attributive_label") or "")
        self.step_id = str(steps[0].get("id") or "")
        self.assertTrue(self.step_label and self.step_id, steps)
        self.graph.run_cypher_for_space(
            self.space_id,
            "MATCH (s:STEP {id: $id}) "
            "MERGE (s)-[r:POINTS_TO {id: $rid}]->(s) "
            "SET r.attributive_label = 'next'",
            {"id": self.step_id, "rid": "REL_ALIAS_LOOP"},
        )

    def tearDown(self) -> None:
        space_id = getattr(self, "space_id", "")
        if not space_id:
            return
        try:
            self.graph.run_cypher_for_space(
                space_id,
                "MATCH (n:STEP) DETACH DELETE n",
                {},
            )
        except Exception:
            pass

    def test_return_alias_loop_saves_and_runs(self) -> None:
        saved = self.client.post(
            "/api/queries/upsert",
            json={
                "id": "SEQ_ALIAS_LIVE",
                "space_id": self.space_id,
                "name": "alias live",
                "kind": "sequence",
                "operation": "read",
                "cypher": [
                    "MATCH (n:STEP { attributive_label: '%s' }) RETURN *"
                    % self.step_label
                ],
                "sqlite": [],
                "parameters": [],
                "loop_config": _while("message", "keep"),
                "runtime_enabled": 1,
                "triggerable": 1,
            },
            headers={"Origin": self.BASE},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        composed = self.client.post(
            "/api/sequence/compose",
            json={"space_id": self.space_id, "query_id": "SEQ_ALIAS_LIVE"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(composed.status_code, 200, composed.text)
        ran = self.client.post(
            f"/api/spaces/{self.space_id}/sequences/SEQ_ALIAS_LIVE/run",
            json={"params": {}},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(ran.status_code, 200, ran.text)
        self.assertEqual(ran.json().get("status"), "inactive", ran.text)

        refused = self.client.post(
            "/api/queries/upsert",
            json={
                "id": "SEQ_BAD_LIVE",
                "space_id": self.space_id,
                "name": "bad live",
                "kind": "sequence",
                "operation": "read",
                "cypher": [
                    "MATCH (n:STEP { attributive_label: '%s' }) RETURN *"
                    % self.step_label
                ],
                "sqlite": [],
                "parameters": [],
                "loop_config": _while(UNDECLARED),
                "runtime_enabled": 1,
                "triggerable": 1,
            },
            headers={"Origin": self.BASE},
        )
        self.assertEqual(refused.status_code, 400, refused.text)
        self.assertEqual(refused.json().get("error"), REASON)

    def test_create_and_update_sequence_tools_refuse_with_the_reason(self) -> None:
        from server import rbac

        role = self.client.post(
            "/api/space/roles/upsert",
            json={
                "space_id": self.space_id,
                "name": "Author",
                "permissions": {
                    "flows": list(rbac.ALL_FLOWS),
                    "sequences": {"all": True, "ids": []},
                    "manage_space": False,
                },
            },
            headers={"Origin": self.BASE},
        )
        self.assertEqual(role.status_code, 200, role.text)
        minted = self.client.post(
            f"/api/spaces/{self.space_id}/agent-keys",
            json={"name": "qa-undeclared-loop", "role_id": role.json()["id"]},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(minted.status_code, 200, minted.text)
        token = str(minted.json().get("token") or "")
        self.assertTrue(token.startswith("stg_"))

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        import uvicorn
        from server.app import app

        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(lambda: setattr(server, "should_exit", True))
        deadline = time.time() + 10
        while time.time() < deadline and not server.started:
            time.sleep(0.05)
        self.assertTrue(server.started, "engine did not start")

        tsx = ROOT / "App" / "ui" / "node_modules" / ".bin" / "tsx"
        env = os.environ.copy()
        env.update(
            {
                "PONA_FLOW_API_BASE": f"http://127.0.0.1:{port}",
                "PONA_FLOW_SPACE_ID": self.space_id,
                "PONA_FLOW_KEY": token,
                "ENTRY_STEP": self.step_label,
            }
        )
        ran = subprocess.run(
            [str(tsx), str(ROOT / "tests" / "undeclared-loop-name-mcp.mjs")],
            cwd=str(ROOT / "App" / "ui"),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertIn("undeclared-loop-name-mcp: ok", ran.stdout)


if __name__ == "__main__":
    unittest.main()
