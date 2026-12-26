#!/usr/bin/env python3
"""Password recovery on a local instance: an instance admin resets a forgotten password.

The local product has no mail path, so recovery is an admin reset rather than a
self-service email. This test covers the HTTP contract of POST /api/principals/password.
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

from server import config, local_auth, migrations  # noqa: E402
from server.app import app  # noqa: E402


class PasswordRecoveryTest(unittest.TestCase):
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
                "PONA_FLOW_ALLOW_OPEN_SIGNUP": "1",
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
        self.client = TestClient(app, base_url=self.BASE)

    def _setup_admin(self) -> dict:
        r = self.client.post(
            "/api/auth/setup",
            json={"email": "admin@example.com", "password": "a strong password", "display_name": "Admin"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _signup_member(self) -> tuple[TestClient, dict]:
        member = TestClient(app, base_url=self.BASE)
        r = member.post(
            "/api/auth/signup",
            json={"email": "member@example.com", "password": "member password", "display_name": "Member"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        return member, r.json()

    def test_admin_resets_forgotten_password(self) -> None:
        admin = self._setup_admin()
        member, member_me = self._signup_member()
        self.assertEqual(member.get("/api/me").status_code, 200)

        r = self.client.post(
            "/api/principals/password",
            json={"principal_id": member_me["principal_id"], "new_password": "recovered password"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["principal_id"], member_me["principal_id"])

        # Old session is revoked; old password no longer works; new password does.
        self.assertEqual(member.get("/api/me").status_code, 401)
        anon = TestClient(app, base_url=self.BASE)
        bad = anon.post(
            "/api/auth/login",
            json={"email": "member@example.com", "password": "member password"},
        )
        self.assertEqual(bad.status_code, 401)
        good = anon.post(
            "/api/auth/login",
            json={"email": "member@example.com", "password": "recovered password"},
        )
        self.assertEqual(good.status_code, 200, good.text)
        self.assertEqual(good.json()["principal_id"], member_me["principal_id"])
        # Admin session is untouched.
        self.assertEqual(self.client.get("/api/me").json()["principal_id"], admin["principal_id"])

    def test_admin_can_reset_by_email(self) -> None:
        self._setup_admin()
        self._signup_member()
        r = self.client.post(
            "/api/principals/password",
            json={"email": "Member@example.com", "new_password": "another recovered pw"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        anon = TestClient(app, base_url=self.BASE)
        login = anon.post(
            "/api/auth/login",
            json={"email": "member@example.com", "password": "another recovered pw"},
        )
        self.assertEqual(login.status_code, 200, login.text)

    def test_ordinary_user_cannot_reset_passwords(self) -> None:
        self._setup_admin()
        member, member_me = self._signup_member()
        r = member.post(
            "/api/principals/password",
            json={"principal_id": member_me["principal_id"], "new_password": "hijacked password"},
        )
        self.assertEqual(r.status_code, 403)
        still = TestClient(app, base_url=self.BASE).post(
            "/api/auth/login",
            json={"email": "member@example.com", "password": "member password"},
        )
        self.assertEqual(still.status_code, 200, still.text)

    def test_unauthenticated_reset_is_rejected(self) -> None:
        self._setup_admin()
        _, member_me = self._signup_member()
        anon = TestClient(app, base_url=self.BASE)
        r = anon.post(
            "/api/principals/password",
            json={"principal_id": member_me["principal_id"], "new_password": "hijacked password"},
        )
        self.assertEqual(r.status_code, 401)

    def test_short_password_and_unknown_account_are_refused(self) -> None:
        self._setup_admin()
        _, member_me = self._signup_member()
        short = self.client.post(
            "/api/principals/password",
            json={"principal_id": member_me["principal_id"], "new_password": "short"},
        )
        self.assertEqual(short.status_code, 400)
        missing = self.client.post(
            "/api/principals/password",
            json={"email": "nobody@example.com", "new_password": "a strong password"},
        )
        self.assertEqual(missing.status_code, 404)
        unknown_id = self.client.post(
            "/api/principals/password",
            json={"principal_id": "no-such-user", "new_password": "a strong password"},
        )
        self.assertEqual(unknown_id.status_code, 404)

    def test_admin_resetting_own_password_stays_signed_in(self) -> None:
        admin = self._setup_admin()
        r = self.client.post(
            "/api/principals/password",
            json={"principal_id": admin["principal_id"], "new_password": "admin recovered pw"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.client.get("/api/me").status_code, 200)
        self.client.post("/api/auth/logout")
        login = self.client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "admin recovered pw"},
        )
        self.assertEqual(login.status_code, 200, login.text)

    def test_clerk_mode_hides_admin_reset(self) -> None:
        self._setup_admin()
        with patch.dict(os.environ, {"PONA_FLOW_AUTH_MODE": "clerk"}):
            r = self.client.post(
                "/api/principals/password",
                json={"email": "admin@example.com", "new_password": "a strong password"},
            )
            # Clerk mode authenticates with a JWT, so a local cookie is not a session.
            self.assertIn(r.status_code, (401, 404))


if __name__ == "__main__":
    unittest.main()
