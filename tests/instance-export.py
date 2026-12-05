#!/usr/bin/env python3
"""Instance export: catalog, space SQLite, and a local graph when Bolt is local."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))

from server import instance_export  # noqa: E402


class InstanceExportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.catalog = self.root / "data.db"
        conn = sqlite3.connect(self.catalog)
        conn.execute("CREATE TABLE spaces (id TEXT)")
        conn.execute("INSERT INTO spaces (id) VALUES ('HOME')")
        conn.commit()
        conn.close()
        self.space_db = self.root / "home-entities.sqlite"
        space = sqlite3.connect(self.space_db)
        space.execute("CREATE TABLE entity (id TEXT)")
        space.execute("INSERT INTO entity (id) VALUES ('ID_1')")
        space.commit()
        space.close()

    def _read_tar(self, payload: bytes) -> dict[str, bytes]:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            return {
                member.name: archive.extractfile(member).read()
                for member in archive.getmembers()
                if member.isfile() and archive.extractfile(member) is not None
            }

    def test_remote_neo4j_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "remote Neo4j"):
            instance_export.build_export(
                self.catalog, "neo4j+s://example.databases.neo4j.io"
            )

    def test_export_includes_catalog_space_sqlite_and_bolt_graph(self) -> None:
        def fake_dump(root: Path):
            return ("dump skipped in test", False)

        def fake_bolt(root: Path, _uri: str):
            graph_dir = root / "graph"
            graph_dir.mkdir()
            (graph_dir / "nodes.jsonl").write_text(
                json.dumps({"id": "n1", "labels": ["SCHEMA"], "properties": {"name": "person"}})
                + "\n",
                encoding="utf-8",
            )
            (graph_dir / "relationships.jsonl").write_text("", encoding="utf-8")
            return ("graph/ holds a live Bolt export (1 nodes, 0 relationships).", True)

        with patch.object(instance_export, "_try_dump", side_effect=fake_dump), patch.object(
            instance_export, "_try_bolt_export", side_effect=fake_bolt
        ), patch.object(instance_export, "_resolve_store_dir", return_value=None):
            payload = instance_export.build_export(
                self.catalog,
                "bolt://127.0.0.1:7687",
                space_sqlite_paths={"HOME": self.space_db},
            )
        files = self._read_tar(payload)
        self.assertIn("catalog/data.db", files)
        self.assertIn("spaces/HOME.sqlite", files)
        self.assertIn("graph/nodes.jsonl", files)
        self.assertIn("README.txt", files)
        readme = files["README.txt"].decode("utf-8")
        self.assertIn("live Bolt export", readme)
        node = json.loads(files["graph/nodes.jsonl"].decode("utf-8").strip())
        self.assertEqual(node["labels"], ["SCHEMA"])

    def test_store_copy_is_used_when_dump_fails(self) -> None:
        store = self.root / "neo4j-data"
        store.mkdir()
        (store / "databases").mkdir()
        (store / "databases" / "marker").write_text("store", encoding="utf-8")

        with patch.object(
            instance_export, "_try_dump", return_value=("dump failed", False)
        ), patch.object(
            instance_export, "_try_bolt_export", side_effect=AssertionError("bolt should not run")
        ):
            payload = instance_export.build_export(
                self.catalog,
                "bolt://127.0.0.1:7687",
                store,
            )
        files = self._read_tar(payload)
        self.assertIn("neo4j-store/databases/marker", files)
        self.assertEqual(files["neo4j-store/databases/marker"], b"store")
        self.assertNotIn("graph/nodes.jsonl", files)

    def test_dump_short_circuits_other_graph_paths(self) -> None:
        def fake_dump(root: Path):
            (root / "neo4j.dump").write_bytes(b"DUMP")
            return ("dump ok", True)

        with patch.object(instance_export, "_try_dump", side_effect=fake_dump), patch.object(
            instance_export, "_try_bolt_export", side_effect=AssertionError("bolt should not run")
        ):
            payload = instance_export.build_export(self.catalog, "bolt://127.0.0.1:7687")
        files = self._read_tar(payload)
        self.assertEqual(files["neo4j/neo4j.dump"], b"DUMP")


if __name__ == "__main__":
    unittest.main()
