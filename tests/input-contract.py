"""One input contract at every door.

A decision input is discovered with its description and type. A missing value
pauses. An ill-typed or undeclared value is refused before the run is claimed.
A write checks the property type and leaves out a field the caller did not send.
A for/while whose tested name is produced in the body runs the first pass.

No Neo4j. The catalog is a throwaway SQLite file.

Run from the repo root: ``python tests/input-contract.py``.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import (  # noqa: E402
    catalog,
    config,
    execution,
    execution_compose,
    execution_contract,
    execution_loop,
    execution_operation,
    execution_run,
    graph,
    mcp_gateway,
    spaces,
)

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        failures.append(name)


def evaluation(name: str, x, operator: str, y) -> dict:
    return {
        "name": name,
        "collision": "overwrite",
        "group_junction": "AND",
        "groups": [
            {
                "statement_junction": "AND",
                "statements": [{"x": x, "operator": operator, "y": y}],
            }
        ],
    }


def operation_step(step_id: str, spec: dict) -> dict:
    return {
        "id": step_id,
        "kind": "operation",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
        "evaluation": spec,
        "assignments": [],
    }


def package(steps: list[dict]) -> dict:
    return {
        "steps": steps,
        "response_parameters": [],
        "sequence_query_id": "SEQ_CONTRACT",
        "space_id": "SP_TEST",
    }


tmpdir = tempfile.mkdtemp(prefix="pona-flow-input-contract-")
config.catalog_sqlite_path = lambda: Path(tmpdir) / "data.db"  # type: ignore[assignment]


def run(steps: list[dict], params=None, loop: dict | None = None) -> dict:
    body = package(steps)
    if loop:
        body["loop"] = loop
    state_id = catalog.insert_state_package(body, status="inactive", run_start_date=None)
    result = execution.run_execution("SP_TEST", state_id, params=params, trigger="webhook")
    result["_state_id"] = state_id
    return result


def unclaimed(state_id: str) -> bool:
    row = catalog.fetch_state_package(state_id) or {}
    return not str(row.get("run_start_date") or "").strip()


# --- descriptions survive compose and lead the tool schema -----------------

copied = execution_compose._to_step_parameters(
    [
        {
            "name": "sku",
            "is_required": True,
            "value_type": "string",
            "description": "Stock keeping unit",
        }
    ]
)
check("compose keeps a parameter description", copied[0].get("description") == "Stock keeping unit")
schema = mcp_gateway.build_input_schema(copied)
check(
    "the tool schema leads with that description",
    schema["properties"]["sku"]["description"].startswith("Stock keeping unit"),
)
check("the tool schema refuses undeclared names", schema.get("additionalProperties") is False)

# --- a decision input is part of the step, unless an earlier step publishes it

amount_step = operation_step("DECIDE", evaluation("big", "$amount", ">", 100))
execution_contract.attach_decision_inputs([amount_step], {})
amount_param = amount_step["parameters"][0]
check("a decision reads $amount as an input", amount_param["name"] == "amount")
check("that input is required", amount_param["is_required"] is True)
check("an ordered comparison with a number is a number", amount_param["value_type"] == "number")
check(
    "the input carries a description",
    amount_param["description"] == execution_contract.DECISION_INPUT_DESCRIPTION,
)

saved = operation_step("DECIDE", evaluation("big", "$amount", ">", 100))
saved["parameters"] = [
    {
        "name": "amount",
        "is_required": False,
        "value_type": "string",
        "description": "How much the caller meant",
    }
]
execution_contract.attach_decision_inputs([saved], {})
check("an author-saved description is kept", saved["parameters"][0]["description"] == "How much the caller meant")
check("an author-saved type is kept", saved["parameters"][0]["value_type"] == "string")
check("the saved input is not duplicated", len(saved["parameters"]) == 1)

later = operation_step("LATER", evaluation("big", "$amount", ">", 100))
execution_contract.attach_decision_inputs(
    [{"id": "EARLIER", "parameters": []}, later],
    {"EARLIER": ["amount"]},
)
check("a name an earlier step publishes is not asked again", later["parameters"] == [])

sign_off = operation_step("SIGN", evaluation("approved", "$client_sign_off", "=", True))
execution_contract.attach_decision_inputs([sign_off], {})
check(
    "a boolean comparison is a boolean input",
    sign_off["parameters"][0]["value_type"] == "boolean",
)

# --- missing pauses; ill-typed and undeclared are refused before claim ------

missing = run([amount_step], {})
check("a missing decision input pauses", missing.get("status") == "pending")
check("the pause asks for amount", missing.get("parameters", [{}])[0].get("name") == "amount")

cheap = run([amount_step], {"amount": "abc"})
check("abc is not a number", cheap.get("status") == "error" and "not a number" in str(cheap.get("message")))
check("an ill-typed value does not claim the run", unclaimed(cheap["_state_id"]))

text_number = run([amount_step], {"amount": "250"})
check("a numeric string takes the big branch", text_number.get("resolved", {}).get("big") is True)
whole = run([amount_step], {"amount": 250})
check("250 takes the big branch", whole.get("resolved", {}).get("big") is True)

small = run([amount_step], {"amount": 40})
check("40 does not take the big branch", small.get("resolved", {}).get("big") is False)

unsigned = run([sign_off], {})
check("a missing sign-off pauses", unsigned.get("status") == "pending")
check("a missing sign-off does not write the rejection", "approved" not in (unsigned.get("resolved") or {}))
explicit = run([sign_off], {"client_sign_off": False})
check("an explicit false is the false branch", explicit.get("resolved", {}).get("approved") is False)

plain = {
    "id": "S",
    "query_id": "",
    "endpoint": "",
    "parameters": [],
    "next": [],
}
colour = run([plain], {"colour": "red"})
check(
    "an undeclared colour is refused",
    colour.get("status") == "error" and "Undeclared input 'colour'" in str(colour.get("message")),
)
check("an undeclared value does not claim the run", unclaimed(colour["_state_id"]))

blank = run(
    [
        {
            "id": "S",
            "query_id": "Q",
            "endpoint": "",
            "parameters": [{"name": "sku", "is_required": True, "value_type": "string"}],
            "next": [],
        }
    ],
    {"sku": "   "},
)
check("whitespace is missing, so a required sku pauses", blank.get("status") == "pending")
check("whitespace was not stored", "sku" not in (blank.get("resolved") or {}))

# --- ordered text is not a number; two words stay lexical -------------------

try:
    execution_operation.statement_holds(
        {"x": "$amount", "operator": ">", "y": 100}, {"amount": "abc"}
    )
    check("abc greater than 100 is refused", False)
except execution_contract.ContractError as exc:
    check("abc greater than 100 is refused", "not a number" in str(exc))

lexical = execution_operation.statement_holds(
    {"x": "$word", "operator": ">", "y": "apple"}, {"word": "banana"}
)
check("two words still compare as text", lexical is True)

# --- writes: type check, and a field the caller omitted stays out -----------

PART = {
    "price": {"key": "price", "value_type": "number", "is_required": False},
    "name": {"key": "name", "value_type": "string", "is_required": False},
    "sku": {"key": "sku", "value_type": "string", "is_required": True},
}
PERSON = {
    "email": {"key": "email", "value_type": "string", "format": "email", "is_required": True},
}


def contracts_for(label: str) -> dict:
    if label == "Part":
        return PART
    if label == "Person":
        return PERSON
    return {}


UPDATE = (
    "MATCH (n:INSTANCE {attributive_label:'Part'})\n"
    "SET n.price = $price, n.name = $name\n"
    "RETURN n"
)
rewritten, neo, updates = execution_contract.prepare_statement(
    UPDATE, {"price": "11"}, contracts_for, "update"
)
check("an omitted name is left out of SET", "n.name" not in rewritten and "n.price = $price" in rewritten)
check("a numeric string is stored as a number", updates.get("price") == 11 and neo.get("price") == 11)
check("the omitted name is not written into the run", "name" not in updates)

rewritten_int, _, updates_int = execution_contract.prepare_statement(
    UPDATE, {"price": 11}, contracts_for, "update"
)
check("11 stays a number", updates_int.get("price") == 11 and "n.name" not in rewritten_int)

try:
    execution_contract.prepare_statement(UPDATE, {"price": "cheap"}, contracts_for, "update")
    check("cheap is refused for a number property", False)
except execution_contract.ContractError as exc:
    check("cheap is refused for a number property", "price is not a number" in str(exc))

CREATE = "CREATE (n:INSTANCE {attributive_label:'Part', sku:$sku, price:$price})"
created, _, _ = execution_contract.prepare_statement(CREATE, {"sku": "A-1"}, contracts_for, "create")
check("an omitted optional is left out of CREATE", "price" not in created and "sku:$sku" in created.replace(" ", ""))

try:
    execution_contract.prepare_statement(CREATE, {}, contracts_for, "create")
    check("a missing required property is refused", False)
except execution_contract.ContractError as exc:
    check("a missing required property is refused", "sku is required" in str(exc))

execution_contract._regex_cache = None  # type: ignore[attr-defined]
catalog.list_regex_patterns()
execution_contract._regex_cache = None  # type: ignore[attr-defined]
try:
    execution_contract.prepare_statement(
        "CREATE (n:INSTANCE {attributive_label:'Person', email:$email})",
        {"email": "not-an-email"},
        contracts_for,
        "create",
    )
    check("a bad email is refused", False)
except execution_contract.ContractError as exc:
    check("a bad email is refused", "email" in str(exc).lower())

good_email, email_neo, _ = execution_contract.prepare_statement(
    "CREATE (n:INSTANCE {attributive_label:'Person', email:$email})",
    {"email": "a@example.com"},
    contracts_for,
    "create",
)
check("a real email is kept", email_neo.get("email") == "a@example.com" and "email" in good_email)

expr = "MATCH (n:INSTANCE {attributive_label:'Hero'})\nSET n.hp = n.hp - toInteger($damage)\nRETURN n"
kept, expr_neo, _ = execution_contract.prepare_statement(expr, {}, contracts_for, "update")
check("an expression assignment is not rewritten", "toInteger($damage)" in kept)
check("an unbound expression parameter is empty only for Neo4j", expr_neo.get("damage") == "")

# --- schema contracts come from SQLite, not the graph ------------------------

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
                            "name": "price",
                            "value_type": "number",
                            "is_required": False,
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


_orig_connect = spaces.connect_sqlite_for_space
_orig_column = spaces.entities_node_label_column
_orig_cypher = graph.run_cypher_for_space
spaces.connect_sqlite_for_space = lambda space_id: _KeepOpen(schema_db)  # type: ignore[assignment]
spaces.entities_node_label_column = lambda conn: "node_label"  # type: ignore[assignment]
spaces_called = {"n": 0}


def _refuse_graph(*_args, **_kwargs):
    spaces_called["n"] += 1
    raise AssertionError("schema lookup must not query Neo4j")


graph.run_cypher_for_space = _refuse_graph  # type: ignore[assignment]
try:
    found = graph.schema_property_contracts("SP_TEST", "Part")
    check("the price contract is read from SQLite", found.get("price", {}).get("value_type") == "number")
    check("a missing schema does not query the graph", graph.schema_property_contracts("SP_TEST", "Missing") == {})
    check("schema lookup did not touch Neo4j", spaces_called["n"] == 0)
finally:
    spaces.connect_sqlite_for_space = _orig_connect  # type: ignore[assignment]
    spaces.entities_node_label_column = _orig_column  # type: ignore[assignment]
    graph.run_cypher_for_space = _orig_cypher  # type: ignore[assignment]

# --- compose publishes the decision input on a saved sequence ----------------

_orig_entities = execution_compose._load_step_entities
_orig_adjacency = execution_compose._load_step_adjacency
_orig_fetch = catalog.fetch_query_for_compose


def compose_decision() -> dict:
    entities = {
        "D": {
            "attributive_label": "DECIDE",
            "payload": {
                "kind": "operation",
                "evaluation": evaluation("big", "$amount", ">", 100),
                "assignments": [],
            },
            "parameters": [
                {
                    "name": "note",
                    "is_required": False,
                    "value_type": "string",
                    "description": "A note for the operator",
                }
            ],
        }
    }
    row = {
        "id": "SEQ",
        "name": "Decide",
        "kind": "sequence",
        "operation": "read",
        "cypher": ["MATCH (s:STEP { attributive_label: 'DECIDE' }) RETURN s"],
        "parameters": [],
        "runtime_enabled": 1,
        "triggerable": 1,
        "suspended": 0,
        "loop_config": {},
    }
    execution_compose._load_step_entities = lambda space_id: entities  # type: ignore[assignment]
    execution_compose._load_step_adjacency = lambda space_id, ents=None: {}  # type: ignore[assignment]
    catalog.fetch_query_for_compose = lambda qid, space_id: row if qid == "SEQ" else None  # type: ignore[assignment]
    return execution_compose.compose_execution_package("SP_TEST", "SEQ")


try:
    composed = compose_decision()
    facing = {
        str(param.get("name")): param
        for param in execution_compose.caller_facing_parameters(composed)
    }
    check("discovery lists the decision input", "amount" in facing)
    check("discovery keeps the author's description", facing["note"]["description"] == "A note for the operator")
    check(
        "discovery describes the decision input",
        facing["amount"]["description"] == execution_contract.DECISION_INPUT_DESCRIPTION,
    )
    check("discovery types the decision input as a number", facing["amount"]["value_type"] == "number")
finally:
    execution_compose._load_step_entities = _orig_entities  # type: ignore[assignment]
    execution_compose._load_step_adjacency = _orig_adjacency  # type: ignore[assignment]
    catalog.fetch_query_for_compose = _orig_fetch  # type: ignore[assignment]

# --- a for/while that reads a body alias plays the first pass ---------------

cycle = {
    "B": {"id": "B", "next": [{"id": "C", "condition_parameter": ""}]},
    "C": {
        "id": "C",
        "next": [
            {"id": "B", "condition_parameter": ""},
            {"id": "D", "condition_parameter": ""},
        ],
    },
    "D": {"id": "D", "next": []},
}
analyzed = execution_loop.analyze_loop(
    cycle,
    {"type": "for_while", "condition": {"parameter": "hp", "operator": ">", "value": 0}},
    "B",
    {"hp": "C"},
)
check("the loop remembers that the body produces hp", analyzed.get("condition_source") == "C")
check(
    "the first pass runs before hp exists",
    execution_run._should_enter_loop_body(analyzed, {}, {}) is True,
)
unbound = execution_loop.analyze_loop(
    cycle,
    {"type": "for_while", "condition": {"parameter": "hp", "operator": ">", "value": 0}},
    "B",
    {},
)
try:
    execution_run._should_enter_loop_body(unbound, {}, {})
    check("an unbound loop name with no source is refused", False)
except ValueError as exc:
    check("an unbound loop name with no source is refused", "hp has no value yet" in str(exc))

_orig_execute = execution_run._execute_step
passes = {"n": 0}


def fake_execute(space_id: str, step: dict, resolved: dict) -> dict:
    if step.get("id") != "C":
        return {}
    passes["n"] += 1
    return {"records": [{"hp": 5 if passes["n"] == 1 else 0}]}


execution_run._execute_step = fake_execute  # type: ignore[assignment]
try:
    played = run(
        [
            {"id": "B", "query_id": "QB", "endpoint": "", "parameters": [], "next": [{"id": "C", "condition_parameter": ""}]},
            {
                "id": "C",
                "query_id": "QC",
                "endpoint": "",
                "parameters": [],
                "next": [
                    {"id": "B", "condition_parameter": ""},
                    {"id": "D", "condition_parameter": ""},
                ],
            },
            {"id": "D", "query_id": "QD", "endpoint": "", "parameters": [], "next": []},
        ],
        {},
        loop={
            "type": "for_while",
            "max_iterations": 10,
            "condition": {"parameter": "hp", "operator": ">", "value": 0},
            "condition_source": "C",
            "back_edge": {"from": "C", "to": "B"},
            "body": ["B", "C"],
        },
    )
    trace = [entry.get("step_id") for entry in played.get("executed") or []]
    check("the loop plays until hp is gone", played.get("status") == "inactive" and trace == ["B", "C", "B", "C", "D"])
finally:
    execution_run._execute_step = _orig_execute  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} check(s) failed:")
    for name in failures:
        print(f"  - {name}")
    sys.exit(1)
print("All checks passed.")
