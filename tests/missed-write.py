#!/usr/bin/env python3
"""An update or link that matches no record says so.

A second link assigns properties onto the edge it found. A quantity the caller
did not send is left as it was, including when the call sends nothing for it.
No Neo4j.

Run from the repo root: ``python tests/missed-write.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import execution_contract, execution_run, graph_scope  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


LINK = (
    "MATCH (parent:INSTANCE { id: $parent, attributive_label: 'part' }) "
    "MATCH (child:INSTANCE { id: $child, attributive_label: 'part' }) "
    "MERGE (parent)-[r:POINTS_TO { attributive_label: 'contains' }]->(child) "
    "ON CREATE SET r.id = $id__r "
    "SET r.quantity = $quantity "
    "RETURN *"
)
UPDATE = (
    "MATCH (n:INSTANCE { attributive_label: 'part' })\n"
    "WHERE (n.id = $id)\n"
    "SET n.unit_cost = $unit_cost"
)


def prepared(statement: str, resolved: dict, operation: str = "create") -> str:
    cypher, _params, _updates = execution_contract.prepare_statement(
        statement, resolved, lambda _label: {}, operation
    )
    return cypher


kept = prepared(
    LINK,
    {"parent": "A", "child": "B", "quantity": 5, "id__r": "ID1"},
)
check("a supplied quantity is assigned", "r.quantity = $quantity" in kept)
check("the created edge still receives its id", "ON CREATE SET r.id = $id__r" in kept)
check(
    "quantity is not part of the relationship MERGE",
    "POINTS_TO { attributive_label: 'contains' }" in kept
    and "quantity" not in kept.split("SET r.quantity")[0],
)

omitted = prepared(LINK, {"parent": "A", "child": "B", "id__r": "ID1"})
check("an omitted quantity is left as it was", "quantity" not in omitted)
check("omitting quantity still matches the same edge", "ON CREATE SET r.id = $id__r" in omitted)
check("the relationship type stays in the MERGE", "attributive_label: 'contains'" in omitted)

blank = prepared(LINK, {"parent": "A", "child": "B", "quantity": "", "id__r": "ID1"})
check("a blank quantity is left as it was", "quantity" not in blank)

neither = prepared(LINK, {"parent": "A", "child": "B"})
check("a dropped id does not leave a bare ON CREATE", "ON CREATE" not in neither)
check("the MERGE remains when nothing is assigned", "MERGE (parent)" in neither)

quantity_only = prepared(LINK, {"parent": "A", "child": "B", "quantity": 5})
check(
    "a quantity without a new id still updates the edge",
    "SET r.quantity = $quantity" in quantity_only and " RETURN *" in quantity_only,
)
check("a missing id does not capture the quantity assignment", "ON CREATE" not in quantity_only)

update_kept = prepared(UPDATE, {"id": "ID1", "unit_cost": 5}, "update")
check("an update assigns the field the caller sent", "n.unit_cost = $unit_cost" in update_kept)

update_omitted = prepared(UPDATE, {"id": "ID1"}, "update")
check("an update leaves out a field the caller did not send", "unit_cost" not in update_omitted)
check("the update still matches the record", "MATCH (n:INSTANCE" in update_omitted)

check(
    "an update with no RETURN is probed",
    execution_run.update_match_probe(UPDATE) is not None
    and execution_run.update_match_probe(UPDATE).rstrip().endswith(
        "RETURN count(*) AS _write_matches"
    ),
)
check(
    "an update that already returns rows is not probed",
    execution_run.update_match_probe(UPDATE + "\nRETURN n") is None,
)
check(
    "a link is not probed; its RETURN is the signal",
    execution_run.update_match_probe(LINK) is None,
)

check(
    "an update that returns no row matched nothing",
    execution_run.write_matched_nothing("update", UPDATE + "\nRETURN n", []),
)
check(
    "an update that returns a row matched",
    not execution_run.write_matched_nothing(
        "update", UPDATE + "\nRETURN n", [{"n": {"id": "ID1"}}]
    ),
)
check(
    "a link that returns no row matched nothing",
    execution_run.write_matched_nothing("create", LINK, []),
)
check(
    "a link that returns the edge matched",
    not execution_run.write_matched_nothing("create", LINK, [{"r": {}}]),
)
check(
    "a create that makes the record is not a miss",
    not execution_run.write_matched_nothing(
        "create",
        "MERGE (n:INSTANCE { attributive_label: 'part', id: $id }) RETURN *",
        [],
    ),
)
check(
    "an empty read is not a missed write",
    not execution_run.write_matched_nothing(
        "read", "MATCH (n:INSTANCE { attributive_label: 'part' }) RETURN n", []
    ),
)
check(
    "a delete is not reported here",
    not execution_run.write_matched_nothing(
        "delete", "MATCH (n:INSTANCE { id: $id }) DETACH DELETE n", []
    ),
)

probe = execution_run.update_match_probe(update_kept)
scoped_probe = graph_scope.scope_cypher(probe or "")
check(
    "an update probe stays space-scoped",
    "_pona_space_id" in scoped_probe and "_write_matches" in scoped_probe,
)
scoped_link = graph_scope.scope_cypher(kept)
check(
    "a link assignment stays space-scoped",
    "SET r.quantity = $quantity" in scoped_link and "_pona_space_id" in scoped_link,
)


# --- the query step says so -------------------------------------------------

ran: list[str] = []
missing = {"value": False}


def run_cypher(_space_id: str, statement: str, _params=None):
    ran.append(statement)
    if "_write_matches" in statement:
        return {
            "records": [{"_write_matches": 0 if missing["value"] else 1}],
            "summary": {"counters": {}},
        }
    if missing["value"]:
        return {"records": [], "summary": {"counters": {}}}
    return {"records": [{"ok_row": True}], "summary": {"counters": {}}}


def query_row(operation: str, cypher: list[str]) -> dict:
    return {
        "id": "Q",
        "runtime_enabled": 1,
        "suspended": 0,
        "operation": operation,
        "cypher": cypher,
        "parameters": [],
    }


execution_run.graph.run_cypher_for_space = run_cypher  # type: ignore[assignment]
execution_run.graph.refuse_duplicate_instance_keys = lambda *_a, **_k: None  # type: ignore[assignment]
execution_run.schema_currency.reconcile_labels = lambda *_a, **_k: None  # type: ignore[assignment]
execution_run.embeddings.mark_labels_stale = lambda *_a, **_k: None  # type: ignore[assignment]


def run_step(operation: str, cypher: list[str], resolved: dict | None = None):
    execution_run.catalog.fetch_query_for_compose = (  # type: ignore[assignment]
        lambda _query_id, _space_id: query_row(operation, cypher)
    )
    state = dict(resolved or {})
    try:
        result = execution_run._execute_query_step("SP", "Q", state)
    except ValueError as exc:
        return exc, state, None
    return None, state, result


ran.clear()
missing["value"] = True
err, state, _result = run_step("update", [UPDATE], {"id": "ID_does_not_exist", "unit_cost": 5})
check(
    "an update that matches nothing says so",
    err is not None and str(err) == execution_run.WRITE_MATCHED_NOTHING and state.get("ok") is False,
)
check("the update was probed", any("_write_matches" in statement for statement in ran))

ran.clear()
missing["value"] = False
err, state, result = run_step("update", [UPDATE], {"id": "ID1", "unit_cost": 5})
check("an update that matches is a success", err is None and isinstance(result, dict))
check(
    "the probe row is not the caller's result",
    result is not None and result.get("records") == [],
)

ran.clear()
missing["value"] = True
err, state, _result = run_step("create", [LINK], {"parent": "A", "child": "ID_does_not_exist", "quantity": 1})
check(
    "a link that matches nothing says so",
    err is not None and str(err) == execution_run.WRITE_MATCHED_NOTHING and state.get("ok") is False,
)
check("a link is not rewritten into a probe", ran and "_write_matches" not in ran[0])

ran.clear()
missing["value"] = False
err, _state, result = run_step(
    "create",
    [LINK],
    {"parent": "A", "child": "B", "quantity": 5, "id__r": "ID1"},
)
check(
    "a link that matches returns the edge",
    err is None and result is not None and result.get("records") == [{"ok_row": True}],
)

ran.clear()
missing["value"] = True
err, _state, result = run_step(
    "create",
    ["MERGE (n:INSTANCE { attributive_label: 'part', id: $id }) RETURN *"],
    {"id": "ID1"},
)
check(
    "creating a record is not reported as a miss",
    err is None and result is not None,
)

ran.clear()
missing["value"] = True
err, _state, result = run_step(
    "read",
    ["MATCH (n:INSTANCE { attributive_label: 'part' }) RETURN n"],
    {},
)
check("a read that matches nothing is still a read", err is None and result is not None)

if failures:
    print(f"{len(failures)} failed")
    sys.exit(1)
print("missed-write: ok")
