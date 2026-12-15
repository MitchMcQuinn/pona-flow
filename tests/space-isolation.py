"""Focused regressions for DEF-harness-001 / DEF-harness-002.

Run: ``python tests/space-isolation.py``.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import catalog, config, execution_run, graph_scope  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def check_scope() -> None:
    owner = "_pona_space_id: $__pona_space_id"
    samples = {
        "read": "MATCH (n:INSTANCE) RETURN properties(n)",
        "write": "MATCH (n:INSTANCE {id:$id}) SET n.status='done' RETURN n",
        "create": "MERGE (n:STEP {id:$id}) RETURN n",
        "path": "MATCH p=(:STEP)-[*]->(d) RETURN p",
        "delete": "MATCH (n) DETACH DELETE n",
        "inline predicate": "MATCH (n:INSTANCE WHERE n.active) RETURN n",
        "unicode variable": "MATCH (café:INSTANCE) RETURN café",
    }
    for name, statement in samples.items():
        scoped = graph_scope.scope_cypher(statement)
        check(f"{name} receives ownership predicate", owner in scoped)
    vector = graph_scope.scope_cypher(
        "CALL db.index.vector.queryNodes($i,$k,$v) "
        "YIELD node AS result, score RETURN result, score"
    )
    check(
        "vector result is post-filtered",
        "WHERE result._pona_space_id = $__pona_space_id" in vector,
    )
    literal = graph_scope.scope_cypher(
        "MATCH (n:INSTANCE {title:'(not a node)'}) RETURN count(n), (n.score + 1)"
    )
    check("strings and expression parentheses stay intact", "'(not a node)'" in literal)
    for name, statement in {
        "reserved property": "MATCH (n) RETURN n._pona_space_id",
        "procedure escape": "CALL dbms.components() YIELD name RETURN name",
        "whole-property replacement": "MATCH (n) SET n = $props RETURN n",
        "dynamic property write": "MATCH (n) SET n[$key] = $value RETURN n",
        "chained procedure": (
            "CALL db.index.vector.queryNodes($i,$k,$v) YIELD node, score "
            "CALL db.labels() YIELD label RETURN node, label"
        ),
    }.items():
        try:
            graph_scope.scope_cypher(statement)
        except ValueError:
            check(f"{name} is rejected", True)
        else:
            check(f"{name} is rejected", False)


def make_catalog(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE spaces (
          id TEXT PRIMARY KEY, labels TEXT NOT NULL DEFAULT '{"labels":[]}'
        );
        CREATE TABLE queries (
          id TEXT PRIMARY KEY NOT NULL,
          name TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'user',
          operation TEXT NOT NULL DEFAULT 'read',
          runtime_enabled INTEGER NOT NULL DEFAULT 1,
          author_selectable INTEGER NOT NULL DEFAULT 1,
          triggerable INTEGER NOT NULL DEFAULT 1,
          suspended INTEGER NOT NULL DEFAULT 0,
          group_title TEXT,
          description TEXT NOT NULL DEFAULT '',
          cypher TEXT NOT NULL DEFAULT '[]',
          sqlite TEXT NOT NULL DEFAULT '[]',
          parameters TEXT NOT NULL DEFAULT '[]',
          builder_config TEXT NOT NULL DEFAULT '{}',
          loop_config TEXT NOT NULL DEFAULT '{}',
          creation_date TEXT NOT NULL DEFAULT (datetime('now')),
          modified_date TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )
    conn.executemany(
        "INSERT INTO spaces(id, labels) VALUES (?, ?)",
        [
            ("ACME", json.dumps({"labels": ["ACME_LIST"]})),
            ("BOLT", json.dumps({"labels": ["BOLT_LIST"]})),
        ],
    )
    conn.executemany(
        "INSERT INTO queries(id,name,kind,cypher) VALUES (?,?, 'sequence', ?)",
        [
            (
                "Q_ACME",
                "Acme list",
                json.dumps(
                    ["MATCH (:STEP {attributive_label:'ACME_LIST'}) RETURN *"]
                ),
            ),
            (
                "Q_BOLT",
                "Bolt list",
                json.dumps(
                    ["MATCH (:STEP {attributive_label:'BOLT_LIST'}) RETURN *"]
                ),
            ),
        ],
    )
    conn.execute(
        "INSERT INTO queries(id,name,kind,cypher) VALUES "
        "('SYS_READ', 'read primitive', 'system', '[]')"
    )
    conn.commit()
    conn.close()


def check_catalog() -> None:
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "catalog.db"
        make_catalog(path)
        original_path = config.catalog_sqlite_path
        config.catalog_sqlite_path = lambda: path  # type: ignore[assignment]
        catalog._queries_policy_ensured.clear()
        catalog._ensured_catalog_paths.clear()
        try:
            conn = config.connect_sqlite(path)
            try:
                catalog.ensure_queries_policy_columns(conn)
            finally:
                conn.close()
            catalog._ensured_catalog_paths.add(str(path))
            acme = catalog.fetch_saved_queries("ACME")
            bolt = catalog.fetch_saved_queries("BOLT")
            check(
                "legacy Acme sequence backfills to Acme",
                [q["id"] for q in acme if q["kind"] == "sequence"] == ["Q_ACME"],
            )
            check(
                "legacy Bolt sequence backfills to Bolt",
                [q["id"] for q in bolt if q["kind"] == "sequence"] == ["Q_BOLT"],
            )
            check(
                "safe system primitives remain shared",
                {q["id"] for q in acme} & {q["id"] for q in bolt}
                == {"SYS_READ"},
            )
            check(
                "foreign id is invisible",
                catalog.fetch_query_package("Q_ACME", "BOLT") is None,
            )
            created = catalog.upsert_queries_catalog_row(
                "Q_NEW", "ACME", "Acme create", [], [], []
            )
            check(
                "new catalog rows carry their owner",
                created["id"] == "Q_NEW"
                and catalog.fetch_query_package("Q_NEW", "ACME") is not None
                and catalog.fetch_query_package("Q_NEW", "BOLT") is None,
            )
            try:
                catalog.upsert_queries_catalog_row(
                    "Q_ACME", "BOLT", "stolen", [], [], []
                )
            except ValueError:
                check("an id cannot be moved between spaces", True)
            else:
                check("an id cannot be moved between spaces", False)
            changed = catalog.set_sequences_suspended(
                "BOLT", ["Q_ACME"], True
            )
            check(
                "foreign catalog writes are ignored",
                changed["changed"] == []
                and not catalog.fetch_query_for_compose(
                    "Q_ACME", "ACME"
                )["suspended"],
            )
        finally:
            config.catalog_sqlite_path = original_path  # type: ignore[assignment]
            catalog._queries_policy_ensured.clear()
            catalog._ensured_catalog_paths.clear()


def check_run_state() -> None:
    original = execution_run.catalog.fetch_state_package
    execution_run.catalog.fetch_state_package = lambda state_id: {  # type: ignore[assignment]
        "id": state_id,
        "status": "inactive",
        "package": {
            "space_id": "ACME",
            "sequence_query_id": "Q_ACME",
            "steps": [],
        },
    }
    try:
        try:
            execution_run.run_execution("BOLT", "STATE_ACME")
        except PermissionError:
            check("run state cannot cross spaces", True)
        else:
            check("run state cannot cross spaces", False)
    finally:
        execution_run.catalog.fetch_state_package = original  # type: ignore[assignment]


check_scope()
check_catalog()
check_run_state()
print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    raise SystemExit(1)
print("space-isolation: all checks passed")

