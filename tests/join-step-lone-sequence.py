#!/usr/bin/env python3
"""A join with no inbound arm is refused; a real join still composes.

DEF-agency-owner-004:

  - saving a one-step sequence that wraps a lone join is HTTP 400 with the
    compose reason, and the row is not stored;
  - composing or running a stored lone-join sequence is HTTP 400, never 500;
  - a diamond whose arms meet at a join still saves and composes.

No Neo4j: the STEP graph is stubbed and the catalog is a throwaway SQLite file.

Run from the repo root: ``python tests/join-step-lone-sequence.py``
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

JOIN_LABEL = "merge_branches_join"
JOIN_ID = "STEP_JOIN"
ENTRY_LABEL = "split_work"
ENTRY_ID = "STEP_SPLIT"
ARM_B_ID = "STEP_ARM_B"
ARM_C_ID = "STEP_ARM_C"
SEQ_LONE = "SEQ_LONE_JOIN"
SEQ_JOIN = "SEQ_REAL_JOIN"
SEQ_LEGACY = "SEQ_LEGACY_JOIN"

JOIN_REASON = (
    f"Join step {JOIN_ID!r} has no incoming transition in this sequence. "
    "Draw the arms into the join; the outgoing edge is the continuation."
)

JOIN_CYPHER = f"MATCH (n:STEP {{ attributive_label: '{JOIN_LABEL}' }}) RETURN *"
DIAMOND_CYPHER = (
    f"MATCH path = (:STEP {{ attributive_label: '{ENTRY_LABEL}' }})-[*]->(downstream) "
    "RETURN path"
)

JOIN_ONLY_ENTITIES = {
    JOIN_ID: {
        "attributive_label": JOIN_LABEL,
        "payload": {"kind": "join"},
        "parameters": [],
    }
}

DIAMOND_ENTITIES = {
    ENTRY_ID: {
        "attributive_label": ENTRY_LABEL,
        "payload": {"endpoint": "http://example.test/split"},
        "parameters": [],
    },
    ARM_B_ID: {
        "attributive_label": "arm_b",
        "payload": {"endpoint": "http://example.test/b"},
        "parameters": [],
    },
    ARM_C_ID: {
        "attributive_label": "arm_c",
        "payload": {"endpoint": "http://example.test/c"},
        "parameters": [],
    },
    JOIN_ID: {
        "attributive_label": JOIN_LABEL,
        "payload": {"kind": "join"},
        "parameters": [],
    },
}

DIAMOND_EDGES = {
    ENTRY_ID: [
        {
            "target": ARM_B_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        },
        {
            "target": ARM_C_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        },
    ],
    ARM_B_ID: [
        {
            "target": JOIN_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        }
    ],
    ARM_C_ID: [
        {
            "target": JOIN_ID,
            "attributive_label": "NEXT",
            "condition": "",
            "condition_type": "",
        }
    ],
}


class JoinStepLoneSequenceTest(unittest.TestCase):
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

        self.entities = dict(JOIN_ONLY_ENTITIES)
        self.edges: dict = {}
        entities = patch.object(
            execution_compose,
            "_load_step_entities",
            side_effect=lambda space_id: self.entities,
        )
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
            json={"name": "Join Step"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = created.json()["id"]

    def _upsert(self, query_id: str, name: str, cypher: str):
        return self.client.post(
            "/api/queries/upsert",
            json={
                "id": query_id,
                "space_id": self.space_id,
                "name": name,
                "kind": "sequence",
                "operation": "read",
                "cypher": [cypher],
                "sqlite": [],
                "parameters": [],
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

    def _run(self, query_id: str):
        return self.client.post(
            f"/api/spaces/{self.space_id}/sequences/{query_id}/run",
            json={"params": {}},
            headers={"Origin": self.BASE},
        )

    def _store_legacy_lone_join(self) -> None:
        self.catalog.upsert_queries_catalog_row(
            SEQ_LEGACY,
            self.space_id,
            JOIN_LABEL,
            [JOIN_CYPHER],
            [],
            [],
            kind="sequence",
            operation="read",
            runtime_enabled=1,
            author_selectable=1,
            triggerable=1,
        )

    def test_saving_a_lone_join_sequence_is_400_and_not_stored(self) -> None:
        saved = self._upsert(SEQ_LONE, JOIN_LABEL, JOIN_CYPHER)
        self.assertEqual(saved.status_code, 400, saved.text)
        self.assertNotEqual(saved.status_code, 500)
        self.assertEqual(saved.json().get("error"), JOIN_REASON)
        listed = self.client.get(
            f"/api/queries?space_id={self.space_id}",
            headers={"Origin": self.BASE},
        )
        ids = [row.get("id") for row in listed.json().get("queries") or []]
        self.assertNotIn(SEQ_LONE, ids)

    def test_compose_of_a_stored_lone_join_is_400_with_the_reason(self) -> None:
        self._store_legacy_lone_join()
        response = self._compose(SEQ_LEGACY)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertNotEqual(response.status_code, 500)
        self.assertEqual(response.json().get("error"), JOIN_REASON)

    def test_run_of_a_stored_lone_join_is_400_never_500(self) -> None:
        self._store_legacy_lone_join()
        response = self._run(SEQ_LEGACY)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertNotEqual(response.status_code, 500)
        self.assertEqual(response.json().get("error"), JOIN_REASON)

    def test_a_join_with_inbound_arms_saves_and_composes(self) -> None:
        self.entities = dict(DIAMOND_ENTITIES)
        self.edges = dict(DIAMOND_EDGES)
        saved = self._upsert(SEQ_JOIN, "merge branches", DIAMOND_CYPHER)
        self.assertEqual(saved.status_code, 200, saved.text)
        composed = self._compose(SEQ_JOIN)
        self.assertEqual(composed.status_code, 200, composed.text)
        steps = composed.json()["package"]["steps"]
        kinds = {step.get("id"): step.get("kind") for step in steps}
        self.assertEqual(kinds.get(JOIN_ID), "join")
        inbound = [
            step.get("id")
            for step in steps
            if any(edge.get("id") == JOIN_ID for edge in step.get("next") or [])
        ]
        self.assertEqual(sorted(inbound), [ARM_B_ID, ARM_C_ID])


if __name__ == "__main__":
    unittest.main()
