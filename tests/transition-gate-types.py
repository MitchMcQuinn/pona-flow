"""
Cypher, implicit, and query transition gates are refused, and they do not fire.

Only a parameter gate is evaluated. The other types used to be saved and then
composed as unconditional edges, so the step behind the gate always ran
(DEF-game-designer-004). Saving one is now an error, and a gate already stored
is left out of the composed package.

Run: ``python tests/transition-gate-types.py`` from the repo root.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import (  # noqa: E402
    catalog,
    chat_fields,
    config,
    execution,
    packages,
    transition_gate,
)

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def _problems(condition_type: str, condition: str = "false") -> list[str]:
    return chat_fields.payload_problems(
        "create_transition",
        {
            "from_step": "start",
            "to_step": "never",
            "condition_type": condition_type,
            "condition": condition,
        },
    )


# --- chat field schema no longer offers the unevaluated types ---------------
spec = chat_fields.spec_for(
    "create_transition",
    {"from_step": "start", "to_step": "never"},
)
enum = spec["fields"]["condition_type"]["enum"]
check("chat schema offers null and parameter", enum == ("null", "parameter"))
check("chat schema does not offer cypher", "cypher" not in enum)
check("chat schema does not offer implicit", "implicit" not in enum)
check("chat schema does not offer query", "query" not in enum)

for kind in ("cypher", "implicit", "query"):
    problems = _problems(kind)
    check(
        f"chat refuses condition_type {kind}",
        any("condition_type" in problem and "not evaluated" in problem for problem in problems),
    )

check("chat accepts a parameter gate", _problems("parameter", "$never_set") == [])
check("chat accepts an unconditional edge", _problems("null", "") == [])
check(
    "a parameter gate still requires its condition",
    any("payload.condition" in problem for problem in _problems("parameter", "")),
)

for kind in ("cypher", "implicit", "query"):
    try:
        transition_gate.require_authorable_condition_type(kind)
        refused = False
    except ValueError as exc:
        refused = "not evaluated" in str(exc)
    check(f"apply refuses condition_type {kind}", refused)
check(
    "apply accepts parameter",
    transition_gate.require_authorable_condition_type("parameter") == "parameter",
)


# --- the save path rejects the composed statements before any write ---------
# Exact composer output for a STEP transition whose condition_type is cypher.
CYPHER_GATE = (
    "MATCH (start:STEP { id: 'step-start' }) MATCH (never:STEP { id: 'step-never' }) "
    "MERGE (start)-[rel1:POINTS_TO { attributive_label: 'next', id: 'rel-1', "
    "condition_type: 'cypher', condition: 'rand() < 0.0' }]->(never) RETURN *"
)
PARAMETER_GATE = CYPHER_GATE.replace("condition_type: 'cypher'", "condition_type: 'parameter'").replace(
    "rand() < 0.0", "$never_set"
)
STEP_INSERT = (
    "INSERT INTO entities (id, node_label, common_label, parameters, payload, "
    "creation_date, modified_date) VALUES ('rel-1', 'STEP', 'next', '[]', "
    "'{\"condition_type\":\"implicit\",\"condition\":\"only when the moon is made of cheese\"}', "
    "datetime('now'), datetime('now'));"
)
STEP_UPDATE = (
    "UPDATE entities SET payload = "
    "'{\"condition_type\":\"query\",\"condition\":\"ID_does_not_exist\"}', "
    "modified_date = datetime('now') WHERE id = 'rel-1';"
)
SCHEMA_INSERT = (
    "INSERT INTO entities (id, node_label, common_label, parameters, payload, "
    "creation_date, modified_date) VALUES ('rel-schema', 'SCHEMA', 'works_at', '[]', "
    "'{\"condition_type\":\"cypher\",\"condition\":\"EXISTS { MATCH (n:INSTANCE) }\"}', "
    "datetime('now'), datetime('now'));"
)
STEP_BODY = (
    "INSERT INTO entities (id, node_label, common_label, parameters, payload, "
    "creation_date, modified_date) VALUES ('step-1', 'STEP', 'call_out', '[]', "
    "'{\"kind\":\"http\",\"body\":{\"condition_type\":\"cypher\"}}', "
    "datetime('now'), datetime('now'));"
)
EXISTS_GATE = (
    "MATCH (s:STEP { id: 's' }) MATCH (t:STEP { id: 't' }) "
    "MERGE (s)-[r:POINTS_TO { id: 'rel-exists', condition_type: 'cypher', "
    "condition: 'EXISTS { MATCH (n:INSTANCE {attributive_label: \\'no_such\\'}) }' }]->(t)"
)

check("cypher MERGE is an unevaluated gate", transition_gate.unevaluated_type_in_statement(CYPHER_GATE) == "cypher")
check("EXISTS predicate is an unevaluated gate", transition_gate.unevaluated_type_in_statement(EXISTS_GATE) == "cypher")
check("parameter MERGE is allowed", transition_gate.unevaluated_type_in_statement(PARAMETER_GATE) is None)
check("implicit entity insert is refused", transition_gate.unevaluated_type_in_statement(STEP_INSERT) == "implicit")
check("query entity update is refused", transition_gate.unevaluated_type_in_statement(STEP_UPDATE) == "query")
check("SCHEMA relationship condition is not a transition", transition_gate.unevaluated_type_in_statement(SCHEMA_INSERT) is None)
check("a STEP body that mentions the key is not a gate", transition_gate.unevaluated_type_in_statement(STEP_BODY) is None)

try:
    packages.execute_create_package("SP_TEST", [CYPHER_GATE], [STEP_INSERT])
    saved = False
except ValueError as exc:
    saved = "not evaluated" in str(exc)
check("execute-create refuses before writing", saved)

ran_read: list[list[str]] = []
original_run = packages._run_cypher_list


def _fake_run(space_id: str, statements: list[str], params: dict) -> list[dict]:
    ran_read.append(list(statements))
    return []


packages._run_cypher_list = _fake_run
try:
    packages.execute_mutation_package("SP_TEST", [CYPHER_GATE], [], operation="read")
    check("a read may mention a stored cypher condition", ran_read == [[CYPHER_GATE]])
    try:
        packages.execute_mutation_package("SP_TEST", [CYPHER_GATE], [], operation="update")
        updated = False
    except ValueError as exc:
        updated = "not evaluated" in str(exc) and ran_read == [[CYPHER_GATE]]
    check("an update that saves a cypher gate is refused", updated)
finally:
    packages._run_cypher_list = original_run


# --- compose does not turn an unevaluated gate into an unconditional edge ---
adjacency = {
    "start": [
        {"target": "cypher0", "condition_type": "cypher", "condition": "EXISTS { MATCH (n:INSTANCE {attributive_label: 'no_such_type_anywhere'}) }"},
        {"target": "cypher1", "condition_type": "cypher", "condition": "false"},
        {"target": "implicit2", "condition_type": "implicit", "condition": "only when the moon is made of cheese"},
        {"target": "query3", "condition_type": "query", "condition": "ID_does_not_exist"},
        {"target": "parameter4", "condition_type": "parameter", "condition": "$never_set"},
        {"target": "always", "condition_type": "null", "condition": ""},
        {"target": "rand", "condition_type": "cypher", "condition": "rand() < 0.0"},
    ]
}
built = execution._build_step("start", {"payload": {}}, adjacency)
by_target = {transition["id"]: transition for transition in built["next"]}
check("cypher EXISTS gate is not composed", "cypher0" not in by_target)
check("cypher false gate is not composed", "cypher1" not in by_target)
check("implicit gate is not composed", "implicit2" not in by_target)
check("query gate is not composed", "query3" not in by_target)
check("rand() gate is not composed", "rand" not in by_target)
check("parameter gate is still composed", by_target["parameter4"]["condition_parameter"] == "never_set")
check("null edge still always follows", by_target["always"]["condition_parameter"] == "")


def _noop(step_id: str, transitions: list[dict] | None = None) -> dict:
    return {
        "id": step_id,
        "query_id": "",
        "endpoint": "",
        "headers": {},
        "body": {},
        "parameters": [],
        "next": transitions or [],
    }


tmpdir = tempfile.mkdtemp(prefix="pona-flow-transition-gate-")
tmp_db = Path(tmpdir) / "data.db"
original_path = config.catalog_sqlite_path
config.catalog_sqlite_path = lambda: tmp_db  # type: ignore[assignment]
try:
    package = {
        "steps": [
            _noop("start", built["next"]),
            _noop("cypher0"),
            _noop("cypher1"),
            _noop("implicit2"),
            _noop("query3"),
            _noop("parameter4"),
            _noop("always"),
            _noop("rand"),
        ],
        "response_parameters": [],
        "sequence_query_id": "SEQ_GATES",
        "space_id": "SP_TEST",
    }
    state_id = catalog.insert_state_package(package, status="inactive", run_start_date=None)
    result = execution.run_execution("SP_TEST", state_id, params={})
    visited = {entry["step_id"] for entry in result.get("executed") or []}
    check(
        "a run follows the unconditional edge and holds every unevaluated gate",
        visited == {"start", "always"},
    )
finally:
    config.catalog_sqlite_path = original_path  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("All transition gate checks passed.")
