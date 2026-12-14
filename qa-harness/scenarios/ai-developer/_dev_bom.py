"""The AI developer's test domain: a bill of materials.

``build_bom`` authors, through the authoring MCP tools (signed in as a person, the only
credential they accept), what a developer would define for an agent:

    type <p>_part      sku (required, asked to be unique), name, unit_cost (number)
        -[<p>_contains {quantity: integer}]-> <p>_part          a type that points at itself
    type <p>_supplier  name (required), email (email format)
        -[<p>_supplies]-> <p>_part

and the tools an agent calls through the runtime MCP gateway:

    add_part(sku, name, unit_cost)            create a record
    add_part_loose(sku, name, unit_cost)      the same, with unit_cost declared as text (as the
                                              in-app chat declares every input)
    add_supplier(name, email)                 create a record
    find_part(sku)                            read: id, sku, name, unit_cost
    link_parts(parent, child, quantity)       create parent -[contains]-> child (ids)
    components(sku)                           read: every part below a part, 1..MAX_HOPS hops
    direct_components(sku)                    read: one hop, with the quantity on the link
    set_unit_cost(id, unit_cost)              update exactly one property
    update_part(id, sku, name, unit_cost)     update with optional inputs (the usual shape)

Relationships, record links and multi-hop reads have no flat argument in
``create_operation``; they are passed as a raw QueryObject, which is what this module
assembles.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from qalib import config
from qalib.authoring import AuthoringMCP
from qalib.client import PonaClient
from qalib.flows import FlowBuilder, new_prefix

SPACE_NAME = "QA Dev"
MAX_HOPS = 60
GROUP = "Bill of materials"


def schematic(value_type: str = "string", **flags: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "value_type": value_type,
        "is_required": False,
        "is_key": False,
        "is_label": False,
        "is_indexed": False,
        "is_embedded": False,
    }
    if value_type == "string":
        base["format"] = "any"
    base.update(flags)
    return base


def parameter(
    name: str, value_type: str = "string", required: bool = False, description: str = "", **flags: Any
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "data_type": "string",
        "value": "",
        "is_required": required,
        "schematic_properties": schematic(value_type, is_required=required, **flags),
    }
    if description:
        item["description"] = description
    return item


def node(
    variable: str,
    label: str,
    *,
    source: str | None = None,
    id_value: str | None = None,
    properties: list[dict[str, Any]] | None = None,
    where: list[dict[str, str]] | None = None,
    reference: bool = False,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "variable": variable,
        "alias_mode": "reference" if reference else "define",
        "attributive_label": label,
        "properties": properties or [],
    }
    if reference:
        body["alias_ref"] = variable
    if source:
        body["node_source"] = source
    if id_value is not None:
        body["id_binding"] = {"key": "id", "value": id_value}
    if where:
        body["where_enabled"] = True
        body["where"] = {"operator": "AND", "items": where}
    return {"kind": "node", "node": body}


def relationship(
    variable: str,
    label: str,
    *,
    id_value: str | None = None,
    properties: list[dict[str, Any]] | None = None,
    length: dict[str, int] | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "variable": variable,
        "attributive_label": label,
        "direction": "outgoing",
        "properties": properties or [],
    }
    if id_value is not None:
        body["id_binding"] = {"key": "id", "value": id_value}
    if length:
        body["length"] = length
    if source:
        body["node_source"] = source
    return {"kind": "relationship", "relationship": body}


def query_object(
    query_id: str,
    name: str,
    operation: str,
    label: str,
    path: list[dict[str, Any]],
    parameters: list[dict[str, Any]] | None = None,
    **clauses: Any,
) -> dict[str, Any]:
    query: dict[str, Any] = {
        "id": query_id,
        "name": name,
        "operation": operation,
        "parameters": parameters or [],
        "match": [{"label": label, "optional": False, "patterns": [{"path": path}]}],
        "skip": None,
        "limit": None,
        "allow_duplicates": False,
        "hide_duplicates": False,
    }
    query.update(clauses)
    return query


@dataclass
class Bom:
    space_id: str
    prefix: str
    part: str
    supplier: str
    contains: str
    supplies: str
    tools: dict[str, str] = field(default_factory=dict)  # short name -> sequence id (== MCP tool name)
    operations: dict[str, str] = field(default_factory=dict)  # short name -> catalog operation id
    built_seconds: float = 0.0

    def tool(self, short: str) -> str:
        return self.tools[short]

    def title(self, short: str) -> str:
        return f"{self.prefix}_{short}"


class BomBuilder:
    """Authoring calls for the bill-of-materials domain, bound to one space and prefix."""

    def __init__(self, authoring: AuthoringMCP, client: PonaClient, space_id: str, prefix: str | None = None):
        self.authoring = authoring
        self.client = client
        self.space_id = space_id
        self.prefix = prefix or new_prefix("d")
        self.flow = FlowBuilder(authoring, client, space_id, prefix=self.prefix, group=GROUP)

    def label(self, name: str) -> str:
        return f"{self.prefix}_{name}"

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        return self.authoring.call(tool, space_id=self.space_id, **arguments)

    def call_raw(self, tool: str, **arguments: Any) -> dict[str, Any]:
        return self.authoring.call_raw(tool, {"space_id": self.space_id, **arguments})

    # -- ontology ---------------------------------------------------------

    def self_referential_type(
        self,
        type_label: str,
        relationship_label: str,
        properties: list[dict[str, Any]],
        relationship_properties: list[dict[str, Any]] | None = None,
        raw: bool = False,
    ) -> dict[str, Any]:
        """One create-SCHEMA call: a type and a relationship from the type to itself."""
        name = f"{type_label} type"
        query = query_object(
            self.client.generate_id(),
            name,
            "create",
            "SCHEMA",
            [
                node(type_label, type_label, source="new", id_value=self.client.generate_id(), properties=properties),
                relationship(
                    "r1",
                    relationship_label,
                    id_value=self.client.generate_id(),
                    properties=relationship_properties or [],
                ),
                node(type_label, type_label, reference=True),
            ],
        )
        arguments = dict(
            name=name, operation="create", node_label="SCHEMA", execute=True, add_as_sequence=False, query=query
        )
        return self.call_raw("create_operation", **arguments) if raw else self.call("create_operation", **arguments)

    def type_pointing_at(
        self,
        type_label: str,
        relationship_label: str,
        target_label: str,
        properties: list[dict[str, Any]],
        target_id: str,
    ) -> dict[str, Any]:
        """A new type with a relationship to a type that already exists."""
        name = f"{type_label} type"
        query = query_object(
            self.client.generate_id(),
            name,
            "create",
            "SCHEMA",
            [
                node(type_label, type_label, source="new", id_value=self.client.generate_id(), properties=properties),
                relationship("r1", relationship_label, id_value=self.client.generate_id()),
                node(target_label, target_label, source="existing", id_value=target_id),
            ],
        )
        return self.call(
            "create_operation",
            name=name,
            operation="create",
            node_label="SCHEMA",
            execute=True,
            add_as_sequence=False,
            query=query,
        )

    def remove(self, tool: str, **arguments: Any) -> None:
        """Best-effort delete (delete_schema / delete_operation / delete_step): preview, then confirm."""
        preview = self.call_raw(tool, **arguments)
        token = (preview.get("payload") or {}).get("confirm_token") if isinstance(preview.get("payload"), dict) else None
        if token:
            self.call_raw(tool, confirm_token=token, **arguments)

    def describe(self, type_label: str) -> dict[str, Any]:
        return self.call("describe_schema", attributive_label=type_label)

    # -- operations an agent runs ----------------------------------------

    def _publish(self, short: str, operation: str, query: dict[str, Any], description: str) -> dict[str, Any]:
        result = self.call(
            "create_operation",
            name=query["name"],
            operation=operation,
            node_label="INSTANCE",
            group_title=GROUP,
            description=description,
            add_as_sequence=True,
            query=query,
        )
        result["short"] = short
        return result

    def create_record_tool(
        self,
        short: str,
        type_label: str,
        inputs: list[dict[str, Any]],
        description: str,
    ) -> dict[str, Any]:
        """A create-INSTANCE operation whose property values are ``$inputs`` of the same name."""
        definition = self.describe(type_label)["definition"]
        names = {item["name"] for item in inputs}
        properties = [
            {
                "key": prop["key"],
                "value": f"${prop['key']}" if prop["key"] in names else "",
                "schematic_properties": schematic(
                    **{k: v for k, v in prop.items() if k not in ("key", "default_value")}
                ),
            }
            for prop in definition["schemata"]
        ]
        query = query_object(
            self.client.generate_id(),
            self.label(short),
            "create",
            "INSTANCE",
            [node(type_label, type_label, source="new", properties=properties)],
            parameters=inputs,
        )
        return self._publish(short, "create", query, description)

    def link_tool(
        self, short: str, type_label: str, relationship_label: str, target_label: str, description: str
    ) -> dict[str, Any]:
        query = query_object(
            self.client.generate_id(),
            self.label(short),
            "create",
            "INSTANCE",
            [
                node("parent", type_label, source="existing", id_value="$parent"),
                relationship(
                    "r1",
                    relationship_label,
                    id_value="",
                    source="new",
                    properties=[
                        {"key": "quantity", "value": "$quantity", "schematic_properties": schematic("integer")}
                    ],
                ),
                node("child", target_label, source="existing", id_value="$child"),
            ],
            parameters=[
                parameter("parent", required=True, description="id of the containing part (from find_part)"),
                parameter("child", required=True, description="id of the part it contains (from find_part)"),
                parameter("quantity", "integer", description="how many of the child the parent contains"),
            ],
        )
        return self._publish(short, "create", query, description)

    def traversal_tool(
        self,
        short: str,
        type_label: str,
        relationship_label: str,
        description: str,
        length: dict[str, int] | None = None,
        hops: int = 1,
        returns: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Read the parts below a part: variable length (``length``) or ``hops`` explicit hops."""
        path = [node("root", type_label, where=[{"property_key": "sku", "operator": "=", "value": "$sku"}])]
        if length:
            path.append(relationship("r1", relationship_label, length=length))
            path.append(node("sub", type_label))
        else:
            for index in range(1, hops + 1):
                path.append(relationship(f"r{index}", relationship_label))
                path.append(node("sub" if index == hops else f"n{index}", type_label))
        items = returns or [
            {"expression": "sub.sku", "alias": "component_sku"},
            {"expression": "sub.name", "alias": "component_name"},
        ]
        query = query_object(
            self.client.generate_id(),
            self.label(short),
            "read",
            "INSTANCE",
            path,
            parameters=[parameter("sku", required=True, description="sku of the part to look inside")],
            **{"return": {"distinct": True, "items": items}},
        )
        return self._publish(short, "read", query, description)

    def find_tool(self, short: str, type_label: str, description: str) -> dict[str, Any]:
        result = self.call(
            "create_operation",
            name=self.label(short),
            operation="read",
            node_label="INSTANCE",
            attributive_label=type_label,
            group_title=GROUP,
            description=description,
            where=[{"property_key": "sku", "operator": "=", "value": "$sku"}],
            return_items=[
                {"expression": f"{type_label}.id", "alias": "part_id"},
                {"expression": f"{type_label}.sku", "alias": "part_sku"},
                {"expression": f"{type_label}.name", "alias": "part_name"},
                {"expression": f"{type_label}.unit_cost", "alias": "part_unit_cost"},
            ],
            parameters=[{"name": "sku", "is_required": True}],
        )
        result["short"] = short
        return result

    def update_tool(
        self, short: str, type_label: str, fields: list[tuple[str, str]], description: str
    ) -> dict[str, Any]:
        """Update by id. ``fields`` are (property, value_type); each becomes an optional input."""
        result = self.call(
            "create_operation",
            name=self.label(short),
            operation="update",
            node_label="INSTANCE",
            attributive_label=type_label,
            group_title=GROUP,
            description=description,
            where=[{"property_key": "id", "operator": "=", "value": "$id"}],
            set_expressions=[f"{type_label}.{key} = ${key}" for key, _ in fields],
            parameters=[{"name": "id", "is_required": True}]
            + [{"name": key, "value_type": value_type} for key, value_type in fields],
        )
        result["short"] = short
        return result


