"""A property marked unique is refused when a second instance would share it.

The schema payload is what the write consults. A domain is_key (sku) must be
present, and a value another instance of that type already holds is an error.
A UID key stays merge-idempotent. No Neo4j.

Run from the repo root: ``python tests/unique-property-key.py``.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import execution_contract, execution_run, graph, packages  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


PART = {
    "sku": {"key": "sku", "value_type": "string", "is_key": True, "is_required": True},
    "name": {"key": "name", "value_type": "string", "is_key": False, "is_required": False},
}
UID_ONLY = {
    "id": {"key": "id", "value_type": "UID", "is_key": True, "is_required": True},
}


def contracts_for(label: str) -> dict:
    if label == "Part":
        return PART
    if label == "Widget":
        return UID_ONLY
    return {}


held = {("Part", "sku", "UNIQ")}


def key_taken(label: str, key: str, value, exclude_id: str | None = None) -> bool:
    if exclude_id == "ID_SELF":
        return False
    return (label, key, value) in held


MERGE = "MERGE (n:INSTANCE { attributive_label: 'Part', id: $sku, sku: $sku, name: $name })"
CREATE = "CREATE (n:INSTANCE {attributive_label:'Part', sku:$sku, name:$name})"
UPDATE = (
    "MATCH (n:INSTANCE {attributive_label:'Part', id: $id})\n"
    "SET n.sku = $sku, n.name = $name\n"
    "RETURN n"
)
SCHEMA = "MERGE (part:SCHEMA { attributive_label: 'Part', id: 'ID_part' })"
INDEX = "CREATE INDEX instance_part_sku IF NOT EXISTS FOR (n:INSTANCE) ON (n.sku)"


def refused(statement: str, resolved: dict) -> str | None:
    try:
        execution_contract.assert_unique_writes(statement, resolved, contracts_for, key_taken)
    except execution_contract.ContractError as exc:
        return str(exc)
    return None


duplicate = refused(MERGE, {"sku": "UNIQ", "name": "second"})
check("a second sku is refused", duplicate is not None and 'sku "UNIQ" is already used.' in duplicate)

fresh = refused(MERGE, {"sku": "NEW", "name": "first"})
check("a new sku is stored", fresh is None)

created = refused(CREATE, {"sku": "UNIQ", "name": "second"})
check("a duplicate create is refused", created is not None and "already used" in created)

blank = refused(MERGE, {"sku": "", "name": "blank"})
check("a blank unique sku is required", blank == "sku is required.")

missing = refused(MERGE, {"name": "no sku"})
check("a missing unique sku is required", missing == "sku is required.")

same_name = refused(MERGE, {"sku": "NEW", "name": "UNIQ"})
check("a repeated non-key is allowed", same_name is None)

pair = (
    "MERGE (a:INSTANCE {attributive_label:'Part', sku:'SAME'}) "
    "MERGE (b:INSTANCE {attributive_label:'Part', sku:'SAME'})"
)
check("two creates of one sku in one statement are refused", refused(pair, {}) is not None)

kept = refused(UPDATE, {"id": "ID_SELF", "sku": "UNIQ", "name": "same"})
check("setting a record's own sku is allowed", kept is None)

stolen = refused(UPDATE, {"id": "ID_OTHER", "sku": "UNIQ", "name": "other"})
check("setting another record's sku is refused", stolen is not None and "already used" in stolen)

uid = refused(
    "MERGE (n:INSTANCE {attributive_label:'Widget', id: $id__n})",
    {"id__n": "ID_again"},
)
check("a minted UID key is not refused", uid is None)


def boom(*_args):
    raise AssertionError("this write has no domain key")


execution_contract.assert_unique_writes(SCHEMA, {}, contracts_for, boom)
execution_contract.assert_unique_writes(INDEX, {}, contracts_for, boom)
check("schema and index statements are not key checks", True)

# --- the stored schema is what a sequence write consults -------------------

schema_db = sqlite3.connect(":memory:")
schema_db.execute(
    "CREATE TABLE entities ("
    "id TEXT PRIMARY KEY, node_label TEXT, common_label TEXT, parameters TEXT, payload TEXT)"
)
schema_db.execute(
    "INSERT INTO entities (id, node_label, common_label, parameters, payload) VALUES (?, ?, ?, '[]', ?)",
    (
        "SCHEMA_PART",
        "SCHEMA",
        "Part",
        json.dumps(
            {
                "schemata": [
                    {
                        "property_schema": {
                            "name": "sku",
                            "value_type": "string",
                            "is_required": True,
                            "is_key": True,
                            "is_label": True,
                        }
                    }
                ]
            }
        ),
    ),
)


class _KeepOpen:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def close(self) -> None:
        return None

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


from Engine.server import spaces  # noqa: E402

_orig_connect = spaces.connect_sqlite_for_space
_orig_column = spaces.entities_node_label_column
_orig_exists = graph.instance_property_exists
_orig_cypher = graph.run_cypher_for_space
_orig_fetch = execution_run.catalog.fetch_query_for_compose

spaces.connect_sqlite_for_space = lambda space_id: _KeepOpen(schema_db)  # type: ignore[assignment]
spaces.entities_node_label_column = lambda conn: "node_label"  # type: ignore[assignment]
ran: list[str] = []


def exists(space_id: str, label: str, key: str, value, exclude_id: str | None = None) -> bool:
    return label == "Part" and key == "sku" and value == "UNIQ"


def run_cypher(space_id: str, statement: str, params=None):
    ran.append(statement)
    return {"records": [], "summary": {"counters": {}}}


graph.instance_property_exists = exists  # type: ignore[assignment]
graph.run_cypher_for_space = run_cypher  # type: ignore[assignment]


def query_row(cypher: list[str]) -> dict:
    return {
        "id": "Q_PART",
        "runtime_enabled": 1,
        "suspended": 0,
        "operation": "create",
        "cypher": cypher,
        "parameters": [],
    }


execution_run.catalog.fetch_query_for_compose = lambda query_id, space_id: query_row(  # type: ignore[assignment]
    ["MERGE (n:INSTANCE {attributive_label:'Part', sku:$sku})"]
)

try:
    try:
        execution_run._execute_query_step("SP", "Q_PART", {"sku": "UNIQ"})
        check("a sequence refuses the duplicate before writing", False)
    except execution_contract.ContractError as exc:
        check(
            "a sequence refuses the duplicate before writing",
            'sku "UNIQ" is already used.' in str(exc) and not ran,
        )

    ran.clear()
    result = execution_run._execute_query_step("SP", "Q_PART", {"sku": "NEW"})
    check("a sequence stores a new sku", bool(ran) and isinstance(result, dict))

    ran.clear()
    try:
        packages._run_cypher_list(
            "SP",
            ["MERGE (n:INSTANCE {attributive_label:'Part', sku:$sku})"],
            {"sku": "UNIQ"},
        )
        check("a direct create refuses the duplicate before writing", False)
    except execution_contract.ContractError as exc:
        check(
            "a direct create refuses the duplicate before writing",
            "already used" in str(exc) and not ran,
        )
finally:
    spaces.connect_sqlite_for_space = _orig_connect  # type: ignore[assignment]
    spaces.entities_node_label_column = _orig_column  # type: ignore[assignment]
    graph.instance_property_exists = _orig_exists  # type: ignore[assignment]
    graph.run_cypher_for_space = _orig_cypher  # type: ignore[assignment]
    execution_run.catalog.fetch_query_for_compose = _orig_fetch  # type: ignore[assignment]

if failures:
    print(f"{len(failures)} failed")
    sys.exit(1)
print("unique-property-key: ok")
