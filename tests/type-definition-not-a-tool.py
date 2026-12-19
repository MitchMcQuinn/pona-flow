#!/usr/bin/env python3
"""A create-SCHEMA operation is not filed as a runtime sequence.

Chat's repair pass files accepted operations into the sequences nav, which is
what tools/list serves. Defining a type must not land there. A record tool
such as add_part still does.

No Neo4j. The catalog is a throwaway SQLite file. Graph writes are stubbed.

Run from the repo root: ``python tests/type-definition-not-a-tool.py``
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))

from server import config  # noqa: E402


def _schema_config(label: str) -> str:
    return json.dumps(
        {
            "version": 1,
            "query": {
                "operation": "create",
                "match": [{"label": "SCHEMA", "patterns": []}],
                "name": label,
            },
        }
    )


def _instance_config(label: str) -> str:
    return json.dumps(
        {
            "version": 1,
            "query": {
                "operation": "create",
                "match": [{"label": "INSTANCE", "patterns": []}],
                "name": label,
            },
        }
    )


class TypeDefinitionNotAToolTest(unittest.TestCase):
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
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)
        catalog_path = patch.object(config, "catalog_sqlite_path", return_value=self.db_path)
        catalog_path.start()
        self.addCleanup(catalog_path.stop)

        from server import catalog, graph, migrations, operation_nav, packages, sequence_service, spaces

        catalog._ensured_catalog_paths.discard(str(self.db_path))
        migrations.run_startup_migrations()
        self.catalog = catalog
        self.operation_nav = operation_nav
        self.sequence_service = sequence_service
        self.spaces = spaces

        def no_graph(*_args, **_kwargs):
            return ""

        def no_package(*_args, **_kwargs):
            return {}

        graph_patch = patch.object(graph, "fetch_step_wrap_entity_id", side_effect=no_graph)
        graph_patch.start()
        self.addCleanup(graph_patch.stop)
        package_patch = patch.object(packages, "execute_create_package", side_effect=no_package)
        package_patch.start()
        self.addCleanup(package_patch.stop)

        # Listing composes each sequence against the graph. This test has no
        # graph; empty inputs still leave the sequence on the tool list.
        params_patch = patch.object(sequence_service, "_aggregate_parameters", return_value=[])
        params_patch.start()
        self.addCleanup(params_patch.stop)

        created = self.spaces.create_space("Type definition tools")
        self.space_id = created["id"]

    def _save(self, query_id: str, name: str, operation: str, builder: str) -> None:
        self.catalog.upsert_queries_catalog_row(
            query_id,
            self.space_id,
            name,
            ["RETURN 1"],
            [],
            [],
            kind="operation",
            operation=operation,
            runtime_enabled=1,
            author_selectable=1,
            triggerable=1,
            builder_config=builder,
        )

    def test_schema_create_stays_off_the_tool_list(self) -> None:
        type_name = "create_qdef006_part"
        add_name = "add_qdef006_part"
        self._save("ID_schema", type_name, "create", _schema_config("qdef006_part"))
        self._save("ID_add", add_name, "create", _instance_config("qdef006_part"))

        self.assertEqual(
            self.operation_nav.publish_operation_sequence(self.space_id, "ID_schema"),
            "",
        )
        add_sequence = self.operation_nav.publish_operation_sequence(self.space_id, "ID_add")
        self.assertTrue(add_sequence)

        schema_row = self.catalog.find_query_by_name(type_name, self.space_id)
        self.assertIsNotNone(schema_row)
        self.assertEqual(schema_row["kind"], "operation")
        add_row = self.catalog.find_query_by_name(add_name, self.space_id)
        self.assertEqual(add_row["kind"], "sequence")

        names = [
            str(row.get("name") or "")
            for row in self.sequence_service.list_runnable_sequences(self.space_id)
        ]
        self.assertNotIn(type_name, names)
        self.assertIn(add_name, names)


if __name__ == "__main__":
    unittest.main()