PART_PROPERTIES = [
    # is_key is how the tool schema says "Value must be unique across instances".
    {"key": "sku", "value": "", "schematic_properties": schematic(is_required=True, is_key=True, is_label=True)},
    {"key": "name", "value": "", "schematic_properties": schematic()},
    {"key": "unit_cost", "value": "", "schematic_properties": schematic("number")},
]
SUPPLIER_PROPERTIES = [
    {"key": "name", "value": "", "schematic_properties": schematic(is_required=True, is_label=True)},
    {"key": "email", "value": "", "schematic_properties": schematic(format="email")},
]


def build_bom(builder: BomBuilder) -> Bom:
    started = time.monotonic()
    p = builder.label
    bom = Bom(
        space_id=builder.space_id,
        prefix=builder.prefix,
        part=p("part"),
        supplier=p("supplier"),
        contains=p("contains"),
        supplies=p("supplies"),
    )
    created = builder.self_referential_type(
        bom.part,
        bom.contains,
        PART_PROPERTIES,
        [{"key": "quantity", "value": "", "schematic_properties": schematic("integer")}],
    )
    part_id = str((created.get("created_entity_ids") or [""])[0])
    builder.type_pointing_at(bom.supplier, bom.supplies, bom.part, SUPPLIER_PROPERTIES, part_id)

    published = [
        builder.create_record_tool(
            "add_part",
            bom.part,
            [
                parameter("sku", required=True, description="stock keeping unit, unique per part"),
                parameter("name", description="human-readable part name"),
                parameter("unit_cost", "number", description="cost of one unit"),
            ],
            "Create one part in the bill of materials. Returns the new part with its id.",
        ),
        builder.create_record_tool(
            "add_part_loose",
            bom.part,
            [parameter("sku", required=True), parameter("name"), parameter("unit_cost")],
            "Create one part. unit_cost is passed as text.",
        ),
        builder.create_record_tool(
            "add_supplier",
            bom.supplier,
            [parameter("name", required=True), parameter("email", format="email", description="contact address")],
            "Create one supplier.",
        ),
        builder.find_tool(
            "find_part", bom.part, "Look a part up by sku. Returns part_id, part_sku, part_name, part_unit_cost."
        ),
        builder.link_tool(
            "link_parts",
            bom.part,
            bom.contains,
            bom.part,
            "Record that the parent part contains the child part. Both are part ids, not skus.",
        ),
        builder.traversal_tool(
            "components",
            bom.part,
            bom.contains,
            "List every part inside a part, at any depth (sub-assemblies of sub-assemblies included).",
            length={"min": 1, "max": MAX_HOPS},
        ),
        builder.traversal_tool(
            "direct_components",
            bom.part,
            bom.contains,
            "List the parts directly inside a part, with the quantity of each.",
            returns=[
                {"expression": "sub.sku", "alias": "component_sku"},
                {"expression": "r1.quantity", "alias": "component_quantity"},
            ],
        ),
        builder.update_tool(
            "set_unit_cost",
            bom.part,
            [("unit_cost", "number")],
            "Change the unit cost of one part. Takes the part id.",
        ),
        builder.update_tool(
            "update_part",
            bom.part,
            [("sku", "string"), ("name", "string"), ("unit_cost", "number")],
            "Update a part. Takes the part id; sku, name and unit_cost are optional.",
        ),
    ]
    for result in published:
        bom.tools[result["short"]] = str(result.get("sequence_id") or "")
        bom.operations[result["short"]] = str(result.get("operation_id") or "")
    bom.built_seconds = round(time.monotonic() - started, 2)
    return bom


