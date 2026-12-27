"""Public documentation as a small topic graph.

Topics are records. ``related`` is the walk to neighboring records — the same
shape a pona flow space uses, without requiring a live instance for the public
guide.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "Docs" / "public" / "catalog.json"
MAX_TOPIC_CHARS = 4000
SEARCH_LIMIT = 6

GUIDE_TOOL_SPECS = (
    {
        "name": "lookup_topic",
        "description": (
            "Read the full public documentation topic. Look up a topic before "
            "you explain it. Use the id from the topic index or from search_topics."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Topic id, for example when-a-graph-helps.",
                }
            },
            "required": ["id"],
        },
    },
    {
        "name": "related_topics",
        "description": (
            "List topics linked from a topic. Follow these when the question "
            "is next door to what you just read."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Topic id whose neighbors you want.",
                }
            },
            "required": ["id"],
        },
    },
    {
        "name": "search_topics",
        "description": (
            "Find topics whose title, summary, or body mention a phrase. "
            "Use this when you are not sure which id to open."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Words from the visitor's question.",
                }
            },
            "required": ["query"],
        },
    },
)


class DocsCatalog:
    def __init__(self, payload: dict[str, Any]):
        topics = payload.get("topics") if isinstance(payload.get("topics"), list) else []
        self.topics: list[dict[str, str | list[str]]] = []
        self.by_id: dict[str, dict[str, str | list[str]]] = {}
        for raw in topics:
            if not isinstance(raw, dict):
                continue
            topic_id = _slug(str(raw.get("id") or ""))
            title = str(raw.get("title") or "").strip()
            if not topic_id or not title:
                continue
            related = [
                _slug(str(item))
                for item in (raw.get("related") or [])
                if str(item).strip()
            ]
            topic = {
                "id": topic_id,
                "title": title,
                "summary": str(raw.get("summary") or "").strip(),
                "body": str(raw.get("body") or "").strip(),
                "related": related,
            }
            self.topics.append(topic)
            self.by_id[topic_id] = topic

    def index_text(self) -> str:
        lines = ["Topics (lookup by id; follow related):"]
        for topic in self.topics:
            related = ", ".join(str(item) for item in topic["related"]) or "(none)"
            lines.append(
                f"- {topic['id']}: {topic['title']} — {topic['summary']} related: {related}"
            )
        return "\n".join(lines)

    def lookup(self, topic_id: str) -> str:
        topic = self.by_id.get(_slug(topic_id))
        if topic is None:
            valid = ", ".join(item["id"] for item in self.topics) or "(none)"
            return f"No topic with that id. Valid ids: {valid}."
        body = str(topic["body"])
        if len(body) > MAX_TOPIC_CHARS:
            body = body[: MAX_TOPIC_CHARS - 1] + "…"
        related = ", ".join(str(item) for item in topic["related"]) or "(none)"
        return (
            f"# {topic['title']}\n"
            f"id: {topic['id']}\n"
            f"related: {related}\n\n"
            f"{body}"
        )

    def related(self, topic_id: str) -> str:
        topic = self.by_id.get(_slug(topic_id))
        if topic is None:
            return self.lookup(topic_id)
        neighbors: list[dict[str, str]] = []
        for item_id in topic["related"]:
            neighbor = self.by_id.get(str(item_id))
            if neighbor is None:
                continue
            neighbors.append(
                {
                    "id": str(neighbor["id"]),
                    "title": str(neighbor["title"]),
                    "summary": str(neighbor["summary"]),
                }
            )
        if not neighbors:
            return f"{topic['id']} has no related topics."
        return json.dumps(neighbors, ensure_ascii=False, indent=2)

    def search(self, query: str) -> str:
        words = [word for word in re.split(r"\W+", query.lower()) if word]
        if not words:
            return "Search needs a short phrase from the visitor's question."
        scored: list[tuple[int, dict[str, str | list[str]]]] = []
        for topic in self.topics:
            hay = " ".join(
                [
                    str(topic["id"]),
                    str(topic["title"]),
                    str(topic["summary"]),
                    str(topic["body"]),
                ]
            ).lower()
            score = sum(1 for word in words if word in hay)
            if score:
                scored.append((score, topic))
        scored.sort(key=lambda item: (-item[0], str(item[1]["id"])))
        hits = [
            {
                "id": str(topic["id"]),
                "title": str(topic["title"]),
                "summary": str(topic["summary"]),
            }
            for _, topic in scored[:SEARCH_LIMIT]
        ]
        if not hits:
            return "No topic matched that phrase. Use the topic index ids instead."
        return json.dumps(hits, ensure_ascii=False, indent=2)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "", value.strip().lower().replace("_", "-"))


@lru_cache(maxsize=1)
def load_catalog(path: Path | None = None) -> DocsCatalog:
    target = path or CATALOG_PATH
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Documentation catalog must be an object.")
    return DocsCatalog(payload)


def execute_docs_tool(name: str, arguments: dict[str, Any], catalog: DocsCatalog | None = None) -> str:
    space = catalog or load_catalog()
    tool = (name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    if tool == "lookup_topic":
        return space.lookup(str(args.get("id") or ""))
    if tool == "related_topics":
        return space.related(str(args.get("id") or ""))
    if tool == "search_topics":
        return space.search(str(args.get("query") or ""))
    return f"Unknown tool {tool!r}. Use lookup_topic, related_topics, or search_topics."
