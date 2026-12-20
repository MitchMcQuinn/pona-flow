"""
Diagnostic test: a conditional link written as ``$paramName`` still branches.

The workbench hint is ``$paramName from an earlier step's response``. Compose
and the executor must treat that form as the bare evaluation name, including
when a stored EXECUTION package still carries the leading ``$``.

No Neo4j. Catalog is a throwaway SQLite DB.

Run: ``python tests/conditional-link-compose.py`` from the repo root.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Engine.server import catalog, config, execution  # noqa: E402

failures: list[str] = []


def check(name: str, condition: bool) -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}")
    if not condition:
        failures.append(name)


adjacency = {
    "decide": [
        {
            "target": "publish",
            "condition_type": "parameter",
            "condition": "$approved",
            "condition_expected": True,
        },
        {
            "target": "revise",
            "condition_type": "parameter",
            "condition": "$approved",
            "condition_expected": False,
        },
    ]
}
built = execution._build_step("decide", {"payload": {}}, adjacency)
by_target = {t["id"]: t for t in built["next"]}
check(
    "$approved composes to the bare evaluation name on the true branch",
    by_target["publish"]["condition_parameter"] == "approved",
)
check(
    "$approved composes to the bare evaluation name on the false branch",
    by_target["revise"]["condition_parameter"] == "approved",
)
check("true branch still expects True", by_target["publish"].get("condition_expected") is True)
check("false branch still expects False", by_target["revise"].get("condition_expected") is False)


def _noop_step(step_id: str, transitions: list[dict] | None = None) -> dict:
    return {
        "id": step_id,
        "query_id": "",
        "endpoint": "",
        "headers": {},
        "body": {},
        "parameters": [],
        "next": transitions or [],
    }


def _package(condition_parameter: str) -> dict:
    return {
        "steps": [
            _noop_step(
                "decide",
                [
                    {
                        "id": "publish",
                        "condition_parameter": condition_parameter,
                        "condition_expected": True,
                    },
                    {
                        "id": "revise",
                        "condition_parameter": condition_parameter,
                        "condition_expected": False,
                    },
                ],
            ),
            _noop_step("publish"),
            _noop_step("revise"),
        ],
        "response_parameters": [],
        "sequence_query_id": "SEQ_COND_LINK",
        "space_id": "SP_TEST",
    }


tmpdir = tempfile.mkdtemp(prefix="pona-flow-cond-link-")
tmp_db = Path(tmpdir) / "data.db"
_original_path = config.catalog_sqlite_path
config.catalog_sqlite_path = lambda: tmp_db  # type: ignore[assignment]

try:
    for written in ("approved", "$approved"):
        state_id = catalog.insert_state_package(
            _package(written), status="inactive", run_start_date=None
        )
        taken = execution.run_execution(
            "SP_TEST", state_id, params={"approved": True}
        )
        visited = {e["step_id"] for e in taken.get("executed") or []}
        check(
            f"{written}=true follows publish",
            visited == {"decide", "publish"},
        )

        state_id = catalog.insert_state_package(
            _package(written), status="inactive", run_start_date=None
        )
        taken = execution.run_execution(
            "SP_TEST", state_id, params={"approved": False}
        )
        visited = {e["step_id"] for e in taken.get("executed") or []}
        check(
            f"{written}=false follows revise",
            visited == {"decide", "revise"},
        )
finally:
    config.catalog_sqlite_path = _original_path  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("All checks passed.")
