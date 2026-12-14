"""What an agent can get wrong through the MCP tools, and what the product does about it.

Each scenario states the contract a developer defined (a type, a required property, a
relationship between two types) and then breaks it from the agent's side.
"""

import json
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _dev_bom import BomBuilder, agent_for, bom_fixture, record_id  # noqa: E402

from qalib import scenario  # noqa: E402
from qalib.flows import new_prefix  # noqa: E402

TOOL = "verify_mcp"


def _tag() -> str:
    return secrets.token_hex(3).upper()


def _parts(ctx, bom, prefix: str) -> list[dict]:
    return ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label}) WHERE n.sku STARTS WITH $prefix "
        "RETURN n.id AS id, n.sku AS sku, n.name AS name, n.unit_cost AS unit_cost ORDER BY n.sku, n.name",
        label=bom.part,
        prefix=prefix,
    )


def _links(ctx, parent: str, child: str) -> list:
    rows = ctx.graph.query(
        "MATCH (a:INSTANCE {id: $parent})-[r:POINTS_TO]->(b:INSTANCE {id: $child}) RETURN r.quantity AS quantity",
        parent=parent,
        child=child,
    )
    return sorted((row["quantity"] for row in rows), key=str)


def _finished(result: dict) -> bool:
    return not result["is_error"] and (result.get("payload") or {}).get("status") == "inactive"


@scenario(
    id="dev.mcp.invalid-types-rejected",
    category="MCP / Validation",
    description="Call add_part and link_parts with values of the wrong JSON type for inputs the tools "
    "declare as string, number and integer: text for a number, a number for text, null, a list, an "
    "object, true for a number, 1.5 and '3' for an integer.",
    expected="Every call is refused with an error that names the value and the expected type, and "
    "nothing is written.",
    tool=TOOL,
    order=210,
)
def invalid_types_rejected(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "bad-types")
    tag = _tag()
    sku = f"TYPE-{tag}"
    cases = [
        ("add_part", {"sku": sku, "unit_cost": "cheap"}, "number"),
        ("add_part", {"sku": 12345}, "string"),
        ("add_part", {"sku": sku, "unit_cost": None}, "number"),
        ("add_part", {"sku": [sku]}, "string"),
        ("add_part", {"sku": {"value": sku}}, "string"),
        ("add_part", {"sku": sku, "unit_cost": True}, "number"),
        ("link_parts", {"parent": "ID_a", "child": "ID_b", "quantity": 1.5}, "integer"),
        ("link_parts", {"parent": "ID_a", "child": "ID_b", "quantity": "3"}, "integer"),
    ]
    accepted = []
    for short, arguments, wanted in cases:
        result = agent.call(short, **arguments)
        if not result["is_error"] or wanted not in result["message"]:
            accepted.append(f"{short}({json.dumps(arguments)}) -> {result['message'][:160]}")
    ctx.check(not accepted, f"{len(accepted)} of {len(cases)} wrongly typed calls were not refused", "\n".join(accepted))
    written = _parts(ctx, bom, sku)
    ctx.check(not written, f"refused calls still wrote records: {written}")
    return f"{len(cases)} wrongly typed calls refused with a type error; nothing written"