def bom_space(ctx: Any) -> str:
    if "dev_space" not in ctx.shared:
        ctx.shared["dev_space"] = ctx.space(
            SPACE_NAME,
            "Bill of materials for the AI developer persona. Parts contain parts; suppliers supply parts.",
        )
    return ctx.shared["dev_space"]


STATE_FILE = "dev-bom.json"
TOOLS = (
    "add_part",
    "add_part_loose",
    "add_supplier",
    "find_part",
    "link_parts",
    "components",
    "direct_components",
    "set_unit_cost",
    "update_part",
)


def bom_fixture(ctx: Any) -> Bom:
    """The bill-of-materials ontology and tools, authored once per instance.

    The ids are remembered in ``qa-harness/.state/`` and reused while the space still lists
    every tool, so repeated runs do not pile up duplicate types and sequences.
    """
    if "dev_bom" in ctx.shared:
        bom = ctx.shared["dev_bom"]
        ctx.step(
            f"use the bill-of-materials types and tools {bom.prefix}_* in {bom.space_id} "
            "(authored by build_bom() in qa-harness/scenarios/ai-developer/_dev_bom.py)"
        )
        return bom
    space_id = bom_space(ctx)
    saved = config.load_state(STATE_FILE)
    if saved.get("tools") and saved.get("space_id") == space_id:
        listed = {str(s.get("id")) for s in ctx.admin.list_sequences(space_id)}
        if set(TOOLS) <= set(saved["tools"]) and set(saved["tools"].values()) <= listed:
            bom = Bom(**saved)
            ctx.step(
                f"use the bill-of-materials types and tools {bom.prefix}_* in {space_id} "
                "(authored by build_bom() in qa-harness/scenarios/ai-developer/_dev_bom.py)"
            )
            ctx.shared["dev_bom"] = bom
            return bom
    ctx.step(
        f"author the bill-of-materials types and tools in {space_id} through the authoring MCP "
        "(build_bom() in qa-harness/scenarios/ai-developer/_dev_bom.py)"
    )
    builder = BomBuilder(ctx.authoring(space_id), ctx.admin, space_id)
    bom = build_bom(builder)
    config.save_state(STATE_FILE, asdict(bom))
    ctx.shared["dev_bom"] = bom
    ctx.shared["dev_bom_fresh"] = True
    return bom


