#!/usr/bin/env python3
"""A for loop whose steps contain no cycle is HTTP 400, not 500.

The reason text is the one compose already raises. A for loop that does have a
cycle, and a plain sequence with no cycle, still compose. No Neo4j: the STEP
graph is stubbed and the catalog is a throwaway SQLite file.

Run from the repo root: ``python tests/count-loop-no-cycle.py``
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

from server import config  # noqa: E402

NO_CYCLE_REASON = (
    "This sequence is set to loop (for) but its steps contain no cycle. "
    "Add a transition from a later step back to an earlier one to close the loop."
)

STEP_LABEL = "take_turn"
STEP_ID = "STEP_TAKE"
SEQ_FOR = "SEQ_FIVE"
SEQ_DAG = "SEQ_ONCE"

ENTITIES = {
    STEP_ID: {
        "attributive_label": STEP_LABEL,
        "payload": {"endpoint": "http://example.test/turn"},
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

STEP_CYPHER = f"MATCH (n:STEP {{ attributive_label: '{STEP_LABEL}' }}) RETURN *"


class CountLoopNoCycleTest(unittest.TestCase):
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

        from server import catalog, execution_compose, local_auth, migrations, schema_workflow, starter_workflow
        from server.app import app

        catalog._ensured_catalog_paths.discard(str(self.db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()

        # Keep this test off the graph. Space create and a sequence save both
        # try to touch Neo4j; those side effects are not what this checks.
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

        self.edges: dict = {}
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

        self.client = TestClient(app, base_url=self.BASE, raise_server_exceptions=False)
        setup = self.client.post(
            "/api/auth/setup",
            json={"email": "admin@example.com", "password": "a strong password"},
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        created = self.client.post(
            "/api/spaces/create",
            json={"name": "Count Loop"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = created.json()["id"]
        self._save_sequence(SEQ_FOR, "five turns", {"type": "for", "count": 5})
        self._save_sequence(SEQ_DAG, "one pass", {"type": "dag"})

    def _save_sequence(self, query_id: str, name: str, loop_config: dict) -> None:
        saved = self.client.post(
            "/api/queries/upsert",
            json={
                "id": query_id,
                "space_id": self.space_id,
                "name": name,
                "kind": "sequence",
                "operation": "read",
                "cypher": [STEP_CYPHER],
                "sqlite": [],
                "parameters": [],
                "loop_config": loop_config,
                "runtime_enabled": 1,
                "triggerable": 1,
            },
            headers={"Origin": self.BASE},
        )
        self.assertEqual(saved.status_code, 200, saved.text)

    def _compose(self, query_id: str):
        return self.client.post(
            "/api/sequence/compose",
            json={"space_id": self.space_id, "query_id": query_id},
            headers={"Origin": self.BASE},
        )

    def test_for_without_cycle_is_400_with_the_existing_reason(self) -> None:
        self.edges = {}
        response = self._compose(SEQ_FOR)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertNotEqual(response.status_code, 500)
        self.assertEqual(response.json().get("error"), NO_CYCLE_REASON)

    def test_for_with_a_cycle_composes(self) -> None:
        self.edges = SELF_EDGE
        response = self._compose(SEQ_FOR)
        self.assertEqual(response.status_code, 200, response.text)
        loop = response.json()["package"]["loop"]
        self.assertEqual(loop["type"], "for")
        self.assertEqual(loop["count"], 5)
        self.assertEqual(loop["back_edge"], {"from": STEP_ID, "to": STEP_ID})

    def test_dag_without_a_cycle_still_composes(self) -> None:
        self.edges = {}
        response = self._compose(SEQ_DAG)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("loop", response.json()["package"])


if __name__ == "__main__":
    unittest.main()