@scenario(
    id="dev.mcp.property-contract-on-write",
    category="MCP / Validation",
    description="The part type declares unit_cost as a number and the supplier type declares email with "
    "the email format. Write through tools whose inputs do not repeat those declarations: text into "
    "unit_cost, no unit_cost at all, and 'not-an-email' into email.",
    expected="The type's contract holds whatever the tool's inputs say: text is refused for a number "
    "property, an omitted optional number is stored as no value, and a malformed email is refused.",
    tool=TOOL,
    order=220,
    defect={
        "key": "schema:property-types-not-enforced-on-write",
        "severity": "P1",
        "component": "graph",
        "title": "A type's property contract is not enforced when a sequence writes: text is stored in a number property",
        "area": "Schema constraints",
        "hypothesis": "A create step composes MERGE with the caller's values as given. The type's value_type and "
        "format are used to build forms and tool input schemas, never checked at write time, so the only type "
        "check is the MCP gateway's inputSchema validation of whatever the operation's parameter was declared as.",
        "fix": "Validate values against the target type's schemata in the executor before the write (type, "
        "format, required), and store an omitted optional value as absent rather than ''.",
        "leverage": 5,
    },
)
def property_contract_on_write(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "contract")
    tag = _tag()
    text = agent.call("add_part_loose", sku=f"LOOSE-{tag}-A", unit_cost="cheap")
    omitted = agent.call("add_part", sku=f"LOOSE-{tag}-B")
    supplier_name = f"Supplier {tag}"
    email = agent.call("add_supplier", name=supplier_name, email="not-an-email")
    stored = {row["sku"]: row["unit_cost"] for row in _parts(ctx, bom, f"LOOSE-{tag}")}
    emails = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label, name: $name}) RETURN n.email AS email",
        label=bom.supplier,
        name=supplier_name,
    )
    problems = []
    if f"LOOSE-{tag}-A" in stored:
        problems.append(f"unit_cost (number) holds the text {stored[f'LOOSE-{tag}-A']!r}")
    if stored.get(f"LOOSE-{tag}-B") == "":
        problems.append("an omitted unit_cost is stored as the empty string ''")
    if emails:
        problems.append(f"email (format: email) holds {emails[0]['email']!r}")
    detail = "\n".join(
        [
            f"add_part_loose {{sku, unit_cost: 'cheap'}} -> {text['message'][:300]}",
            f"add_part {{sku}} -> {omitted['message'][:300]}",
            f"add_supplier {{name, email: 'not-an-email'}} -> {email['message'][:300]}",
            f"Neo4j unit_cost by sku: {stored}",
            f"Neo4j supplier email: {emails}",
        ]
    )
    ctx.check(not problems, "; ".join(problems), detail)
    return "the type's value types and formats held on every write"


@scenario(
    id="dev.mcp.unique-property",
    category="MCP / Validation",
    description="The part type was defined with sku as is_key ('Value must be unique across instances' in "
    "the authoring tool's schema). Read the type back, then create two parts with the same sku.",
    expected="The type reports sku as its key, and the second create is refused: one record per sku.",
    tool=TOOL,
    order=230,
    defect={
        "key": "schema:unique-key-flag-dropped",
        "severity": "P1",
        "component": "graph",
        "title": "A unique property cannot be defined: is_key is accepted, silently dropped, and duplicates are stored",
        "area": "Schema constraints",
        "hypothesis": "App/authoring/src/schemaRules.ts bindingToSchemaEntry() hard-codes is_key: false for every "
        "authored property and adds an automatic UID 'id' as the only key; nothing creates or checks a uniqueness "
        "constraint at write time.",
        "fix": "Keep the author's is_key, create a uniqueness constraint (or check before the write) per type and "
        "key, and return a clear conflict error to the caller.",
        "leverage": 5,
    },
)
def unique_property(ctx):
    bom = bom_fixture(ctx)
    described = ctx.authoring(bom.space_id).call("describe_schema", attributive_label=bom.part)["definition"]
    sku_definition = next(p for p in described["schemata"] if p["key"] == "sku")
    agent = agent_for(ctx, bom, "unique")
    sku = f"UNIQ-{_tag()}"
    first = agent.call("add_part", sku=sku, name="original")
    second = agent.call("add_part", sku=sku, name="duplicate")
    stored = _parts(ctx, bom, sku)
    detail = "\n".join(
        [
            f"describe_schema -> sku: {json.dumps(sku_definition)}",
            f"add_part #1 -> {first['message'][:200]}",
            f"add_part #2 -> {second['message'][:200]}",
            f"Neo4j: {stored}",
        ]
    )
    ctx.check(
        sku_definition.get("is_key") is True and len(stored) == 1,
        f"sku was defined unique; the type reports is_key={sku_definition.get('is_key')} and "
        f"{len(stored)} parts share the sku {sku}",
        detail,
    )
    return "the duplicate sku was refused"


@scenario(
    id="dev.mcp.missing-required",
    category="MCP / Validation",
    description="Call add_part without the required sku, then with an empty sku, then answer the pause "
    "by sending the sku with the returned state_id.",
    expected="Both incomplete calls pause with status 'pending' naming sku and write nothing; the resume "
    "finishes and exactly one part exists.",
    tool=TOOL,
    order=240,
)
def missing_required(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "required")
    tag = _tag()
    name = f"Required {tag}"
    for arguments in ({"name": name}, {"name": name, "sku": ""}):
        result = agent.call("add_part", **arguments)
        payload = result.get("payload") or {}
        asked = [p.get("name") for p in payload.get("parameters") or []]
        ctx.check(
            not result["is_error"] and payload.get("status") == "pending" and "sku" in asked and payload.get("state_id"),
            f"add_part({json.dumps(arguments)}) did not pause for sku: {result['message'][:300]}",
        )
    written = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label, name: $name}) RETURN n.sku AS sku", label=bom.part, name=name
    )
    ctx.check(not written, f"a paused call wrote a record: {written}")
    resumed = agent.call("add_part", state_id=payload["state_id"], sku=f"REQ-{tag}")
    ctx.check(_finished(resumed), f"the resume did not finish: {resumed['message'][:300]}")
    stored = _parts(ctx, bom, f"REQ-{tag}")
    ctx.check(
        len(stored) == 1 and stored[0]["name"] == name,
        f"after the resume the graph holds {stored}",
    )
    return "missing and empty sku pause for input; the resume creates one part with the earlier name"


