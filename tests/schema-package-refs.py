"""
Diagnostic test for published package schemas (DEF-ai-developer-015).

Every ``*-package.schema.json`` path named in the README, docs, and source
comments must exist. A composed EXECUTION package, including the fields
``compose_and_store`` writes, must validate against the published EXECUTION
schema.

No Neo4j. Compose uses stubbed STEP entities.

Run: ``python tests/schema-package-refs.py`` from the repo root.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Engine.server import catalog, execution_compose  # noqa: E402

failures: list[str] = []

SCHEMA_PATH_RE = re.compile(
    r"(?:Docs/Example JSON schema/|Docs/|Engine/)(?:QUERY|EXECUTION|CRUD)-package\.schema\.json"
)
SKIP_DIRS = {".git", ".venv", "node_modules", "dist", "coverage"}
TEXT_SUFFIXES = {".md", ".py", ".ts", ".tsx", ".sql", ".json", ".txt", ".yml", ".yaml"}

EXECUTION_SCHEMA = ROOT / "Docs" / "Example JSON schema" / "EXECUTION-package.schema.json"
QUERY_SCHEMA = ROOT / "Docs" / "Example JSON schema" / "QUERY-package.schema.json"
MISSING_PATHS = (
    "Docs/EXECUTION-package.schema.json",
    "Docs/QUERY-package.schema.json",
    "Engine/CRUD-package.schema.json",
    "Engine/QUERY-package.schema.json",
)


def check(name: str, condition: bool) -> None:
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}")
    if not condition:
        failures.append(name)


def iter_text_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if path.name == "schema-package-refs.py":
            continue
        files.append(path)
    return files


def named_schema_paths() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in iter_text_files():
        try:
            text = path.read_text(encoding="utf-8").replace("%20", " ")
        except UnicodeDecodeError:
            continue
        for match in SCHEMA_PATH_RE.findall(text):
            found.setdefault(match, []).append(str(path.relative_to(ROOT)))
    return found


def validator() -> Draft202012Validator:
    schema = json.loads(EXECUTION_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validation_errors(package: dict) -> list[str]:
    return [
        f"{'/'.join(str(part) for part in error.absolute_path)}: {error.message}"
        for error in validator().iter_errors(package)
    ]


ENTITIES = {
    "http": {
        "attributive_label": "CREATE_PART",
        "payload": {
            "query_id": "Q_CREATE",
            "response_parameters": [{"property_path": "id", "parameter": "part_id"}],
        },
        "parameters": [],
    },
    "op": {
        "attributive_label": "DECIDE_HP",
        "payload": {
            "kind": "operation",
            "evaluation": {
                "name": "alive",
                "collision": "overwrite",
                "group_junction": "AND",
                "groups": [
                    {
                        "statement_junction": "AND",
                        "statements": [{"x": "$hp", "operator": ">", "y": 0}],
                    }
                ],
            },
            "assignments": [
                {
                    "when": "true",
                    "type": "number",
                    "key": "hp",
                    "value": 25,
                    "collision": "add",
                }
            ],
        },
        "parameters": [],
    },
    "chance": {
        "attributive_label": "ROLL_AMBUSH",
        "payload": {
            "kind": "chance",
            "mode": "percent",
            "name": "ambush",
            "percent": "$odds",
            "collision": "overwrite",
        },
        "parameters": [],
    },
    "wait": {
        "attributive_label": "PAUSE",
        "payload": {"kind": "wait", "mode": "duration", "duration_seconds": 1},
        "parameters": [],
    },
    "join": {
        "attributive_label": "MERGE",
        "payload": {"kind": "join"},
        "parameters": [],
    },
    "arm": {
        "attributive_label": "ARM",
        "payload": {"endpoint": "http://example.test/arm", "response_parameters": []},
        "parameters": [],
    },
}

ADJACENCY = {
    "http": [{"target": "op", "condition": "", "condition_type": ""}],
    "op": [{"target": "chance", "condition": "alive", "condition_type": "parameter", "condition_expected": True}],
    "chance": [{"target": "wait", "condition": "", "condition_type": ""}],
    "wait": [
        {"target": "arm", "condition": "", "condition_type": ""},
        {"target": "join", "condition": "", "condition_type": ""},
    ],
    "arm": [{"target": "join", "condition": "", "condition_type": ""}],
}

SEQUENCES = {
    "SEQ_CHAIN": {
        "cypher": [
            "MATCH path = (:STEP { attributive_label: 'CREATE_PART' })-[*]->(downstream) RETURN path"
        ],
        "kind": "sequence",
        "runtime_enabled": 1,
        "triggerable": 1,
        "parameters": [],
    },
    "Q_CREATE": {
        "kind": "user",
        "cypher": ["CREATE (n:INSTANCE {id: $id}) RETURN n.id AS id"],
        "parameters": [
            {
                "name": "id",
                "value_type": "UID",
                "is_required": True,
                "auto_generate": True,
            }
        ],
    },
}


_orig_entities = execution_compose._load_step_entities
_orig_adjacency = execution_compose._load_step_adjacency
_orig_fetch = catalog.fetch_query_for_compose

execution_compose._load_step_entities = lambda space_id: ENTITIES  # type: ignore[assignment]
execution_compose._load_step_adjacency = lambda space_id, entities=None: ADJACENCY  # type: ignore[assignment]
catalog.fetch_query_for_compose = lambda qid, space_id: SEQUENCES.get((qid or "").strip())  # type: ignore[assignment]

try:
    check("published EXECUTION schema exists", EXECUTION_SCHEMA.is_file())
    check("published QUERY schema exists", QUERY_SCHEMA.is_file())
    for missing in MISSING_PATHS:
        check(f"stale path is gone: {missing}", not (ROOT / missing).exists())

    named = named_schema_paths()
    check("docs and source name at least one package schema", bool(named))
    for named_path, sources in sorted(named.items()):
        exists = (ROOT / named_path).is_file()
        check(f"named path exists: {named_path}", exists)
        if not exists:
            print(f"      named in: {', '.join(sources[:6])}")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    check("README no longer cites temporalProperties", "temporalProperties" not in readme)
    check(
        "README points the state table at the published EXECUTION schema",
        "Docs/Example JSON schema/EXECUTION-package.schema.json" in readme,
    )

    package = execution_compose.compose_execution_package("SPACE1", "SEQ_CHAIN")
    package["sequence_query_id"] = "SEQ_CHAIN"
    package["space_id"] = "SPACE1"
    package["owner_id"] = "USER1"

    kinds = {step.get("kind") for step in package.get("steps") or []}
    check("composed package includes an operation step", "operation" in kinds)
    check("composed package includes a chance step", "chance" in kinds)
    check("composed package includes a wait step", "wait" in kinds)
    check("composed package includes a join step", "join" in kinds)
    auto = [
        param
        for step in package.get("steps") or []
        for param in step.get("parameters") or []
        if param.get("auto_generate")
    ]
    check("composed package carries auto_generate", bool(auto))

    errors = validation_errors(package)
    check("stored EXECUTION package validates", not errors)
    if errors:
        for line in errors[:12]:
            print(f"      {line}")

    loop_package = {
        "steps": package["steps"],
        "available_parameters": [
            {"step_id": "", "label": "loop", "aliases": ["rolls"]},
        ],
        "loop": {
            "type": "for",
            "max_iterations": 10,
            "count": 3,
            "back_edge": {"from": "wait", "to": "http"},
            "body": ["http", "op", "chance", "wait"],
            "collect": [{"from": "ambush", "as": "rolls", "reduce": "list"}],
        },
        "space_id": "SPACE1",
        "sequence_query_id": "SEQ_CHAIN",
    }
    loop_errors = validation_errors(loop_package)
    check("loop collect package validates", not loop_errors)
    if loop_errors:
        for line in loop_errors[:12]:
            print(f"      {line}")
finally:
    execution_compose._load_step_entities = _orig_entities  # type: ignore[assignment]
    execution_compose._load_step_adjacency = _orig_adjacency  # type: ignore[assignment]
    catalog.fetch_query_for_compose = _orig_fetch  # type: ignore[assignment]

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("All checks passed.")
