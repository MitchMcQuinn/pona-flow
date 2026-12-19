#!/usr/bin/env python3
"""Local engine for the type-definition tool regression.

Starts the API on loopback against a throwaway SQLite catalog and the local
Neo4j. The authoring client drives create_operation over HTTP. This process
then reads tools/list and runs the record tool.

Protocol on stdout, one JSON object per line:
  {"skip": true}                         local Neo4j did not answer
  {"ready": true, "base", "space_id", "authorization"}
  {"tools", "status", "message", "parameters", "record_count"}

Stdin is one JSON command per line: {"cmd": "run", ...} then {"cmd": "done"}.
The ready line carries a throwaway session token. Callers must not log it,
and this process does not write it anywhere else.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT / "Engine"))


def _emit(payload: dict) -> None:
    print(json.dumps(payload), flush=True)


def _neo4j_ready() -> bool:
    from server import config

    config.load_env_files()
    uri = (os.environ.get("NEO4J_URI") or "").strip()
    password = os.environ.get("NEO4J_PASSWORD") or ""
    if not uri or not password:
        return False
    try:
        from neo4j import GraphDatabase

        from server.graph import direct_bolt_uri
    except Exception:
        return False
    user = (os.environ.get("NEO4J_USER") or "neo4j").strip() or "neo4j"
    try:
        driver = GraphDatabase.driver(
            direct_bolt_uri(uri), auth=(user, password), connection_timeout=3
        )
        try:
            driver.verify_connectivity()
        finally:
            driver.close()
        return True
    except Exception:
        return False


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _request(base: str, path: str, body: dict | None, token: str) -> tuple[int, dict, str]:
    data = None if body is None else json.dumps(body).encode()
    headers = {"Origin": base, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{base}{path}", data=data, headers=headers, method="POST" if body is not None else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode()
            cookie = response.headers.get("Set-Cookie") or ""
            return response.status, json.loads(raw or "{}"), cookie
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise RuntimeError(f"{path} failed: {exc.code} {detail}") from None


def _session_token(cookie: str) -> str:
    for part in cookie.split(";"):
        item = part.strip()
        if item.startswith("pona_session="):
            return item.split("=", 1)[1]
    return ""


def main() -> int:
    if not _neo4j_ready():
        _emit({"skip": True})
        return 0

    from server import config

    tmp = tempfile.TemporaryDirectory()
    db_path = Path(tmp.name) / "catalog.db"
    # Override after .env load. setdefault inside load_env_files will not put
    # the checkout database back, and auth bypass stays off.
    os.environ["SQLITE_DATABASE_PATH"] = str(db_path)
    os.environ["PONA_FLOW_CATALOG_SQLITE_KEY"] = "SQLITE_DATABASE_PATH"
    os.environ["PONA_FLOW_DATA_DIR"] = tmp.name
    os.environ["PONA_FLOW_HOST"] = "127.0.0.1"
    os.environ["PONA_FLOW_AUTH_MODE"] = "local"
    os.environ["PONA_FLOW_DISABLE_AUTH"] = ""
    os.environ["DEV_DB_EDITOR_TOKEN"] = ""
    os.environ["PONA_FLOW_ALLOW_OPEN_SIGNUP"] = ""
    os.environ["SUPERADMIN_EMAIL"] = ""
    os.environ["SUPERADMIN_CLERK_ID"] = ""
    catalog_path = patch.object(config, "catalog_sqlite_path", return_value=db_path)
    catalog_path.start()

    space_id = ""
    graph = None
    server = None
    thread = None
    try:
        import uvicorn

        from server import auth, catalog, graph, local_auth, mcp_gateway, migrations, sequence_service
        from server.app import app

        catalog._ensured_catalog_paths.discard(str(db_path))
        migrations.run_startup_migrations()
        local_auth.reset_login_throttle()

        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        ready = False
        for _ in range(50):
            try:
                urllib.request.urlopen(f"{base}/healthz", timeout=0.5).close()
                ready = True
                break
            except Exception:
                time.sleep(0.1)
        if not ready:
            raise RuntimeError("local API did not start")

        _status, _body, cookie = _request(
            base,
            "/api/auth/setup",
            {"email": "admin@example.com", "password": "a strong password"},
            "",
        )
        token = _session_token(cookie)
        if not token:
            raise RuntimeError("setup did not return a session")
        _status, created, _cookie = _request(
            base,
            "/api/spaces/create",
            {"name": "Type definition tools"},
            token,
        )
        space_id = str(created.get("id") or "")
        if not space_id:
            raise RuntimeError("space id missing")

        _emit(
            {
                "ready": True,
                "base": base,
                "space_id": space_id,
                "authorization": f"Bearer {token}",
            }
        )

        principal = auth.Principal(
            user_id="live-owner",
            clerk_user_id="live-owner",
            email="admin@example.com",
            is_instance_admin=True,
            is_superadmin=True,
        )
        for line in sys.stdin:
            command = json.loads(line)
            cmd = command.get("cmd")
            if cmd == "done":
                break
            if cmd != "run":
                continue
            tools = []
            for tool in mcp_gateway._build_tools(space_id, principal):
                properties = (tool.inputSchema or {}).get("properties") or {}
                tools.append(
                    {
                        "name": tool.name,
                        "title": tool.title,
                        "inputs": sorted(
                            key for key in properties if key != mcp_gateway.STATE_ID_ARG
                        ),
                    }
                )
            add_title = str(command.get("add_title") or "")
            add = next((tool for tool in tools if tool["title"] == add_title), None)
            ran: dict = {}
            count = 0
            if add is not None:
                ran = sequence_service.run_sequence_once(
                    space_id,
                    add["name"],
                    {"sku": command.get("sku"), "name": command.get("record_name")},
                    owner_id="live-owner",
                    trigger="mcp",
                )
                counted = graph.run_cypher_for_space(
                    space_id,
                    "MATCH (n:INSTANCE {attributive_label: $label, sku: $sku}) "
                    "RETURN count(n) AS n",
                    {"label": command.get("label"), "sku": command.get("sku")},
                )
                records = counted.get("records") or []
                if records:
                    count = int(records[0].get("n") or 0)
            _emit(
                {
                    "tools": tools,
                    "status": ran.get("status"),
                    "message": ran.get("message"),
                    "parameters": ran.get("parameters"),
                    "record_count": count,
                }
            )
        return 0
    except Exception as exc:
        _emit({"error": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)
        if space_id and graph is not None:
            try:
                graph.run_cypher_for_space(space_id, "MATCH (n) DETACH DELETE n")
            except Exception:
                pass
        catalog_path.stop()
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