@scenario(
    id="dev.mcp.blank-and-undeclared-arguments",
    category="MCP / Validation",
    description="Call add_part with a sku of two spaces, and with an argument the tool does not declare "
    "(colour).",
    expected="A blank required value is treated as missing, and an undeclared argument is refused or ignored.",
    tool=TOOL,
    order=250,
    defect={
        "key": "mcp:unknown-arguments-accepted",
        "severity": "P3",
        "component": "mcp",
        "title": "Runtime tools accept arguments they do not declare and copy them into the run",
        "area": "MCP gateway",
        "hypothesis": "build_input_schema() publishes no additionalProperties: false, and run_tool() passes every "
        "argument into the run's parameters. The required check treats only '' and null as missing.",
        "fix": "Reject or drop arguments outside the tool's inputSchema; trim text before the required check.",
        "leverage": 2,
    },
)
def blank_and_undeclared(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "blank")
    tag = _tag()
    blank = agent.call("add_part", sku="  ", name=f"Blank {tag}")
    extra = agent.call("add_part", sku=f"EXTRA-{tag}", colour="red")
    blank_rows = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label, name: $name}) RETURN n.sku AS sku",
        label=bom.part,
        name=f"Blank {tag}",
    )
    resolved = (extra.get("payload") or {}).get("resolved") or {}
    problems = []
    if blank_rows:
        problems.append(f"a part with the sku {blank_rows[0]['sku']!r} (required) was created")
    if not extra["is_error"] and "colour" in resolved:
        problems.append("the undeclared argument 'colour' was accepted and copied into the run's parameters")
    ctx.check(
        not problems,
        "; ".join(problems),
        f"add_part {{sku: '  '}} -> {blank['message'][:300]}\nadd_part {{sku, colour: 'red'}} -> {extra['message'][:400]}",
    )
    return "blank required values and undeclared arguments are refused"


@scenario(
    id="dev.mcp.partial-update",
    category="MCP / State",
    description="update_part takes the part id and three optional inputs (sku, name, unit_cost). Create a "
    "part, then call update_part with only the id and a new unit_cost.",
    expected="unit_cost changes; sku and name keep their values.",
    tool=TOOL,
    order=260,
    defect={
        "key": "runtime:update-optional-input-blanks-property",
        "severity": "P1",
        "component": "runtime",
        "title": "Updating one field through an update tool blanks every other field the tool can set, including required ones",
        "area": "Executor",
        "hypothesis": "An update operation composes SET n.sku = $sku, n.name = $name, ... for every declared input, "
        "and the executor binds an omitted optional input to ''. The SET then overwrites the stored values.",
        "fix": "Skip SET clauses whose input was not supplied (or bind null and use coalesce), and refuse to blank a "
        "property the type marks required.",
        "leverage": 5,
    },
)
def partial_update(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "partial-update")
    sku = f"UPD-{_tag()}"
    part_id = agent.add_part(sku, "Before", 10)
    result = agent.call("update_part", id=part_id, unit_cost=11)
    stored = ctx.graph.query(
        "MATCH (n:INSTANCE {id: $id}) RETURN n.sku AS sku, n.name AS name, n.unit_cost AS unit_cost", id=part_id
    )
    ctx.check(
        stored == [{"sku": sku, "name": "Before", "unit_cost": 11}],
        f"after update_part {{id, unit_cost: 11}} the part is {stored}",
        f"update_part -> {result['message'][:600]}",
    )
    return "only unit_cost changed"


