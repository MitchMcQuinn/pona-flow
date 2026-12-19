#!/usr/bin/env python3
"""Printed MCP URL answers tools/list (DEF-harness-006).

The app and the docs print ``/api/spaces/{id}/mcp`` with no trailing slash.
A POST of JSON-RPC ``tools/list`` to that URL must return the tool list.
The trailing-slash path must keep working. Redirects are not followed, the
same way curl without ``-L`` calls the printed URL.

Local SQLite catalog. Local Neo4j is used when it answers so a new space
can install its starter sequence; the tool list is still returned when the
graph is down.

Run from the repo root: ``python tests/mcp-printed-url.py``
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

from server import config, local_auth, mcp_gateway, migrations  # noqa: E402
from server.app import app  # noqa: E402

TOOLS_LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class PrintedMcpUrlTest(unittest.TestCase):
    BASE = "http://127.0.0.1"

    def setUp(self) -> None:
        if not mcp_gateway.MCP_AVAILABLE:
            self.skipTest("mcp SDK is not installed")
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
        catalog = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog.start()
        self.addCleanup(catalog.stop)
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()
        # Lifespan starts the Streamable HTTP session manager. Redirects stay
        # off so a 307 cannot hide behind a followed Location.
        self.admin = TestClient(
            app, base_url=self.BASE, follow_redirects=False
        )
        self.admin.__enter__()
        self.addCleanup(self.admin.__exit__, None, None, None)
        setup = self.admin.post(
            "/api/auth/setup",
            json={
                "email": "admin@example.com",
                "password": "a strong password",
                "display_name": "Admin",
            },
        )
        self.assertEqual(setup.status_code, 200, setup.text)
        created = self.admin.post(
            "/api/spaces/create",
            json={"name": "Printed Mcp"},
            headers={"Origin": self.BASE},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.space_id = str(created.json()["id"])
        minted = self.admin.post(
            f"/api/spaces/{self.space_id}/agent-keys",
            json={"name": "qa-printed-url"},
        )
        self.assertEqual(minted.status_code, 200, minted.text)
        token = str(minted.json().get("token") or "")
        self.assertTrue(token.startswith("stg_"))
        self._agent_headers = {**MCP_HEADERS, "X-Pona-Flow-Key": token}

    def tearDown(self) -> None:
        space_id = getattr(self, "space_id", "")
        if not space_id:
            return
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

    def _tools_list(self, path: str):
        return self.admin.post(
            path,
            json=TOOLS_LIST,
            headers=self._agent_headers,
            follow_redirects=False,
        )

    def _assert_tool_list(self, response, path: str) -> None:
        self.assertNotEqual(
            response.status_code,
            307,
            f"{path} redirected to {response.headers.get('location')!r}",
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload.get("jsonrpc"), "2.0")
        self.assertEqual(payload.get("id"), 1)
        result = payload.get("result") or {}
        self.assertIsInstance(result.get("tools"), list, payload)

    def test_printed_url_and_trailing_slash_return_the_tool_list(self) -> None:
        # One process can start the Streamable HTTP session manager only once.
        printed = f"/api/spaces/{self.space_id}/mcp"
        slash = f"/api/spaces/{self.space_id}/mcp/"
        self._assert_tool_list(self._tools_list(printed), printed)
        self._assert_tool_list(self._tools_list(slash), slash)


if __name__ == "__main__":
    unittest.main()
