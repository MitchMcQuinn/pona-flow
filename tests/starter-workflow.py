#!/usr/bin/env python3
"""A new space includes the Welcome sequence, and running it returns its hello.

The copy checks always run. The live run needs local Neo4j and skips when that
database does not answer. Run: ``python tests/starter-workflow.py`` from the repo root.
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
from server.starter_workflow import (  # noqa: E402
    STARTER_GROUP,
    STARTER_MESSAGE,
    STARTER_SEQUENCE_NAME,
    starter_read_cypher,
)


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


class StarterCopyTest(unittest.TestCase):
    def test_read_returns_one_constant_row(self) -> None:
        from server import graph_scope

        cypher = starter_read_cypher()
        scoped = graph_scope.scope_cypher(cypher)
        self.assertIn(STARTER_MESSAGE, scoped)
        self.assertTrue(scoped.lstrip().upper().startswith("RETURN"))

    def test_tour_and_guide_name_the_same_sequence(self) -> None:
        ui = (ROOT / "App/ui/src/starterWorkflow.ts").read_text(encoding="utf-8")
        tour = (ROOT / "App/ui/src/components/tour/tourSteps.tsx").read_text(encoding="utf-8")
        guide = (ROOT / "Docs/GETTING-STARTED.md").read_text(encoding="utf-8")
        app = (ROOT / "App/ui/src/App.tsx").read_text(encoding="utf-8")
        self.assertIn(f'"{STARTER_SEQUENCE_NAME}"', ui)
        self.assertIn("{STARTER_SEQUENCE_NAME}", tour)
        self.assertIn("run sequence", tour)
        self.assertIn("selectStarterSequence", app)
        self.assertIn(
            'sequence.kind === "sequence" && sequence.label === STARTER_SEQUENCE_NAME',
            app,
        )
        self.assertIn(STARTER_SEQUENCE_NAME, guide)
        self.assertIn(STARTER_GROUP, guide)
        self.assertIn(STARTER_MESSAGE, guide)
        self.assertNotIn("when one is available", guide)


class StarterRunTest(unittest.TestCase):
    BASE = "http://127.0.0.1"

    def setUp(self) -> None:
        if not _neo4j_ready():
            self.skipTest("local neo4j is not reachable")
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

        catalog._ensured_catalog_paths.discard(str(self.db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()
        self.graph = graph
        self.client = TestClient(app, base_url=self.BASE)
        setup = self.client.post(
            "/api/auth/setup",
            json={"email": "admin@example.com", "password": "a strong password"},
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        self.space_ids: list[str] = []

    def tearDown(self) -> None:
        for space_id in getattr(self, "space_ids", []):
            try:
                self.graph.run_cypher_for_space(
                    space_id,
                    "MATCH (n:STEP {attributive_label: $label}) DETACH DELETE n",
                    {"label": STARTER_SEQUENCE_NAME},
                )
            except Exception:
                pass

    def _create_space(self, name: str) -> str:
        created = self.client.post(
            "/api/spaces/create",
            json={"name": name},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        space_id = created.json()["id"]
        self.space_ids.append(space_id)
        return space_id

    def _welcome(self, space_id: str) -> dict:
        listed = self.client.get(f"/api/queries?space_id={space_id}")
        self.assertEqual(listed.status_code, 200, listed.text)
        sequences = [
            row
            for row in listed.json().get("queries") or []
            if row.get("kind") == "sequence" and row.get("name") == STARTER_SEQUENCE_NAME
        ]
        self.assertEqual(len(sequences), 1, listed.text)
        return sequences[0]

    def test_two_new_spaces_each_run_welcome(self) -> None:
        from server import sequence_service

        for name in ("Starter One", "Starter Two"):
            space_id = self._create_space(name)
            welcome = self._welcome(space_id)
            self.assertEqual(welcome.get("group_title"), STARTER_GROUP)
            self.assertIn("hello", str(welcome.get("description") or "").lower())
            result = sequence_service.run_sequence_once(
                space_id, str(welcome["id"]), owner_id="starter-test"
            )
            self.assertEqual(result.get("status"), "inactive", result)
            final = result.get("final_result") or {}
            rows = final.get("rows") or []
            self.assertTrue(rows, result)
            self.assertEqual(rows[0].get("message"), STARTER_MESSAGE)


if __name__ == "__main__":
    unittest.main()
