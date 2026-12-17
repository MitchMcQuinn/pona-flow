#!/usr/bin/env python3
"""Agent keys on the authoring routes (DEF-harness-003).

The authoring MCP sends ``X-Pona-Flow-Key``. Those routes must accept that key
for the caller's space and still enforce the key's role:

- a stock Member key can list and describe its own space;
- a key whose role includes ``create:STEP`` can save a package there;
- a key without that flow is refused with 403, not "Not signed in.";
- a key cannot see or write another space;
- minting keys and creating spaces stay on a human session.

No Neo4j. The catalog is a throwaway SQLite file.

Run from the repo root: ``python tests/authoring-agent-key.py``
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

from fastapi.testclient import TestClient  # noqa: E402

from server import config, local_auth, migrations, rbac  # noqa: E402
from server.app import app  # noqa: E402


class AuthoringAgentKeyTest(unittest.TestCase):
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
                "PONA_FLOW_ALLOW_OPEN_SIGNUP": "",
                "SUPERADMIN_EMAIL": "",
                "SUPERADMIN_CLERK_ID": "",
                # Connections reads these names and does not open a driver.
                "NEO4J_URI": "bolt://127.0.0.1:7687",
                "NEO4J_USER": "neo4j",
                "NEO4J_PASSWORD": "local-test",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        catalog = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog.start()
        self.addCleanup(catalog.stop)
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()
        self.admin = TestClient(app, base_url=self.BASE)
        setup = self.admin.post(
            "/api/auth/setup",
            json={
                "email": "admin@example.com",
                "password": "a strong password",
                "display_name": "Admin",
            },
        )
        self.assertEqual(setup.status_code, 200, setup.json().get("error"))
        self.alpha = self._create_space("Alpha")
        self.beta = self._create_space("Beta")
        self.author_role = self._create_role(
            self.alpha,
            "Author",
            {
                "flows": list(rbac.ALL_FLOWS),
                "sequences": {"all": True, "ids": []},
                "manage_space": False,
            },
        )
        self.writer_role = self._create_role(
            self.alpha,
            "Writer",
            {
                "flows": ["create:STEP"],
                "sequences": {"all": False, "ids": []},
                "manage_space": False,
            },
        )
        self.stock_token, self.stock_id = self._mint(self.alpha, "qa-authoring-stock")
        self.author_token, _author_id = self._mint(
            self.alpha, "qa-authoring", role_id=self.author_role
        )
        self.writer_token, _writer_id = self._mint(
            self.alpha, "qa-writer", role_id=self.writer_role
        )
        self.other_token, _other_id = self._mint(self.beta, "qa-other-space")

    def _create_space(self, name: str) -> str:
        response = self.admin.post("/api/spaces/create", json={"name": name})
        self.assertEqual(response.status_code, 200, response.json().get("error"))
        return str(response.json()["id"])

    def _create_role(self, space_id: str, name: str, permissions: dict) -> str:
        response = self.admin.post(
            "/api/space/roles/upsert",
            json={"space_id": space_id, "name": name, "permissions": permissions},
        )
        self.assertEqual(response.status_code, 200, response.json().get("error"))
        return str(response.json()["id"])

    def _mint(self, space_id: str, name: str, role_id: str | None = None) -> tuple[str, str]:
        body: dict = {"name": name}
        if role_id:
            body["role_id"] = role_id
        response = self.admin.post(f"/api/spaces/{space_id}/agent-keys", json=body)
        self.assertEqual(response.status_code, 200, response.json().get("error"))
        payload = response.json()
        token = str(payload.get("token") or "")
        self.assertTrue(token.startswith("stg_"))
        return token, str(payload["id"])

    def _agent(self, token: str, *, bearer: bool = False) -> TestClient:
        client = TestClient(app, base_url=self.BASE)
        if bearer:
            client.headers["Authorization"] = f"Bearer {token}"
        else:
            client.headers["X-Pona-Flow-Key"] = token
        return client

    def _error(self, response) -> str:
        body = response.json()
        return str(body.get("error") or "")

    def test_stock_key_lists_and_describes_only_its_space(self) -> None:
        anonymous = TestClient(app, base_url=self.BASE)
        missing = anonymous.get("/api/spaces")
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(self._error(missing), "Not signed in.")

        stock = self._agent(self.stock_token)
        listed = stock.get("/api/spaces")
        self.assertEqual(listed.status_code, 200, self._error(listed))
        ids = [row["id"] for row in listed.json()["spaces"]]
        self.assertEqual(ids, [self.alpha])

        for path in ("/api/space/connections", "/api/space/labels", "/api/space/groups"):
            own = stock.get(path, params={"space_id": self.alpha})
            self.assertEqual(own.status_code, 200, f"{path} {self._error(own)}")
            self.assertEqual(own.json()["space_id"], self.alpha)
            other = stock.get(path, params={"space_id": self.beta})
            self.assertEqual(other.status_code, 403, path)
            self.assertIn("do not have access", self._error(other))

        bearer = self._agent(self.stock_token, bearer=True)
        via_bearer = bearer.get("/api/spaces")
        self.assertEqual(via_bearer.status_code, 200, self._error(via_bearer))
        self.assertEqual([row["id"] for row in via_bearer.json()["spaces"]], [self.alpha])

    def test_stock_key_is_refused_when_it_tries_to_author(self) -> None:
        stock = self._agent(self.stock_token)
        minted = stock.get("/api/generate-id")
        self.assertEqual(minted.status_code, 200, self._error(minted))
        package_id = minted.json()["id"]

        # The flow check runs before the package is executed, so a bad cypher
        # array still answers 403 rather than reaching Neo4j.
        refused = stock.post(
            "/api/queries/upsert",
            json={
                "id": package_id,
                "name": "Create customer",
                "space_id": self.alpha,
                "kind": "operation",
                "operation": "create",
                "cypher": [],
                "sqlite": [],
                "parameters": [],
            },
        )
        self.assertEqual(refused.status_code, 403)
        self.assertIn("create STEP", self._error(refused))

        execute = stock.post(
            "/api/execute-create",
            json={"space_id": self.alpha, "node_label": "STEP", "cypher": "not-an-array", "sqlite": []},
        )
        self.assertEqual(execute.status_code, 403)
        self.assertIn("create STEP", self._error(execute))

        graph = stock.get(
            "/api/graph/nodes-by-label",
            params={"space_id": self.alpha},
        )
        self.assertEqual(graph.status_code, 400)
        self.assertNotEqual(self._error(graph), "Not signed in.")
        other_graph = stock.get(
            "/api/graph/nodes-by-label",
            params={"space_id": self.beta, "node_label": "STEP"},
        )
        self.assertEqual(other_graph.status_code, 403)

    def test_authoring_key_saves_a_package_in_its_space(self) -> None:
        author = self._agent(self.author_token)
        package_id = author.get("/api/generate-id").json()["id"]
        saved = author.post(
            "/api/queries/upsert",
            json={
                "id": package_id,
                "name": "Create customer",
                "space_id": self.alpha,
                "kind": "operation",
                "operation": "create",
                "runtime_enabled": True,
                "author_selectable": True,
                "cypher": [],
                "sqlite": [],
                "parameters": [],
            },
        )
        self.assertEqual(saved.status_code, 200, self._error(saved))
        self.assertEqual(saved.json()["id"], package_id)

        loaded = author.get(f"/api/queries/{package_id}", params={"space_id": self.alpha})
        self.assertEqual(loaded.status_code, 200, self._error(loaded))
        self.assertEqual(loaded.json()["name"], "Create customer")

        listed = author.get("/api/queries", params={"space_id": self.alpha})
        self.assertEqual(listed.status_code, 200, self._error(listed))
        self.assertIn(package_id, [row["id"] for row in listed.json()["queries"]])

        other_space = author.post(
            "/api/queries/upsert",
            json={
                "id": package_id + "_other",
                "name": "Elsewhere",
                "space_id": self.beta,
                "kind": "operation",
                "operation": "create",
                "cypher": [],
                "sqlite": [],
                "parameters": [],
            },
        )
        self.assertEqual(other_space.status_code, 403)
        self.assertIn("do not have access", self._error(other_space))

        intruder = self._agent(self.other_token)
        hidden = intruder.get(f"/api/queries/{package_id}", params={"space_id": self.alpha})
        self.assertEqual(hidden.status_code, 403)
        preview = author.post(
            "/api/sequence/preview-parameters",
            json={"space_id": self.alpha},
        )
        self.assertEqual(preview.status_code, 400)
        self.assertNotEqual(self._error(preview), "Not signed in.")

        # Passed the create:STEP check; the bad array is refused before any graph write.
        execute = author.post(
            "/api/execute-create",
            json={"space_id": self.alpha, "node_label": "SCHEMA", "cypher": "not-an-array", "sqlite": []},
        )
        self.assertEqual(execute.status_code, 400)
        self.assertIn("arrays", self._error(execute))

    def test_create_step_alone_can_save_and_cannot_read_step_inputs(self) -> None:
        writer = self._agent(self.writer_token)
        listed = writer.get("/api/spaces")
        self.assertEqual(listed.status_code, 200, self._error(listed))
        self.assertEqual([row["id"] for row in listed.json()["spaces"]], [self.alpha])

        package_id = writer.get("/api/generate-id").json()["id"]
        saved = writer.post(
            "/api/queries/upsert",
            json={
                "id": package_id,
                "name": "Writer package",
                "space_id": self.alpha,
                "kind": "operation",
                "operation": "read",
                "cypher": [],
                "sqlite": [],
                "parameters": [],
            },
        )
        self.assertEqual(saved.status_code, 200, self._error(saved))

        preview = writer.post(
            "/api/sequence/preview-parameters",
            json={"space_id": self.alpha, "entry_step": "ENTRY"},
        )
        self.assertEqual(preview.status_code, 403)
        self.assertIn("read STEP", self._error(preview))

        delete_preview = writer.post(
            "/api/step/delete/preview",
            json={"space_id": self.alpha, "attributive_label": "ENTRY"},
        )
        self.assertEqual(delete_preview.status_code, 403)
        self.assertIn("delete STEP", self._error(delete_preview))

    def test_revoked_key_and_session_only_routes(self) -> None:
        stock = self._agent(self.stock_token)
        revoked = self.admin.delete(f"/api/spaces/{self.alpha}/agent-keys/{self.stock_id}")
        self.assertEqual(revoked.status_code, 200, self._error(revoked))
        after = stock.get("/api/spaces")
        self.assertEqual(after.status_code, 401)
        self.assertEqual(self._error(after), "Invalid or revoked agent key.")

        author = self._agent(self.author_token)
        me = author.get("/api/me")
        self.assertEqual(me.status_code, 401)
        self.assertEqual(self._error(me), "Not signed in.")
        created = author.post("/api/spaces/create", json={"name": "Gamma"})
        self.assertEqual(created.status_code, 401)
        minted = author.post(
            f"/api/spaces/{self.alpha}/agent-keys",
            json={"name": "should-not-mint"},
        )
        self.assertEqual(minted.status_code, 401)
        self.assertEqual(self._error(minted), "Not signed in.")

        human = self.admin.get("/api/spaces")
        self.assertEqual(human.status_code, 200, self._error(human))
        human_ids = {row["id"] for row in human.json()["spaces"]}
        self.assertIn(self.alpha, human_ids)
        self.assertIn(self.beta, human_ids)


if __name__ == "__main__":
    unittest.main()
