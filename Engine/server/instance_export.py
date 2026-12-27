"""Instance-admin download of the catalog, space SQLite files, and the local graph."""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def neo4j_is_local(uri: str) -> bool:
    text = (uri or "").strip()
    if not text:
        return False
    parsed = urlparse(text)
    host = (parsed.hostname or "").strip().lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def build_export(
    catalog_path: Path,
    neo4j_uri: str,
    neo4j_data: Path | None = None,
    *,
    space_sqlite_paths: dict[str, Path] | None = None,
) -> bytes:
    """Tar of the catalog, per-space SQLite files, and the graph when Bolt is local.

    Graph inclusion order:
    1. ``neo4j-admin database dump`` when it succeeds
    2. On-disk store copy when a data directory is present
    3. Live Bolt export of every node and relationship as JSON lines
    """
    if not neo4j_is_local(neo4j_uri):
        raise ValueError("This instance uses a remote Neo4j. Export the graph from the Aura console.")
    buffer = io.BytesIO()
    notes: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        catalog_copy = root / "data.db"
        _backup_sqlite(catalog_path, catalog_copy)

        spaces_dir = root / "spaces"
        spaces_dir.mkdir()
        for space_id, sqlite_path in (space_sqlite_paths or {}).items():
            if not sqlite_path.is_file():
                notes.append(f"Space {space_id}: SQLite file was missing ({sqlite_path}).")
                continue
            dest = spaces_dir / f"{_safe_name(space_id)}.sqlite"
            _backup_sqlite(sqlite_path, dest)

        dump_note, dump_ok = _try_dump(root)
        notes.append(dump_note.strip())
        store_copied = False
        if not dump_ok:
            store_src = _resolve_store_dir(neo4j_data)
            if store_src is not None:
                store_dest = root / "neo4j-store"
                shutil.copytree(store_src, store_dest, dirs_exist_ok=True)
                store_copied = True
                notes.append(
                    f"Copied the on-disk Neo4j store from {store_src} into neo4j-store/."
                )
            else:
                bolt_note, bolt_ok = _try_bolt_export(root, neo4j_uri)
                notes.append(bolt_note.strip())
                if not bolt_ok:
                    notes.append(
                        "No graph dump, store copy, or live Bolt export could be included. "
                        "The catalog is still in this archive."
                    )

        readme = root / "README.txt"
        readme.write_text(
            "\n".join(
                [
                    "pona flow instance export",
                    "",
                    "catalog/data.db — spaces, members, accounts, queries, and run state",
                    "spaces/*.sqlite — nested entity payloads for each space (when present)",
                    "neo4j/neo4j.dump — Neo4j Community dump (when neo4j-admin succeeded)",
                    "neo4j-store/ — on-disk store copy (when dump was unavailable)",
                    "graph/nodes.jsonl and graph/relationships.jsonl — live Bolt export",
                    "",
                    *notes,
                    "",
                ]
            ),
            encoding="utf-8",
        )

        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            archive.add(catalog_copy, arcname="catalog/data.db")
            for path in sorted(spaces_dir.glob("*.sqlite")):
                archive.add(path, arcname=f"spaces/{path.name}")
            dump = root / "neo4j.dump"
            if dump.is_file():
                archive.add(dump, arcname="neo4j/neo4j.dump")
            store = root / "neo4j-store"
            if store_copied and store.is_dir():
                archive.add(store, arcname="neo4j-store")
            graph_dir = root / "graph"
            if graph_dir.is_dir():
                for path in sorted(graph_dir.iterdir()):
                    if path.is_file():
                        archive.add(path, arcname=f"graph/{path.name}")
            archive.add(readme, arcname="README.txt")
    return buffer.getvalue()


def space_sqlite_map(catalog_path: Path) -> dict[str, Path]:
    """Map space id → resolved SQLite path from the catalog.

    Paths that resolve to the catalog itself are skipped; that file is already
    exported as ``catalog/data.db``.
    """
    from . import config, spaces

    if not catalog_path.is_file():
        return {}
    catalog_resolved = catalog_path.resolve()
    out: dict[str, Path] = {}
    for row in spaces.fetch_spaces():
        space_id = str(row.get("id") or "").strip()
        if not space_id:
            continue
        key = str(row.get("sqlite_database_path_key") or "").strip()
        try:
            path = Path(
                config.sqlite_path_for_env_key(
                    key, fallback_key=spaces.DEFAULT_SQLITE_DATABASE_PATH_KEY
                )
            )
        except Exception:
            continue
        try:
            if path.resolve() == catalog_resolved:
                continue
        except OSError:
            pass
        out[space_id] = path
    return out


