#!/usr/bin/env python3
"""Failed template validation rebuilds the plan so remaps are not ignored."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Engine"))

from server import templates_import as templates  # noqa: E402

SCHEMA_ID = "ID_" + "b" * 32


class TemplateImportRemapsTest(unittest.TestCase):
    def test_failed_validation_rebuilds_with_new_remaps(self) -> None:
        template = {
            "template_id": "ID_" + "a" * 32,
            "schema_version": 2,
            "graph": {
                "schema_nodes": [
                    {
                        "id": SCHEMA_ID,
                        "attributive_label": "PERSON",
                        "properties": {"id": SCHEMA_ID, "attributive_label": "PERSON"},
                    }
                ],
                "step_nodes": [],
                "instance_nodes": [],
                "relationships": [],
            },
            "credentials": [],
            "sqlite": {"entities": [], "queries": [], "regex": [], "events": []},
        }
        failed_row = {
            "id": template["template_id"],
            "space_id": "HOME",
            "status": "failed",
            "plan": {
                "statements": [
                    {
                        "op": "cypher",
                        "params": {"id": "OLD", "attributive_label": "PERSON"},
                    }
                ],
                "created_labels": ["PERSON"],
                "group_titles": [],
            },
            "progress": {"applied": 0},
            "error": "attributive_label PERSON is already in use",
        }
        saved: list[dict] = []

        def save(template_id, space_id, **kwargs):
            saved.append({"template_id": template_id, "space_id": space_id, **kwargs})

        with patch.object(templates, "_load_import_row", return_value=failed_row), patch.object(
            templates, "_save_import_row", side_effect=save
        ), patch.object(templates, "_update_import_progress"), patch.object(
            templates, "_validate_plan", return_value=[]
        ), patch.object(templates, "_execute_statement"), patch.object(
            templates, "_finalize_space_metadata"
        ), patch.object(templates.config, "generate_entity_id", side_effect=lambda: "ID_" + "c" * 32):
            result = templates.apply_import(
                "HOME",
                template,
                [{"kind": "graph_label", "original_name": "PERSON", "new_name": "APPLICANT"}],
            )

        self.assertEqual(result["status"], "complete")
        self.assertFalse(result["resumed"])
        self.assertEqual(len(saved), 1)
        labels = [
            (stmt.get("params") or {}).get("attributive_label")
            for stmt in saved[0]["plan"]["statements"]
            if (stmt.get("params") or {}).get("attributive_label")
        ]
        self.assertIn("APPLICANT", labels)
        self.assertNotIn("PERSON", labels)


if __name__ == "__main__":
    unittest.main()