@scenario(
    id="dev.mcp.link-type-contract",
    category="MCP / State",
    description="The 'contains' relationship is defined from part to part. Call link_parts with a "
    "supplier record's id as the child.",
    expected="The link is refused (or matches nothing): no 'contains' link from a part to a supplier.",
    tool=TOOL,
    order=270,
    defect={
        "key": "graph:relationship-type-contract-not-enforced",
        "severity": "P2",
        "component": "graph",
        "title": "A relationship defined between two types accepts any record as its target",
        "area": "Schema constraints",
        "hypothesis": "A path node bound to an existing record composes MATCH (child:INSTANCE { id: $child }) with "
        "no attributive_label, so any record with that id matches; the relationship's definition is not consulted.",
        "fix": "Include the node's attributive_label in the composed MATCH for existing endpoints.",
        "leverage": 4,
    },
)
def link_type_contract(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "link-types")
    tag = _tag()
    part_id = agent.add_part(f"LNK-{tag}")
    supplier_id = record_id(agent.done("add_supplier", name=f"Supplier {tag}"))
    result = agent.call("link_parts", parent=part_id, child=supplier_id, quantity=1)
    stored = ctx.graph.query(
        "MATCH (a:INSTANCE {id: $parent})-[r:POINTS_TO]->(b:INSTANCE {id: $child}) "
        "RETURN r.attributive_label AS relationship, b.attributive_label AS target_type",
        parent=part_id,
        child=supplier_id,
    )
    ctx.check(
        not stored,
        f"a part now 'contains' a supplier: {stored}",
        f"link_parts {{parent: <part>, child: <supplier>}} -> {result['message'][:500]}",
    )
    return "a supplier is not accepted as a component"


@scenario(
    id="dev.mcp.write-matching-nothing",
    category="MCP / State",
    description="Call set_unit_cost with an id that does not exist, and link_parts with a child id that "
    "does not exist.",
    expected="Each call tells the agent that nothing was changed (an error, or a result that is not ok).",
    tool=TOOL,
    order=280,
    defect={
        "key": "runtime:write-matching-nothing-reports-ok",
        "severity": "P2",
        "component": "runtime",
        "title": "An update or link that matches no record reports success (ok: true, nothing written)",
        "area": "Executor",
        "hypothesis": "A write step publishes ok from 'the statement ran without error'. MATCH ... SET / MERGE on "
        "an id that matches nothing runs without error and affects no rows.",
        "fix": "Publish the number of matched or written records and set ok: false (or a 'not found' message) when "
        "a write step matches nothing.",
        "leverage": 4,
    },
)
def write_matching_nothing(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "no-match")
    part_id = agent.add_part(f"NOMATCH-{_tag()}")
    calls = {
        "set_unit_cost {id: 'ID_does_not_exist', unit_cost: 5}": agent.call(
            "set_unit_cost", id="ID_does_not_exist", unit_cost=5
        ),
        "link_parts {parent: <part>, child: 'ID_does_not_exist'}": agent.call(
            "link_parts", parent=part_id, child="ID_does_not_exist", quantity=1
        ),
    }
    silent = [
        name
        for name, result in calls.items()
        if _finished(result) and ((result["payload"].get("resolved") or {}).get("ok") is not False)
    ]
    ctx.check(
        not silent,
        f"{len(silent)} of 2 writes that matched nothing reported success: {silent}",
        "\n".join(f"{name} -> {result['message'][:500]}" for name, result in calls.items()),
    )
    return "both calls reported that nothing was changed"


@scenario(
    id="dev.mcp.concurrent-updates",
    category="MCP / State",
    description="Twelve agents update the same part at the same moment, each sending its own name and "
    "unit_cost (writer-N, N).",
    expected="No call errors, and the part ends with one writer's pair of values (never a mix of two).",
    tool=TOOL,
    order=290,
)
def concurrent_updates(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "writers")
    sku = f"RACE-{_tag()}"
    part_id = agent.add_part(sku, "start", 0)
    ctx.step(f"12 concurrent update_part calls on {sku}: {{id, sku, name: 'writer-N', unit_cost: N}}")
    quiet = agent.client.trace
    agent.client.trace = []

    def write(n: int) -> dict:
        client = agent.client.clone()
        try:
            return client.mcp_call(bom.space_id, bom.tool("update_part"), {"id": part_id, "sku": sku, "name": f"writer-{n}", "unit_cost": n})
        finally:
            client.close()

    try:
        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(write, range(1, 13)))
    finally:
        agent.client.trace = quiet
    failed = [r["message"][:200] for r in results if not _finished(r)]
    ctx.check(not failed, f"{len(failed)} of 12 concurrent updates failed", "\n".join(failed))
    stored = _parts(ctx, bom, sku)
    ctx.check(len(stored) == 1, f"{len(stored)} parts carry the sku after the updates")
    final = stored[0]
    ctx.check(
        final["name"] == f"writer-{final['unit_cost']}",
        f"the part ended with values from two different writers: {final}",
    )
    return f"12 concurrent updates succeeded; final state is {final['name']} / {final['unit_cost']}"


