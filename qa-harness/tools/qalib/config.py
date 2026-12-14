"""Paths, endpoints and local-only guards shared by every harness tool."""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

TOOLS_DIR = Path(__file__).resolve().parents[1]
HARNESS_DIR = TOOLS_DIR.parent
REPO_ROOT = HARNESS_DIR.parent
STATE_DIR = HARNESS_DIR / ".state"
ARTIFACTS_DIR = HARNESS_DIR / "artifacts"
SCENARIOS_DIR = HARNESS_DIR / "scenarios"

API_BASE = (os.environ.get("QA_API_BASE") or "http://127.0.0.1:8765").rstrip("/")
UI_BASE = (os.environ.get("QA_UI_BASE") or "http://127.0.0.1:5273").rstrip("/")

ADMIN_EMAIL = os.environ.get("QA_ADMIN_EMAIL") or "qa-admin@pona-flow.test"
ADMIN_NAME = "QA Admin"


def is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def assert_local(url: str, what: str) -> None:
    """The harness creates accounts, wipes data and floods the runtime. Local targets only."""
    if not is_loopback_url(url):
        raise RuntimeError(
            f"refusing to use {what} at a non-loopback address. The QA harness only "
            "runs against the stack on this machine."
        )


assert_local(API_BASE, "the Pona Flow API")
assert_local(UI_BASE, "the Pona Flow UI")


def repo_env() -> dict[str, str]:
    """KEY=VALUE pairs from the repo root .env (the file the engine itself reads)."""
    values: dict[str, str] = {}
    path = REPO_ROOT / ".env"
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def neo4j_settings() -> dict[str, str]:
    env = repo_env()
    uri = os.environ.get("NEO4J_URI") or env.get("NEO4J_URI") or "bolt://127.0.0.1:7687"
    assert_local(uri, "Neo4j")
    return {
        "uri": uri,
        "user": os.environ.get("NEO4J_USER") or env.get("NEO4J_USER") or "neo4j",
        "password": os.environ.get("NEO4J_PASSWORD") or env.get("NEO4J_PASSWORD") or "",
    }


# ---------------------------------------------------------------------------
# Local state (never committed): the QA admin account for this machine's instance
# ---------------------------------------------------------------------------


def _state_file(name: str) -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR / name


def load_state(name: str) -> dict[str, Any]:
    path = _state_file(name)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_state(name: str, data: dict[str, Any]) -> None:
    path = _state_file(name)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def admin_credentials(create: bool = True) -> dict[str, str]:
    """Email and password of the QA instance admin, minting a password on first use.

    The password is random per machine and lives in ``qa-harness/.state/admin.json``
    (git-ignored). ``QA_ADMIN_PASSWORD`` overrides it.
    """
    state = load_state("admin.json")
    override = os.environ.get("QA_ADMIN_PASSWORD")
    if override:
        return {"email": ADMIN_EMAIL, "password": override, "display_name": ADMIN_NAME}
    if state.get("email") and state.get("password"):
        return {
            "email": str(state["email"]),
            "password": str(state["password"]),
            "display_name": str(state.get("display_name") or ADMIN_NAME),
        }
    if not create:
        return {}
    creds = {
        "email": ADMIN_EMAIL,
        "password": "Qa-" + secrets.token_urlsafe(18),
        "display_name": ADMIN_NAME,
    }
    save_state("admin.json", creds)
    return creds
