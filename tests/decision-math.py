"""
Diagnostic test for decision-step add and subtract.

A decision assignment can change a number by a literal amount. Append still
concatenates strings and does not add numbers. Compare-and-set writes still
work. An add or subtract key is a required number input unless an earlier step
already published it.

No Neo4j. The run uses a throwaway catalog SQLite file.

Run: ``python tests/decision-math.py`` from the repo root.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import (  # noqa: E402
    catalog,
    config,
    execution,
    execution_contract,
    execution_operation,
)

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}")
    if not condition:
        failures.append(name)


def evaluation(name="ready", collision="overwrite") -> dict[str, Any]:
    return {
        "name": name,
        "collision": collision,
        "group_junction": "AND",
        "groups": [
            {
                "statement_junction": "AND",
                "statements": [{"x": 1, "operator": "=", "y": 1}],
            }
        ],
    }


def step(assignments=None, spec=None) -> dict[str, Any]:
    return {
        "id": "OP",
        "query_id": "",
        "kind": "operation",
        "evaluation": spec or evaluation(),
        "assignments": assignments or [],
    }


def apply_to(resolved, assignments=None, spec=None) -> bool:
    return execution_operation.apply(step(assignments, spec), resolved)


try:
    added = {"hp": 100}
    apply_to(
        added,
        [{"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "add"}],
    )
    check("add raises hp by the assignment amount", added.get("hp") == 125)

    subtracted = {"hp": 100}
    apply_to(
        subtracted,
        [{"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "subtract"}],
    )
    check("subtract lowers hp by the assignment amount", subtracted.get("hp") == 75)

    text_hp = {"hp": "100"}
    apply_to(
        text_hp,
        [{"when": "always", "type": "number", "key": "hp", "value": 10, "collision": "add"}],
    )
    check("add accepts a numeric string already in the run", text_hp.get("hp") == 110)

    floats = {"gold": 1.5}
    apply_to(
        floats,
        [{"when": "always", "type": "number", "key": "gold", "value": 0.5, "collision": "add"}],
    )
    check("add keeps a fractional total", floats.get("gold") == 2.0)

    missing = {}
    missing_failed = False
    try:
        apply_to(
            missing,
            [{"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "subtract"}],
        )
    except ValueError as exc:
        missing_failed = "hp has no value" in str(exc)
    check("subtract refuses a missing key", missing_failed)
    check("a refused subtract writes nothing", "hp" not in missing)

    flagged = {"hp": True}
    bool_failed = False
    try:
        apply_to(
            flagged,
            [{"when": "always", "type": "number", "key": "hp", "value": 1, "collision": "add"}],
        )
    except ValueError as exc:
        bool_failed = "not a number" in str(exc)
    check("add refuses a boolean current value", bool_failed)
    check("a refused add leaves the boolean", flagged.get("hp") is True)

    words = {"hp": "full"}
    text_failed = False
    try:
        apply_to(
            words,
            [{"when": "always", "type": "number", "key": "hp", "value": 1, "collision": "add"}],
        )
    except ValueError as exc:
        text_failed = "not a number" in str(exc)
    check("add refuses a non-numeric string", text_failed)

    typed = {"hp": 10}
    type_failed = False
    try:
        apply_to(
            typed,
            [{"when": "always", "type": "string", "key": "hp", "value": "1", "collision": "add"}],
        )
    except ValueError as exc:
        type_failed = "number assignment" in str(exc)
    check("add refuses a string assignment", type_failed)
    check("a refused typed add leaves hp", typed.get("hp") == 10)

    skipped = {"hp": 100, "ready": False}
    apply_to(
        skipped,
        [{"when": "false", "type": "number", "key": "hp", "value": 25, "collision": "subtract"}],
        evaluation(),
    )
    check("an unmatched subtract leaves hp", skipped.get("hp") == 100)

    appended = {"label": "Hi"}
    apply_to(
        appended,
        [{"when": "always", "type": "string", "key": "label", "value": "!", "collision": "append"}],
    )
    check("append still concatenates strings", appended.get("label") == "Hi!")

    wrapped = {"hp": 100}
    apply_to(
        wrapped,
        [{"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "append"}],
    )
    check("append still wraps a number instead of adding", wrapped.get("hp") == [100, 25])

    overwritten = {"hp": 100, "priority_level": "Low"}
    apply_to(
        overwritten,
        [
            {"when": "always", "type": "number", "key": "hp", "value": 40, "collision": "overwrite"},
            {"when": "true", "type": "string", "key": "priority_level", "value": "High"},
        ],
    )
    check("overwrite still replaces a number", overwritten.get("hp") == 40)
    check("compare-and-set still writes the matching assignment", overwritten.get("priority_level") == "High")

    eval_add = False
    try:
        apply_to({}, spec=evaluation(collision="add"))
    except ValueError as exc:
        eval_add = "overwrite, skip, append, or sequence" in str(exc)
    check("the evaluation collision still refuses add", eval_add)

    math_step = {
        "id": "DECIDE",
        "kind": "operation",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
        "evaluation": evaluation("hurt"),
        "assignments": [
            {"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "subtract"}
        ],
    }
    execution_contract.attach_decision_inputs([math_step], {"DECIDE": ["ok", "hurt", "hp"]})
    hp_param = next((param for param in math_step["parameters"] if param.get("name") == "hp"), None)
    check("subtract asks for hp even though the step writes hp", hp_param is not None)
    check("that hp input is a required number", bool(hp_param) and hp_param.get("value_type") == "number" and hp_param.get("is_required") is True)

    later = {
        "id": "LATER",
        "kind": "operation",
        "query_id": "",
        "parameters": [],
        "evaluation": evaluation("hurt"),
        "assignments": [
            {"when": "always", "type": "number", "key": "hp", "value": 5, "collision": "add"}
        ],
    }
    execution_contract.attach_decision_inputs(
        [{"id": "EARLIER", "parameters": []}, later],
        {"EARLIER": ["hp"], "LATER": ["ok", "hurt", "hp"]},
    )
    check("a name an earlier step publishes is not asked again", later["parameters"] == [])

    overwrite_step = {
        "id": "SET",
        "kind": "operation",
        "parameters": [],
        "evaluation": evaluation("ready"),
        "assignments": [
            {"when": "always", "type": "number", "key": "hp", "value": 100, "collision": "overwrite"}
        ],
    }
    execution_contract.attach_decision_inputs([overwrite_step], {"SET": ["ok", "ready", "hp"]})
    check("overwrite still does not ask for the key it writes", overwrite_step["parameters"] == [])

    tmpdir = tempfile.mkdtemp(prefix="pona-flow-decision-math-")
    config.catalog_sqlite_path = lambda: Path(tmpdir) / "data.db"  # type: ignore[assignment]

    def run(steps: list[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
        package = {
            "steps": steps,
            "response_parameters": [],
            "sequence_query_id": "SEQ_MATH",
            "space_id": "SP_TEST",
        }
        state_id = catalog.insert_state_package(package, status="inactive", run_start_date=None)
        result = execution.run_execution("SP_TEST", state_id, params=params, trigger="webhook")
        result["_state_id"] = state_id
        return result

    runnable = {
        **math_step,
        "endpoint": "",
        "parameters": [],
        "next": [],
    }
    execution_contract.attach_decision_inputs([runnable], {"DECIDE": ["ok", "hurt", "hp"]})
    missing_run = run([runnable], {})
    check("a missing hp pauses the run", missing_run.get("status") == "pending")

    hurt = run(
        [
            {
                **math_step,
                "parameters": [
                    {
                        "name": "hp",
                        "is_required": True,
                        "value_type": "number",
                    }
                ],
                "next": [],
            }
        ],
        {"hp": 100},
    )
    check("run finishes after subtract", hurt.get("status") == "inactive")
    check("run stored hp after subtract", hurt.get("resolved", {}).get("hp") == 75)

    healed = run(
        [
            {
                "id": "OP",
                "query_id": "",
                "kind": "operation",
                "endpoint": "",
                "parameters": [
                    {
                        "name": "hp",
                        "is_required": True,
                        "value_type": "number",
                    }
                ],
                "evaluation": evaluation("healed"),
                "assignments": [
                    {"when": "always", "type": "number", "key": "hp", "value": 25, "collision": "add"}
                ],
                "next": [],
            }
        ],
        {"hp": 50},
    )
    check("run stored hp after add", healed.get("resolved", {}).get("hp") == 75)

    kept = run(
        [
            {
                "id": "OP",
                "query_id": "",
                "kind": "operation",
                "endpoint": "",
                "parameters": [],
                "evaluation": evaluation("ok_flag"),
                "assignments": [
                    {"when": "true", "type": "string", "key": "priority_level", "value": "High"}
                ],
                "next": [],
            }
        ]
    )
    check("compare-and-set still runs", kept.get("resolved", {}).get("priority_level") == "High")
except Exception as exc:  # pragma: no cover - keep the summary honest
    check(f"unexpected error: {exc}", False)

print()
if failures:
    print(f"{len(failures)} failed:")
    for name in failures:
        print(f"  - {name}")
    sys.exit(1)
print("All decision-math checks passed.")