def _safe_name(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value.strip())
    return cleaned or "space"


def _backup_sqlite(source: Path, dest: Path) -> None:
    if not source.is_file():
        raise ValueError("Catalog database was not found.")
    src = sqlite3.connect(source)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _resolve_store_dir(preferred: Path | None) -> Path | None:
    candidates: list[Path] = []
    if preferred is not None:
        candidates.append(preferred)
    data_root = Path(os.environ.get("PONA_FLOW_DATA_DIR") or "").expanduser()
    if str(data_root):
        candidates.append(data_root / "neo4j" / "data")
    home = Path(os.environ.get("NEO4J_HOME") or "/opt/neo4j").expanduser()
    candidates.append(home / "data")
    for path in candidates:
        if path.is_dir() and any(path.iterdir()):
            return path
    return None


def _try_dump(root: Path) -> tuple[str, bool]:
    admin = (os.environ.get("NEO4J_ADMIN") or "/opt/neo4j/bin/neo4j-admin").strip()
    if not Path(admin).is_file() and not shutil.which(admin):
        return (
            "neo4j-admin is not on this machine, so a Community dump was not created.",
            False,
        )
    target = root / "neo4j-out"
    target.mkdir()
    try:
        subprocess.run(
            [admin, "database", "dump", "neo4j", f"--to-path={target}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        detail = ""
        if isinstance(exc, subprocess.CalledProcessError):
            detail = (exc.stderr or exc.stdout or "").strip()
        elif isinstance(exc, subprocess.TimeoutExpired):
            detail = "timed out"
        else:
            detail = str(exc)
        if detail:
            detail = detail[:400]
        return (
            "neo4j-admin database dump did not finish"
            + (f" ({detail})." if detail else ".")
            + " The database is usually running; a store copy or live Bolt export is tried next.",
            False,
        )
    found = next(target.glob("*.dump"), None)
    if found is None:
        return ("neo4j-admin finished without a dump file.", False)
    found.replace(root / "neo4j.dump")
    return ("neo4j/neo4j.dump is a Neo4j Community database dump.", True)


def _try_bolt_export(root: Path, neo4j_uri: str) -> tuple[str, bool]:
    """Export every node and relationship through Bolt while the DBMS stays up."""
    try:
        from . import graph
    except Exception as exc:  # pragma: no cover - import failure is rare
        return (f"Live Bolt export unavailable ({exc}).", False)
    user = (os.environ.get("NEO4J_USER") or "neo4j").strip()
    password = (os.environ.get("NEO4J_PASSWORD") or "").strip()
    if not password:
        return ("Live Bolt export needs NEO4J_PASSWORD.", False)

    def work(session: Any) -> dict[str, Any]:
        nodes = list(
            session.run(
                "MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props"
            )
        )
        rels = list(
            session.run(
                "MATCH (a)-[r]->(b) RETURN elementId(r) AS id, type(r) AS type, "
                "elementId(a) AS start, elementId(b) AS end, properties(r) AS props"
            )
        )
        return {"nodes": nodes, "rels": rels}

    try:
        payload = graph._call_in_session(neo4j_uri, user, password, work)
    except Exception as exc:
        return (f"Live Bolt export failed ({exc}).", False)

    graph_dir = root / "graph"
    graph_dir.mkdir()
    nodes_path = graph_dir / "nodes.jsonl"
    rels_path = graph_dir / "relationships.jsonl"
    with nodes_path.open("w", encoding="utf-8") as handle:
        for record in payload["nodes"]:
            handle.write(
                json.dumps(
                    {
                        "id": record["id"],
                        "labels": list(record["labels"] or []),
                        "properties": dict(record["props"] or {}),
                    },
                    default=str,
                    ensure_ascii=False,
                )
                + "\n"
            )
    with rels_path.open("w", encoding="utf-8") as handle:
        for record in payload["rels"]:
            handle.write(
                json.dumps(
                    {
                        "id": record["id"],
                        "type": record["type"],
                        "start": record["start"],
                        "end": record["end"],
                        "properties": dict(record["props"] or {}),
                    },
                    default=str,
                    ensure_ascii=False,
                )
                + "\n"
            )
    return (
        f"graph/ holds a live Bolt export ({len(payload['nodes'])} nodes, "
        f"{len(payload['rels'])} relationships).",
        True,
    )
