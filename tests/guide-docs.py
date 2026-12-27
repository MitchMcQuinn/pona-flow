#!/usr/bin/env python3
"""Public docs catalog and the guide's topic-graph tools."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Engine"))

from fastapi.testclient import TestClient  # noqa: E402

from control_plane.app import create_app  # noqa: E402
from control_plane.db import Database  # noqa: E402
from control_plane.docs_space import DocsCatalog, execute_docs_tool, load_catalog  # noqa: E402
from control_plane.guide import SYSTEM, RateLimiter, guide_reply  # noqa: E402


class DocsCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = load_catalog()

    def test_catalog_is_a_connected_topic_graph(self) -> None:
        self.assertGreaterEqual(len(self.catalog.topics), 6)
        for topic in self.catalog.topics:
            self.assertTrue(topic["id"])
            self.assertTrue(topic["title"])
            self.assertTrue(topic["summary"])
            self.assertTrue(topic["body"])
            for related in topic["related"]:
                self.assertIn(
                    related,
                    self.catalog.by_id,
                    f"{topic['id']} points at missing topic {related}",
                )

    def test_honest_fit_topics_exist(self) -> None:
        ids = {topic["id"] for topic in self.catalog.topics}
        self.assertTrue({"what-it-is", "when-a-graph-helps", "when-it-is-not", "getting-started"} <= ids)
        not_fit = self.catalog.lookup("when-it-is-not").lower()
        self.assertIn("spreadsheet", not_fit)
        self.assertIn("warehouse", not_fit)
        graph = self.catalog.lookup("when-a-graph-helps").lower()
        self.assertIn("rag", graph)
        self.assertIn("connected", graph)

    def test_search_and_related_tools(self) -> None:
        hits = json.loads(self.catalog.search("spreadsheet warehouse chatbot"))
        self.assertIn("when-it-is-not", {hit["id"] for hit in hits})
        related = json.loads(self.catalog.related("what-it-is"))
        self.assertTrue(any(item["id"] == "when-a-graph-helps" for item in related))
        missing = execute_docs_tool("lookup_topic", {"id": "not-a-topic"}, self.catalog)
        self.assertIn("Valid ids", missing)
        unknown = execute_docs_tool("invent_tool", {}, self.catalog)
        self.assertIn("Unknown tool", unknown)


class GuideDocsLoopTest(unittest.TestCase):
    def test_system_prompt_asks_the_model_to_navigate_docs(self) -> None:
        self.assertIn("topic graph", SYSTEM)
        self.assertIn("Do not oversell", SYSTEM)
        self.assertNotIn("You have no tools", SYSTEM)
        self.assertNotIn("propose_change", SYSTEM)

    def test_guide_looks_up_a_topic_before_answering(self) -> None:
        seen: list[list] = []

        def turn(_system: str, messages: list, tools: list) -> dict:
            seen.append(list(messages))
            self.assertTrue(any(spec["name"] == "lookup_topic" for spec in tools))
            if len(seen) == 1:
                return {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "name": "lookup_topic",
                            "arguments": {"id": "when-it-is-not"},
                        }
                    ]
                }
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertIn("spreadsheet", messages[-1]["content"].lower())
            return {
                "content": (
                    "A spreadsheet is enough for one list with no inherited types. "
                    "Stay there unless the next action depends on linked records."
                )
            }

        reply = guide_reply(
            [{"role": "user", "content": "I just need a spreadsheet."}],
            lambda _system, _messages: "should not run",
            docs_turn=turn,
        )
        self.assertIn("spreadsheet", reply.lower())
        self.assertEqual(len(seen), 2)

    def test_injected_complete_still_receives_the_topic_index(self) -> None:
        systems: list[str] = []

        def complete(system: str, _messages: list) -> str:
            systems.append(system)
            return "Use Get started when you want an instance."

        reply = guide_reply([{"role": "user", "content": "What is pona flow?"}], complete)
        self.assertIn("Get started", reply)
        self.assertIn("Get started", systems[0])
        self.assertIn("when-a-graph-helps", systems[0])


class GuideDocsHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {
            "CONTROL_PLANE_SECRET": "test-secret",
            "CONTROL_PLANE_ENV": "test",
            "CONTROL_PLANE_PUBLIC_URL": "http://127.0.0.1:8090",
        }
        self._patch = patch.dict(os.environ, env, clear=False)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.db = Database(Path(self.tmp.name) / "control.db")

    def test_catalog_is_public_and_client_tools_stay_blocked(self) -> None:
        app = create_app(
            database=self.db,
            guide_complete=lambda system, _messages: "Use Get started when you want an instance."
            if "Get started" in system
            else "missing",
            limiter=RateLimiter(20, 3600),
            inline_jobs=True,
            start_scheduler=False,
        )
        client = TestClient(app)
        catalog = client.get("/docs-catalog.json")
        self.assertEqual(catalog.status_code, 200, catalog.text)
        payload = catalog.json()
        self.assertTrue(any(topic["id"] == "what-it-is" for topic in payload["topics"]))
        blocked = client.post(
            "/api/guide/chat",
            json={"tools": [{"name": "lookup_topic"}], "messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(blocked.status_code, 400, blocked.text)


if __name__ == "__main__":
    unittest.main()
