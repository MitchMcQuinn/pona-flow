"""
Diagnostic test for a chance STEP.

A chance step rolls dice or draws a percent and writes the result into the run.
Percent writes true or false. Dice writes the total. A $parameter for percent,
count, or sides is a required number unless an earlier step published it.

No Neo4j. The run uses a throwaway catalog SQLite file.

Run: ``python tests/chance-step.py`` from the repo root.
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
    execution_chance,
    execution_compose,
    execution_contract,
)

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}")
    if not condition:
        failures.append(name)


class FixedRng:
    def __init__(self, values: list[int]) -> None:
        self.values = list(values)

    def randint(self, low: int, high: int) -> int:
        value = self.values.pop(0)
        if value < low or value > high:
            raise AssertionError(f"{value} is outside {low}..{high}")
        return value


resolved: dict[str, Any] = {}
hit = execution_chance.apply(
    {"mode": "percent", "name": "ambush", "percent": 30, "collision": "overwrite"},
    resolved,
    rng=FixedRng([30]),
)
check("percent 30 hits on a draw of 30", hit is True and resolved.get("ambush") is True)

miss: dict[str, Any] = {}
execution_chance.apply(
    {"mode": "percent", "name": "ambush", "percent": 30},
    miss,
    rng=FixedRng([31]),
)
check("percent 30 misses on a draw of 31", miss.get("ambush") is False)

never: dict[str, Any] = {}
execution_chance.apply(
    {"mode": "percent", "name": "ambush", "percent": 0},
    never,
    rng=FixedRng([1]),
)
check("percent 0 never hits", never.get("ambush") is False)

always: dict[str, Any] = {}
execution_chance.apply(
    {"mode": "percent", "name": "ambush", "percent": 100},
    always,
    rng=FixedRng([100]),
)
check("percent 100 always hits", always.get("ambush") is True)

dice: dict[str, Any] = {}
total = execution_chance.apply(
    {"mode": "dice", "name": "d20", "count": 2, "sides": 6},
    dice,
    rng=FixedRng([3, 5]),
)
check("two d6 write the total", total == 8 and dice.get("d20") == 8)

from_param: dict[str, Any] = {"odds": 40}
execution_chance.apply(
    {"mode": "percent", "name": "ambush", "percent": "$odds"},
    from_param,
    rng=FixedRng([40]),
)
check("percent can read a $parameter", from_param.get("ambush") is True)

bad_percent = False
try:
    execution_chance.apply({"mode": "percent", "name": "ambush", "percent": 140}, {})
except ValueError as exc:
    bad_percent = "0 to 100" in str(exc)
check("percent above 100 is refused", bad_percent)

missing = False
try:
    execution_chance.apply({"mode": "percent", "name": "ambush", "percent": "$odds"}, {})
except ValueError as exc:
    missing = "has no value" in str(exc)
check("a missing percent parameter is refused", missing)

composed = execution._build_step(
    "CHANCE",
    {
        "payload": {
            "kind": "chance",
            "mode": "dice",
            "name": "d20",
            "count": 1,
            "sides": 20,
            "collision": "overwrite",
        },
        "parameters": [],
    },
    {},
)
check("compose emits chance kind", composed.get("kind") == "chance")
check("compose keeps dice sides", composed.get("sides") == 20)
names = execution_compose._step_return_aliases(
    {"kind": "chance", "name": "d20"}, lambda qid: None
)
check("compose publishes ok and the result name", names == ["ok", "d20"])

chance_step = {
    "id": "CHANCE",
    "kind": "chance",
    "query_id": "",
    "endpoint": "",
    "parameters": [],
    "next": [],
    "mode": "percent",
    "name": "ambush",
    "percent": "$odds",
    "collision": "overwrite",
}
execution_contract.attach_decision_inputs([chance_step], {"CHANCE": ["ok", "ambush"]})
odds = next((param for param in chance_step["parameters"] if param.get("name") == "odds"), None)
check("a $percent is a required number input", bool(odds) and odds.get("value_type") == "number" and odds.get("is_required") is True)

later = {
    "id": "LATER",
    "kind": "chance",
    "parameters": [],
    "mode": "dice",
    "name": "d20",
    "count": 1,
    "sides": "$sides",
}
execution_contract.attach_decision_inputs(
    [{"id": "EARLIER", "parameters": []}, later],
    {"EARLIER": ["sides"], "LATER": ["ok", "d20"]},
)
check("a name an earlier step publishes is not asked again", later["parameters"] == [])

tmpdir = tempfile.mkdtemp(prefix="pona-flow-chance-step-")
config.catalog_sqlite_path = lambda: Path(tmpdir) / "data.db"  # type: ignore[assignment]


def run(steps: list[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
    package = {
        "steps": steps,
        "response_parameters": [],
        "sequence_query_id": "SEQ_CHANCE",
        "space_id": "SP_TEST",
    }
    state_id = catalog.insert_state_package(package, status="inactive", run_start_date=None)
    result = execution.run_execution("SP_TEST", state_id, params=params, trigger="webhook")
    result["_state_id"] = state_id
    return result


original_apply = execution_chance.apply


def seeded_apply(step: dict[str, Any], resolved_map: dict[str, Any], rng: Any = None) -> Any:
    mode = str(step.get("mode") or "")
    values = [30] if mode == "percent" else [4, 6]
    return original_apply(step, resolved_map, rng=FixedRng(values))


execution_chance.apply = seeded_apply  # type: ignore[assignment]
try:
    percent_run = run(
        [
            {
                "id": "CHANCE",
                "kind": "chance",
                "query_id": "",
                "endpoint": "",
                "parameters": [],
                "next": [],
                "mode": "percent",
                "name": "ambush",
                "percent": 30,
                "collision": "overwrite",
            }
        ]
    )
    check("percent run finishes", percent_run.get("status") == "inactive")
    check("percent run writes true on a draw of 30", percent_run.get("resolved", {}).get("ambush") is True)
    check(
        "percent run records the chance kind",
        any(entry.get("kind") == "chance" for entry in percent_run.get("executed") or []),
    )

    dice_run = run(
        [
            {
                "id": "DICE",
                "kind": "chance",
                "query_id": "",
                "endpoint": "",
                "parameters": [],
                "next": [],
                "mode": "dice",
                "name": "damage",
                "count": 2,
                "sides": 6,
                "collision": "overwrite",
            }
        ]
    )
    check("dice run writes the total", dice_run.get("resolved", {}).get("damage") == 10)

    asked = {
        "id": "CHANCE",
        "kind": "chance",
        "query_id": "",
        "endpoint": "",
        "parameters": [],
        "next": [],
        "mode": "percent",
        "name": "ambush",
        "percent": "$odds",
        "collision": "overwrite",
    }
    execution_contract.attach_decision_inputs([asked], {"CHANCE": ["ok", "ambush"]})
    pending = run([asked], {})
    check("a missing odds parameter pauses the run", pending.get("status") == "pending")
    filled = run([asked], {"odds": 30})
    check("a supplied odds parameter finishes", filled.get("status") == "inactive")
    check("the supplied odds still write the chance", filled.get("resolved", {}).get("ambush") is True)
finally:
    execution_chance.apply = original_apply  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} failed:")
    for name in failures:
        print(f"  - {name}")
    sys.exit(1)
print("All chance-step checks passed.")
