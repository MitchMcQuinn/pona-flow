#!/usr/bin/env python3
"""An invite with no role stores the space's default role.

The Users panel posts role_id null for the choice labeled "default role".
That used to save a membership with no role, so the person signed in to an
empty space and could run nothing. A blank role now stores the space's
is_default role (Member on a normal space). An explicit role id is left as
sent. A space with no default role is refused and no membership is saved.

No Neo4j. Sequence discovery is checked with the runnable list stubbed, and
the run gate is the same check the run route uses.

Run from the repo root: ``.venv/bin/python tests/invite-default-role.py``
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

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import auth, config, local_auth, migrations, rbac  # noqa: E402
from server.app import app  # noqa: E402
from server.routes import webhooks  # noqa: E402

SEQUENCE = {"id": "SEQ_PUBLISH", "name": "Publish"}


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


def _member_rows(db_path: Path, space_id: str, email: str) -> list:
    conn = config.connect_sqlite(db_path)
    rows = conn.execute(
        "SELECT role_id, status FROM space_members "
        "WHERE space_id = ? AND lower(invited_email) = lower(?)",
        (space_id, email),
    ).fetchall()
    conn.close()
    return rows


class InviteDefaultRoleTest(unittest.TestCase):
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
        self.assertEqual(setup.status_code, 200, setup.text)
        _insert_space(self.db_path, "ACME")
        self.roles = rbac.seed_default_roles("ACME")

    def _signup(self, email: str) -> TestClient:
        client = TestClient(app, base_url=self.BASE)
        response = client.post(
            "/api/auth/signup",
            json={"email": email, "password": "a strong password"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        client.principal_id = response.json()["principal_id"]  # type: ignore[attr-defined]
        return client

    def _invite(self, email: str, body_extra: dict | None = None) -> object:
        body: dict = {"space_id": "ACME", "email": email}
        if body_extra:
            body.update(body_extra)
        return self.admin.post("/api/space/members/invite", json=body)

    def test_null_role_attaches_member_and_can_run(self) -> None:
        # The Users panel sends role_id null for the "default role" choice.
        invited = self._invite("colleague@example.com", {"role_id": None})
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["role_id"], self.roles["Member"])
        self.assertEqual(invited.json()["status"], "pending")

        colleague = self._signup("colleague@example.com")
        members = self.admin.get("/api/space/members?space_id=ACME")
        self.assertEqual(members.status_code, 200, members.text)
        row = next(
            m
            for m in members.json()["members"]
            if (m.get("email") or "").lower() == "colleague@example.com"
        )
        self.assertEqual(row["role_id"], self.roles["Member"])
        self.assertEqual(row["role_name"], "Member")

        perms = colleague.get("/api/space/permissions?space_id=ACME")
        self.assertEqual(perms.status_code, 200, perms.text)
        effective = perms.json()["permissions"]
        self.assertEqual(effective, rbac.normalize_permissions(rbac.member_permissions()))
        self.assertFalse(effective["manage_space"])

        with patch.object(
            webhooks.sequence_service,
            "list_runnable_sequences",
            return_value=[SEQUENCE],
        ):
            listed = colleague.get("/api/spaces/ACME/sequences")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([s["id"] for s in listed.json()["sequences"]], ["SEQ_PUBLISH"])

        principal = auth.principal_from_user_id(colleague.principal_id)
        assert principal is not None
        auth.require_sequence_run(principal, "ACME", "SEQ_PUBLISH")

    def test_omitted_role_is_the_same_default(self) -> None:
        invited = self._invite("other@example.com")
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["role_id"], self.roles["Member"])

    def test_explicit_role_is_unchanged(self) -> None:
        reviewer = rbac.upsert_role(
            "ACME",
            "Reviewer",
            {"flows": ["read:STEP"], "sequences": {"all": False, "ids": []}, "manage_space": False},
        )
        invited = self._invite("reviewer@example.com", {"role_id": reviewer["id"]})
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["role_id"], reviewer["id"])
        self.assertNotEqual(invited.json()["role_id"], self.roles["Member"])

        colleague = self._signup("reviewer@example.com")
        perms = colleague.get("/api/space/permissions?space_id=ACME")
        self.assertEqual(perms.status_code, 200, perms.text)
        self.assertFalse(perms.json()["permissions"]["sequences"]["all"])

        with patch.object(
            webhooks.sequence_service,
            "list_runnable_sequences",
            return_value=[SEQUENCE],
        ):
            listed = colleague.get("/api/spaces/ACME/sequences")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()["sequences"], [])

        principal = auth.principal_from_user_id(colleague.principal_id)
        assert principal is not None
        with self.assertRaises(HTTPException) as raised:
            auth.require_sequence_run(principal, "ACME", "SEQ_PUBLISH")
        self.assertEqual(raised.exception.status_code, 403)

    def test_existing_account_gets_the_default_role_immediately(self) -> None:
        local_auth.create_local_user("already@example.com", "a strong password")
        invited = self._invite("already@example.com", {"role_id": None})
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["status"], "active")
        self.assertEqual(invited.json()["role_id"], self.roles["Member"])
        rows = _member_rows(self.db_path, "ACME", "already@example.com")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["role_id"], self.roles["Member"])
        self.assertEqual(rows[0]["status"], "active")

    def test_blank_role_uses_the_default(self) -> None:
        invited = self._invite("blank@example.com", {"role_id": "  "})
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["role_id"], self.roles["Member"])

    def test_no_default_role_refuses_and_saves_nothing(self) -> None:
        _insert_space(self.db_path, "BARE")
        rbac.seed_default_roles("BARE")
        conn = config.connect_sqlite(self.db_path)
        conn.execute("UPDATE space_roles SET is_default = 0 WHERE space_id = 'BARE'")
        conn.commit()
        conn.close()

        invited = self.admin.post(
            "/api/space/members/invite",
            json={"space_id": "BARE", "email": "nobody@example.com", "role_id": None},
        )
        self.assertEqual(invited.status_code, 400, invited.text)
        self.assertIn("no default role", invited.json()["error"].lower())
        self.assertEqual(_member_rows(self.db_path, "BARE", "nobody@example.com"), [])

        # An explicit role on that space is still stored.
        bare_roles = {r["name"]: r["id"] for r in rbac.list_roles("BARE")}
        invited = self.admin.post(
            "/api/space/members/invite",
            json={
                "space_id": "BARE",
                "email": "named@example.com",
                "role_id": bare_roles["Admin"],
            },
        )
        self.assertEqual(invited.status_code, 200, invited.text)
        self.assertEqual(invited.json()["role_id"], bare_roles["Admin"])

    def test_unknown_explicit_role_does_not_fall_back_to_the_default(self) -> None:
        invited = self._invite("stranger@example.com", {"role_id": "ID_not_a_role"})
        self.assertEqual(invited.status_code, 400, invited.text)
        self.assertEqual(_member_rows(self.db_path, "ACME", "stranger@example.com"), [])

    def test_duplicate_invite_is_unchanged(self) -> None:
        first = self._invite("twice@example.com", {"role_id": None})
        self.assertEqual(first.status_code, 200, first.text)
        again = self._invite("twice@example.com", {"role_id": self.roles["Admin"]})
        self.assertEqual(again.status_code, 400, again.text)
        self.assertIn("already", again.json()["error"].lower())
        rows = _member_rows(self.db_path, "ACME", "twice@example.com")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["role_id"], self.roles["Member"])


if __name__ == "__main__":
    unittest.main()
