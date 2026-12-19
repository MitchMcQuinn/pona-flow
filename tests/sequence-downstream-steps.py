#!/usr/bin/env python3
"""A sequence whose read walks downstream includes the steps that follow its entry.

A one-step MATCH stays scoped to the entry even when that STEP points at another.
Rewriting the same catalog row to the downstream walk is what "add next step"
does for a one-step sequence. No Neo4j: the STEP graph is stubbed.

Run from the repo root: ``python tests/sequence-downstream-steps.py``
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

ENTRY = "draft_post"
FOLLOW = "copy_check"
ENTRY_ID = "STEP_DRAFT"
FOLLOW_ID = "STEP_COPY"
SEQ_ONE = "SEQ_ONE"
SEQ_DOWN = "SEQ_DOWN"

ENTITIES = {
    ENTRY_ID: {
        "attributive_label": ENTRY,
        "payload": {"endpoint": "http://example.test/draft"},
        "parameters": [],
    },
    FOLLOW_ID: {
        "attributive_label": FOLLOW,
        "payload": {"endpoint": "http://example.test/copy"},
        "parameters": [],
    },
}

EDGES = {
    ENTRY_ID: [
        {
            "target": FOLLOW_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        }
    ]
}

ONE_STEP_CYPHER = f"MATCH (n:STEP {{ attributive_label: '{ENTRY}' }}) RETURN *"
DOWNSTREAM_CYPHER = (
    f"MATCH path = (:STEP {{ attributive_label: '{ENTRY}' }})-[*]->(downstream) RETURN path"
)


class SequenceDownstreamStepsTest(unittest.TestCase):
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

        entities = patch.object(execution_compose, "_load_step_entities", return_value=ENTITIES)
        entities.start()
        self.addCleanup(entities.stop)
        adjacency = patch.object(
            execution_compose,
            "_load_step_adjacency",
            side_effect=lambda space_id, entities=None: EDGES,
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
            json={"name": "Downstream"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = created.json()["id"]
        self._save_sequence(SEQ_ONE, "draft only", [ONE_STEP_CYPHER], one_step=True)
        self._save_sequence(SEQ_DOWN, "draft pipeline", [DOWNSTREAM_CYPHER], one_step=False)

    def _save_sequence(self, query_id: str, name: str, cypher: list[str], one_step: bool) -> None:
        builder_config = {
            "version": 1,
            "runtimeEnabled": True,
            "matchPositions": {},
            "query": {
                "id": query_id,
                "name": name,
                "operation": "read",
                "parameters": [],
                "match": [
                    {
                        "label": "STEP",
                        "patterns": [
                            {
                                "path": [
                                    {
                                        "kind": "node",
                                        "node": {
                                            "variable": "n1",
                                            "attributive_label": ENTRY,
                                            "properties": [],
                                        },
                                    }
                                ]
                            }
                        ],
                    }
                ],
                "return": {"distinct": False, "items": []},
            },
        }
        if not one_step:
            builder_config["query"]["read_traversal"] = "downstream"
        saved = self.client.post(
            "/api/queries/upsert",
            json={
                "id": query_id,
                "space_id": self.space_id,
                "name": name,
                "kind": "sequence",
                "operation": "read",
                "cypher": cypher,
                "sqlite": [],
                "parameters": [],
                "runtime_enabled": 1,
                "triggerable": 1,
                "builder_config": builder_config,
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

    def _step_ids(self, response) -> set[str]:
        package = response.json().get("package") or {}
        return {str(step.get("id") or "") for step in package.get("steps") or []}

    def test_one_step_sequence_does_not_inherit_the_following_step(self) -> None:
        response = self._compose(SEQ_ONE)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._step_ids(response), {ENTRY_ID})

    def test_downstream_sequence_includes_the_following_step(self) -> None:
        response = self._compose(SEQ_DOWN)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._step_ids(response), {ENTRY_ID, FOLLOW_ID})

    def test_rewriting_the_one_step_row_to_downstream_includes_the_following_step(self) -> None:
        self._save_sequence(SEQ_ONE, "draft only", [DOWNSTREAM_CYPHER], one_step=False)
        response = self._compose(SEQ_ONE)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._step_ids(response), {ENTRY_ID, FOLLOW_ID})

    def test_nav_marks_the_rewritten_sequence_as_multi_step(self) -> None:
        self._save_sequence(SEQ_ONE, "draft only", [DOWNSTREAM_CYPHER], one_step=False)
        listed = self.client.get(
            f"/api/queries?space_id={self.space_id}",
            headers={"Origin": self.BASE},
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        rows = {row["id"]: row for row in listed.json().get("queries") or []}
        self.assertEqual(rows[SEQ_DOWN]["single_step"], False)
        self.assertEqual(rows[SEQ_ONE]["single_step"], False)


if __name__ == "__main__":
    unittest.main()