@scenario(
    id="dev.mcp.conflicting-resumes",
    category="MCP / State",
    description="add_part pauses for a missing sku. Two agents answer the same pause (same state_id) at "
    "the same moment with different skus; then the state_id is sent a third time after the run finished.",
    expected="One answer wins and creates one part; the other, and the late third call, are refused.",
    tool=TOOL,
    order=300,
    defect={
        "key": "runtime:finished-state-id-reruns-sequence",
        "severity": "P1",
        "component": "runtime",
        "title": "Re-sending a finished run's state_id runs the whole sequence again and duplicates its writes",
        "area": "Executor",
        "hypothesis": "A run is looked up by state_id without checking that it is still waiting for input, and "
        "the pending answer is not claimed atomically, so every call carrying the state_id executes the steps.",
        "fix": "Resume only a run whose status is pending (compare-and-set to running), and answer a finished or "
        "already claimed state_id with an error.",
        "leverage": 5,
    },
)
def conflicting_resumes(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "resumes")
    tag = _tag()
    paused = agent.call("add_part", name=f"Resume {tag}")
    state_id = (paused.get("payload") or {}).get("state_id")
    ctx.check(state_id and paused["payload"].get("status") == "pending", f"add_part did not pause: {paused['message'][:300]}")

    def answer(sku: str) -> dict:
        client = agent.client.clone()
        try:
            return client.mcp_call(bom.space_id, bom.tool("add_part"), {"state_id": state_id, "sku": sku})
        finally:
            client.close()

    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(answer, [f"RES-{tag}-1", f"RES-{tag}-2"]))
    late = agent.call("add_part", state_id=state_id, sku=f"RES-{tag}-3")
    stored = [row["sku"] for row in _parts(ctx, bom, f"RES-{tag}")]
    ctx.check(
        len(stored) == 1,
        f"one paused run created {len(stored)} parts: {stored}",
        "\n".join(
            [f"answer {i} -> {r['message'][:300]}" for i, r in enumerate(both, start=1)]
            + [f"late third call -> {late['message'][:300]}"]
        ),
    )
    return "one answer was applied; the others were refused"


@scenario(
    id="dev.mcp.conflicting-links",
    category="MCP / State",
    description="Twelve agents record the same link (bicycle contains wheel, quantity 2) at the same "
    "moment. Then one agent records it again with quantity 5, and once more with no quantity.",
    expected="One 'contains' link joins the two parts throughout, and it ends with quantity 5.",
    tool=TOOL,
    order=310,
    defect={
        "key": "graph:relink-creates-parallel-relationship",
        "severity": "P2",
        "component": "graph",
        "title": "Linking the same two records again with a different property value adds a second link instead of changing the first",
        "area": "Relationships",
        "hypothesis": "The composer puts every relationship property inside the MERGE pattern, so a link is matched "
        "on its property values as well as its endpoints, and a relationship has no identity of its own.",
        "fix": "MERGE on endpoints and relationship label only and apply properties with SET, or let the "
        "relationship definition declare its cardinality.",
        "leverage": 3,
    },
)
def conflicting_links(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "links")
    tag = _tag()
    bike, wheel = agent.add_part(f"LK-{tag}-BIKE"), agent.add_part(f"LK-{tag}-WHEEL")

    def link(_: int) -> dict:
        client = agent.client.clone()
        try:
            return client.mcp_call(bom.space_id, bom.tool("link_parts"), {"parent": bike, "child": wheel, "quantity": 2})
        finally:
            client.close()

    ctx.step("12 concurrent link_parts {parent: <bike>, child: <wheel>, quantity: 2}")
    quiet = agent.client.trace
    agent.client.trace = []
    try:
        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(link, range(12)))
    finally:
        agent.client.trace = quiet
    ctx.check(all(_finished(r) for r in results), "some of the 12 identical concurrent links failed")
    raced = _links(ctx, bike, wheel)
    ctx.check(raced == [2], f"12 identical concurrent links left {len(raced)} links: {raced}")
    agent.call("link_parts", parent=bike, child=wheel, quantity=5)
    agent.call("link_parts", parent=bike, child=wheel)
    stored = _links(ctx, bike, wheel)
    rows = agent.rows("direct_components", sku=f"LK-{tag}-BIKE")
    ctx.check(
        stored == [5],
        f"after re-linking with quantity 5 and then with no quantity, {len(stored)} links join the two parts "
        f"(quantities {stored})",
        f"Neo4j quantities: {stored}\ndirect_components -> {rows}",
    )
    return "one link, quantity 5"