class Agent:
    """An MCP client holding an agent key, the way a developer's agent connects."""

    def __init__(self, client: PonaClient, bom: Bom):
        self.client = client
        self.bom = bom

    def call(self, short: str, **arguments: Any) -> dict[str, Any]:
        """Call a bill-of-materials tool. Returns ``{is_error, payload, message}``."""
        return self.client.mcp_call(self.bom.space_id, self.bom.tool(short), arguments)

    def done(self, short: str, **arguments: Any) -> dict[str, Any]:
        """Call a tool that must finish; returns the executor payload."""
        result = self.call(short, **arguments)
        payload = result.get("payload") or {}
        if result["is_error"] or payload.get("status") != "inactive":
            raise AssertionError(
                f"{short}({json.dumps(arguments)}) did not finish: {result['message'][:400]}"
            )
        return payload

    def add_part(self, sku: str, name: str = "", unit_cost: float | None = None) -> str:
        arguments: dict[str, Any] = {"sku": sku}
        if name:
            arguments["name"] = name
        if unit_cost is not None:
            arguments["unit_cost"] = unit_cost
        payload = self.done("add_part", **arguments)
        return record_id(payload)

    def link(self, parent: str, child: str, quantity: int = 1) -> dict[str, Any]:
        return self.done("link_parts", parent=parent, child=child, quantity=quantity)

    def rows(self, short: str, **arguments: Any) -> list[dict[str, Any]]:
        payload = self.done(short, **arguments)
        return list((payload.get("final_result") or {}).get("rows") or [])


def record_id(payload: dict[str, Any]) -> str:
    """The id a create step generated (published into the run as ``id__<type>``)."""
    for key, value in (payload.get("resolved") or {}).items():
        if key.startswith("id__") and value:
            return str(value)
    raise AssertionError(f"the create result carries no generated id: {json.dumps(payload)[:300]}")


def agent_for(ctx: Any, bom: Bom, name: str = "bom-agent") -> Agent:
    return Agent(ctx.agent(bom.space_id, name), bom)
