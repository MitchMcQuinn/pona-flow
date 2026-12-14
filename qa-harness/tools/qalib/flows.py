"""Fixture builder: author STEPs, transitions, schemas and sequences through the authoring MCP.

Everything here goes through the same tools an external agent would call
(``create_operation``, ``create_step_transition``, ``create_sequence``), so building a
fixture is itself a test of the authoring surface.

Labels are prefixed per builder (``q3fa1_start``) because an ``attributive_label`` must be
unique among STEP and SCHEMA nodes, and a default local install keeps every space in one
Neo4j database.
"""

from __future__ import annotations

import secrets
from typing import Any

from .authoring import AuthoringMCP
from .client import PonaClient

ALWAYS = {"x": 1, "operator": "=", "y": 1}


def new_prefix(stem: str = "q") -> str:
    """A short label prefix that starts with a letter and is unique enough per run."""
    return f"{stem}{secrets.token_hex(3)}"


def _schematic(**overrides: Any) -> dict[str, Any]:
    base = {
        "value_type": "string",
        "format": "any",
        "is_required": False,
        "is_key": False,
        "is_label": False,
        "is_indexed": False,
        "is_embedded": False,
    }
    base.update(overrides)
    return base


class FlowBuilder:
    """Authoring helper bound to one space and one label prefix."""

    def __init__(
        self,
        authoring: AuthoringMCP,
        client: PonaClient,
        space_id: str,
        prefix: str | None = None,
        group: str = "QA harness",
    ) -> None:
        self.authoring = authoring
        self.client = client
        self.space_id = space_id
        self.prefix = prefix or new_prefix()
        self.group = group
        self.step_ids: dict[str, str] = {}  # label -> graph id
        self.sequences: dict[str, str] = {}  # name -> sequence id

    def label(self, name: str) -> str:
        return f"{self.prefix}_{name}"

    def _call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        return self.authoring.call(tool, space_id=self.space_id, **arguments)

    def _remember(self, label: str, result: dict[str, Any]) -> str:
        ids = result.get("created_entity_ids") or []
        if ids:
            self.step_ids[label] = str(ids[0])
        return label

    # -- STEP kinds -------------------------------------------------------

    def mark(self, name: str, value: str | None = None, key: str = "trail") -> str:
        """An operation STEP that always appends ``value`` to the run parameter ``key``.

        A run's ``resolved[key]`` is then the ordered record of which steps executed,
        which is what the state-machine checks compare against the model.
        """
        label = self.label(name)
        result = self._call(
            "create_operation",
            name=label,
            operation="create",
            node_label="STEP",
            attributive_label=label,
            add_as_sequence=False,
            operation_step={
                "name": f"{label}_ran",
                "groups": [{"statements": [ALWAYS]}],
                "assignments": [
                    {
                        "when": "always",
                        "type": "string",
                        "key": key,
                        "value": value if value is not None else name,
                        "collision": "append",
                    }
                ],
            },
        )
        return self._remember(label, result)

    def decide(
        self,
        name: str,
        result_name: str,
        x: Any,
        operator: str,
        y: Any = None,
        assignments: list[dict[str, Any]] | None = None,
        mark: str | None = None,
    ) -> str:
        """An operation STEP that writes the boolean ``x <operator> y`` under ``result_name``."""
        label = self.label(name)
        statement: dict[str, Any] = {"x": x, "operator": operator}
        if y is not None:
            statement["y"] = y
        rows = list(assignments or [])
        if mark is not None:
            rows.append({"when": "always", "type": "string", "key": "trail", "value": mark, "collision": "append"})
        result = self._call(
            "create_operation",
            name=label,
            operation="create",
            node_label="STEP",
            attributive_label=label,
            add_as_sequence=False,
            operation_step={"name": result_name, "groups": [{"statements": [statement]}], "assignments": rows},
        )
        return self._remember(label, result)

    def wait(self, name: str, seconds: float | str) -> str:
        label = self.label(name)
        result = self._call(
            "create_operation",
            name=label,
            operation="create",
            node_label="STEP",
            attributive_label=label,
            add_as_sequence=False,
            wait_step={"mode": "duration", "duration_seconds": seconds},
        )
        return self._remember(label, result)

    def join(self, name: str) -> str:
        label = self.label(name)
        result = self._call(
            "create_operation",
            name=label,
            operation="create",
            node_label="STEP",
            attributive_label=label,
            add_as_sequence=False,
            join_step={},
        )
        return self._remember(label, result)

    def http(self, name: str, endpoint: str, method: str = "GET", as_sequence: bool = False, **options: Any) -> str:
        """An HTTP STEP calling ``endpoint``. With ``as_sequence`` it is also runnable on its own
        (the sequence id is stored in ``self.sequences[name]``).

        The engine refuses loopback and private addresses, so on a QA machine this is for
        checking that refusal or for calling a public URL.
        """
        label = self.label(name)
        result = self._call(
            "create_operation",
            name=label,
            operation="create",
            node_label="STEP",
            attributive_label=label,
            add_as_sequence=as_sequence,
            http_step={"endpoint": endpoint, "method": method, **options},
        )
        if result.get("sequence_id"):
            self.sequences[name] = str(result["sequence_id"])
        return self._remember(label, result)

    # -- wiring -----------------------------------------------------------

    def link(self, from_step: str, to_step: str, when: tuple[str, bool] | None = None) -> dict[str, Any]:
        """A POINTS_TO edge. ``when=("flag", True)`` gates it on the boolean parameter ``$flag``."""
        arguments: dict[str, Any] = {"from_step": from_step, "to_step": to_step}
        if when is not None:
            arguments.update(
                condition_type="parameter", condition=f"${when[0]}", condition_expected=bool(when[1])
            )
        return self._call("create_step_transition", **arguments)

    def chain(self, *steps: str) -> None:
        for source, target in zip(steps, steps[1:]):
            self.link(source, target)

    def sequence(
        self,
        name: str,
        entry_step: str,
        loop: dict[str, Any] | None = None,
        description: str = "",
        parameters: list[dict[str, str]] | None = None,
        traversal: str = "downstream",
    ) -> str:
        title = f"{self.prefix} {name}"
        arguments: dict[str, Any] = {
            "entry_step": entry_step,
            "name": title,
            "group_title": self.group,
            "description": description or f"QA harness fixture: {name}",
            "traversal": traversal,
        }
        if loop:
            arguments["loop"] = loop
        if parameters:
            arguments["parameters"] = parameters
        sequence_id = str(self._call("create_sequence", **arguments)["sequence_id"])
        self.sequences[name] = sequence_id
        return sequence_id

    # -- data -------------------------------------------------------------

    def schema(self, name: str, properties: list[dict[str, Any]]) -> str:
        """Create a SCHEMA node now. Returns its attributive_label."""
        label = self.label(name)
        self._call(
            "create_operation",
            name=f"{label} schema",
            operation="create",
            node_label="SCHEMA",
            attributive_label=label,
            schema_properties=properties,
            execute=True,
            add_as_sequence=False,
        )
        return label

    def create_instance_operation(
        self,
        name: str,
        schema_label: str,
        values: dict[str, str],
        parameters: list[dict[str, Any]],
        add_as_sequence: bool = True,
    ) -> dict[str, Any]:
        """Save a create-INSTANCE operation whose property values may be ``$parameters``.

        Built as a raw QueryObject: the flat ``instance_properties`` argument of
        ``create_operation`` cannot pass validation (it drops the SCHEMA's key flag, so
        the tool always answers "INSTANCE node requires a key property value").
        """
        definition = self._call("describe_schema", attributive_label=schema_label)["definition"]
        properties = [
            {
                "key": prop["key"],
                "value": values.get(prop["key"], ""),
                "schematic_properties": _schematic(**{k: v for k, v in prop.items() if k != "key"}),
            }
            for prop in definition["schemata"]
        ]
        title = self.label(name)
        query = {
            "id": self.client.generate_id(),
            "name": title,
            "operation": "create",
            "parameters": [
                {
                    "name": param["name"],
                    "data_type": "string",
                    "value": param.get("value", ""),
                    "is_required": bool(param.get("is_required")),
                    "schematic_properties": _schematic(
                        value_type=param.get("value_type", "string"),
                        is_required=bool(param.get("is_required")),
                    ),
                }
                for param in parameters
            ],
            "match": [
                {
                    "label": "INSTANCE",
                    "optional": False,
                    "patterns": [
                        {
                            "path": [
                                {
                                    "kind": "node",
                                    "node": {
                                        "variable": schema_label,
                                        "alias_mode": "define",
                                        "attributive_label": schema_label,
                                        "node_source": "new",
                                        "properties": properties,
                                    },
                                }
                            ]
                        }
                    ],
                }
            ],
            "skip": None,
            "limit": None,
            "allow_duplicates": False,
            "hide_duplicates": False,
        }
        result = self._call(
            "create_operation",
            name=title,
            operation="create",
            node_label="INSTANCE",
            group_title=self.group,
            add_as_sequence=add_as_sequence,
            query=query,
        )
        if result.get("sequence_id"):
            self.sequences[name] = str(result["sequence_id"])
        return result

    def read_instances_operation(
        self,
        name: str,
        schema_label: str,
        return_items: list[dict[str, str]],
        where: list[dict[str, str]] | None = None,
        parameters: list[dict[str, Any]] | None = None,
        add_as_sequence: bool = True,
    ) -> dict[str, Any]:
        """Save a read-INSTANCE operation. Expressions must use the schema label as the alias."""
        title = self.label(name)
        arguments: dict[str, Any] = {
            "name": title,
            "operation": "read",
            "node_label": "INSTANCE",
            "attributive_label": schema_label,
            "return_items": return_items,
            "group_title": self.group,
            "add_as_sequence": add_as_sequence,
        }
        if where:
            arguments["where"] = where
        if parameters:
            arguments["parameters"] = parameters
        result = self._call("create_operation", **arguments)
        if result.get("sequence_id"):
            self.sequences[name] = str(result["sequence_id"])
        result["step_label"] = title
        return result
