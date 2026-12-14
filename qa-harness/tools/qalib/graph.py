"""Direct, read-only view of the local Neo4j, to verify what the API claims it wrote."""

from __future__ import annotations

from typing import Any

from neo4j import READ_ACCESS, GraphDatabase

from . import config


class Graph:
    def __init__(self) -> None:
        settings = config.neo4j_settings()
        self._driver = GraphDatabase.driver(settings["uri"], auth=(settings["user"], settings["password"]))

    def close(self) -> None:
        self._driver.close()

    def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        """Run a read query. The session is opened read-only, so a write statement fails."""
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            return [record.data() for record in session.run(cypher, **params)]

    def scalar(self, cypher: str, **params: Any) -> Any:
        rows = self.query(cypher, **params)
        if not rows:
            return None
        return next(iter(rows[0].values()))

    def count_nodes(self, node_label: str, attributive_label: str | None = None) -> int:
        if node_label not in ("STEP", "SCHEMA", "INSTANCE"):
            raise ValueError("node_label must be STEP, SCHEMA or INSTANCE")
        if attributive_label is None:
            return int(self.scalar(f"MATCH (n:{node_label}) RETURN count(n) AS c") or 0)
        return int(
            self.scalar(
                f"MATCH (n:{node_label} {{attributive_label: $label}}) RETURN count(n) AS c",
                label=attributive_label,
            )
            or 0
        )