@scenario(
    id="dev.mcp.type-definition-tools",
    category="MCP / Tools",
    description="Define a new type with create_operation and its default arguments (the documented way), "
    "then list the tools an agent sees.",
    expected="Defining a type does not add a tool to the agent's list.",
    tool=TOOL,
    order=320,
    defect={
        "key": "mcp:type-definition-operations-listed-as-agent-tools",
        "severity": "P2",
        "component": "mcp",
        "title": "Type-definition operations are listed as agent tools: 'create_part' takes no inputs and re-creates the type",
        "area": "MCP gateway",
        "hypothesis": "create_operation publishes every new operation as a one-step sequence unless "
        "add_as_sequence is false, and the gateway lists every runnable sequence, whatever its node label.",
        "fix": "Default add_as_sequence to false for SCHEMA operations (authoring MCP and chat), or leave "
        "create-SCHEMA sequences out of tools/list.",
        "leverage": 3,
    },
)
def type_definition_tools(ctx):
    bom = bom_fixture(ctx)
    builder = BomBuilder(ctx.authoring(bom.space_id), ctx.admin, bom.space_id, prefix=new_prefix("w"))
    label = builder.label("widget")
    created = builder.call(
        "create_operation",
        name=f"{label} type",
        operation="create",
        node_label="SCHEMA",
        attributive_label=label,
        execute=True,
        schema_properties=[{"key": "name", "value_type": "string", "is_required": True, "is_label": True}],
    )
    try:
        agent = agent_for(ctx, bom, "tool-list")
        listed = [
            {"title": t.get("title"), "inputs": sorted(set(t["inputSchema"]["properties"]) - {"state_id"})}
            for t in agent.client.mcp_tools(bom.space_id)
            if t["name"] == created.get("sequence_id")
        ]
        ctx.check(
            not listed,
            f"defining the type {label} added an agent tool: {listed}",
            f"create_operation -> {json.dumps(created)[:600]}",
        )
    finally:
        if created.get("sequence_id"):
            builder.remove("delete_operation", operation_id=created["sequence_id"])
        builder.remove("delete_schema", attributive_label=label)
    return "the type definition is not an agent tool"


@scenario(
    id="dev.mcp.parameter-descriptions",
    category="MCP / Tools",
    description="add_part's inputs were saved with descriptions ('stock keeping unit, unique per part', "
    "...), the field the builder labels 'shown to MCP agents in the tool's input schema'. Read the tool's "
    "inputSchema as an agent.",
    expected="Each input's description starts with the author's text.",
    tool=TOOL,
    order=330,
    defect={
        "key": "mcp:parameter-descriptions-never-reach-agents",
        "severity": "P2",
        "component": "mcp",
        "title": "Parameter descriptions written for agents never appear in a tool's inputSchema",
        "area": "Tool schemas",
        "hypothesis": "Engine/server/execution_compose.py _to_step_parameters() does not copy 'description' into "
        "the composed package, which is what mcp_gateway.build_input_schema() reads.",
        "fix": "Copy a non-empty description in _to_step_parameters() and assert it in a gateway test.",
        "leverage": 5,
    },
)
def parameter_descriptions(ctx):
    bom = bom_fixture(ctx)
    saved = ctx.authoring(bom.space_id).call("get_operation", operation_id=bom.operations["add_part"])
    agent = agent_for(ctx, bom, "descriptions")
    tool = next(t for t in agent.client.mcp_tools(bom.space_id) if t["name"] == bom.tool("add_part"))
    shown = {name: prop.get("description") for name, prop in tool["inputSchema"]["properties"].items() if name != "state_id"}
    ctx.check(
        "stock keeping unit" in json.dumps(saved),
        "the saved operation no longer carries the parameter description",
    )
    ctx.check(
        "stock keeping unit" in str(shown.get("sku")),
        f"the agent sees these input descriptions: {shown}",
        json.dumps(tool, indent=2)[:2000],
    )
    return "the author's descriptions lead the input schema"
