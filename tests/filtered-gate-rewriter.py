#!/usr/bin/env python3
"""A filtered-gate edge MERGEs variables an earlier MATCH already bound.

The space rewriter used to insert ``{_pona_space_id: $__pona_space_id}`` into
that MERGE. Neo4j rejects a property map on an already-bound variable, so
``ao.wait.filtered-gate`` failed while the edge was being saved, before any
event ran.

The binding MATCH still carries the space stamp. The MERGE writes the bound
variables as the author wrote them.

No Neo4j. Run from the repo root: ``python tests/filtered-gate-rewriter.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import graph_scope  # noqa: E402

failures: list[str] = []
OWNER = f"{graph_scope.SPACE_PROPERTY}: ${graph_scope.SPACE_PARAMETER}"


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name if not detail else f"{name}: {detail}")


def scoped(statement: str) -> str:
    return graph_scope.scope_cypher(statement)


# The composer MATCHes each existing STEP, then MERGEs the edge between those
# variables. This is the save that ao.wait.filtered-gate performs.
FILTERED_GATE = (
    "MATCH (event:STEP { id: 'step-event' }) "
    "MATCH (decision:STEP { id: 'step-decision' }) "
    "MERGE (event)-[gate:POINTS_TO { id: 'rel-gate', attributive_label: 'next', "
    "condition_type: 'parameter', condition: 'decision =~ \"approved|rejected\"' }]"
    "->(decision)"
)
FILTERED_GATE_SCOPED = (
    "MATCH (event:STEP {"
    + OWNER
    + ",  id: 'step-event' }) "
    "MATCH (decision:STEP {"
    + OWNER
    + ",  id: 'step-decision' }) "
    "MERGE (event)-[gate:POINTS_TO { id: 'rel-gate', attributive_label: 'next', "
    "condition_type: 'parameter', condition: 'decision =~ \"approved|rejected\"' }]"
    "->(decision)"
)

rewritten = scoped(FILTERED_GATE)
check(
    "a filtered-gate MERGE keeps already-bound variables bare",
    rewritten == FILTERED_GATE_SCOPED,
    rewritten,
)
check(
    "the binding MATCH still stamps both endpoints",
    rewritten.count(OWNER) == 2,
    rewritten,
)

MIXED = "MATCH (a:STEP {id: 1}) MERGE (a)-[:POINTS_TO]->(b:STEP {id: 2})"
mixed = scoped(MIXED)
check(
    "a new MERGE endpoint is still stamped",
    mixed
    == "MATCH (a:STEP {"
    + OWNER
    + ", id: 1}) MERGE (a)-[:POINTS_TO]->(b:STEP {"
    + OWNER
    + ", id: 2})",
    mixed,
)

SAME_PATTERN = "MERGE (a:STEP {id: 1})-[:POINTS_TO]->(a)"
same = scoped(SAME_PATTERN)
check(
    "a second use in the same MERGE stays bare",
    same == "MERGE (a:STEP {" + OWNER + ", id: 1})-[:POINTS_TO]->(a)",
    same,
)

CREATED = "MATCH (a:STEP {id: 1}) CREATE (a)-[:POINTS_TO]->(b:STEP {id: 2})"
created = scoped(CREATED)
check(
    "CREATE of an already-bound variable stays bare",
    created
    == "MATCH (a:STEP {"
    + OWNER
    + ", id: 1}) CREATE (a)-[:POINTS_TO]->(b:STEP {"
    + OWNER
    + ", id: 2})",
    created,
)

KEPT = "MATCH (a:STEP {id: 1}) WITH a MERGE (a)-[:POINTS_TO]->(b:STEP {id: 2})"
kept = scoped(KEPT)
check(
    "WITH that keeps the node leaves the later MERGE bare",
    "MERGE (a)-[:POINTS_TO]->(b:STEP {" + OWNER + ", id: 2})" in kept
    and "MERGE (a {" not in kept,
    kept,
)

DROPPED = "MATCH (a:STEP {id: 1}) WITH a.id AS id MERGE (a:STEP {id: id})"
dropped = scoped(DROPPED)
check(
    "WITH that drops the node stamps the new MERGE",
    "MERGE (a:STEP {" + OWNER + ", id: id})" in dropped,
    dropped,
)

PREDICATE = (
    "MATCH (a:STEP {id: 1}) WHERE a.name STARTS WITH 'x' "
    "MERGE (a)-[:POINTS_TO]->(b:STEP {id: 2})"
)
predicate = scoped(PREDICATE)
check(
    "STARTS WITH does not look like a WITH clause",
    "MERGE (a)-[:POINTS_TO]->(b:STEP {" + OWNER + ", id: 2})" in predicate
    and "MERGE (a {" not in predicate,
    predicate,
)

UNION = (
    "MATCH (a:STEP {id: 1}) RETURN a UNION "
    "MATCH (a:STEP {id: 2}) RETURN a"
)
union = scoped(UNION)
check(
    "UNION does not carry a bound name into the next branch",
    "MATCH (a:STEP {" + OWNER + ", id: 2})" in union,
    union,
)

SUBQUERY = (
    "MATCH (a:STEP {id: 1}) WHERE EXISTS { WITH 1 AS x "
    "MATCH (a:STEP {id: 2}) RETURN a } RETURN a"
)
subquery = scoped(SUBQUERY)
check(
    "a subquery WITH does not hide a new node from the stamp",
    "MATCH (a:STEP {" + OWNER + ", id: 2})" in subquery,
    subquery,
)
check(
    "a subquery binding does not leak into the outer MERGE",
    "MERGE (b:STEP {" + OWNER + ", id: 3})"
    in scoped(
        "MATCH (a:STEP {id: 1}) WHERE EXISTS { MATCH (b:STEP {id: 2}) RETURN b } "
        "MERGE (b:STEP {id: 3})"
    ),
)

COMPREHENSION = (
    "MATCH (a:STEP {id: 1}) "
    "WITH [(a)-[:POINTS_TO]->(b:STEP {id: 2}) | b] AS rows "
    "MERGE (b:STEP {id: 3})"
)
comprehension = scoped(COMPREHENSION)
check(
    "a pattern comprehension stamps its new node and does not leak the name",
    "(a)-[:POINTS_TO]->(b:STEP {" + OWNER + ", id: 2})" in comprehension
    and "MERGE (b:STEP {" + OWNER + ", id: 3})" in comprehension,
    comprehension,
)

SEPARATE = "MATCH (a:STEP {id: 1}); MERGE (a:STEP {id: 2})"
separate = scoped(SEPARATE)
check(
    "a later statement does not inherit the previous binding",
    "MERGE (a:STEP {" + OWNER + ", id: 2})" in separate,
    separate,
)

CURRENCY = (
    "MATCH (n:INSTANCE {attributive_label: $al}) WHERE n.`sku` IS NOT NULL "
    "WITH n REMOVE n.`sku` RETURN count(n) AS c"
)
currency = scoped(CURRENCY)
check(
    "WITH n REMOVE still stamps the matched node only",
    "MATCH (n:INSTANCE {" + OWNER + ", attributive_label: $al})" in currency
    and "WITH n REMOVE n.`sku`" in currency,
    currency,
)

KEPT_STAR = "MATCH (a:STEP {id: 1}) WITH * MERGE (a)-[:POINTS_TO]->(b:STEP {id: 2})"
kept_star = scoped(KEPT_STAR)
check(
    "WITH * keeps the bound node bare in the MERGE",
    "MERGE (a)-[:POINTS_TO]->(b:STEP {" + OWNER + ", id: 2})" in kept_star
    and "MERGE (a {" not in kept_star,
    kept_star,
)

UNWOUND = "UNWIND $nodes AS event MERGE (event)-[:POINTS_TO]->(decision:STEP {id: 2})"
unwound = scoped(UNWOUND)
check(
    "UNWIND binds the variable before the MERGE",
    unwound
    == "UNWIND $nodes AS event MERGE (event)-[:POINTS_TO]->(decision:STEP {"
    + OWNER
    + ", id: 2})",
    unwound,
)

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for failure in failures:
        print(f"  {failure}")
    raise SystemExit(1)
print("filtered-gate-rewriter: all checks passed")
