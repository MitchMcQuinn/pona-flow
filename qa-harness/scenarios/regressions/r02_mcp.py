"""MCP defects found while building the harness (authoring server and runtime gateway)."""

import json

import verify_mcp as vm
from qalib import scenario
from qalib.authoring import ToolError
from qalib.fixtures import runtime_fixtures, smoke_space


@scenario(
    id="reg.mcp.authoring-agent-key",
    category="MCP / Authoring",
    description="Launch the authoring MCP exactly as Docs/MCP-AUTHORING.md says (App/mcp/run-mcp.sh "
    "with PONA_FLOW_KEY set to a space agent key) and call list_spaces and describe_space.",
    expected="The tools answer with the space the key belongs to.",
    tool="verify_mcp",
    order=400,
    defect={
        "key": "mcp:authoring-rejects-agent-keys",
        "severity": "P1",
        "component": "mcp",
        "title": "Authoring MCP is unusable as documented: every tool answers 'Not signed in.' with an agent key",
        "area": "Authoring MCP / Docs",
        "hypothesis": "The authoring tools call the dashboard's authoring routes, which depend on "
        "auth.current_principal (a signed-in human session). Agent keys are only accepted on sequence "
        "discovery/run and the runtime MCP gateway. Docs/MCP-AUTHORING.md tells the reader to mint an agent "
        "key and export PONA_FLOW_KEY, while public-docs/api.md section 3.3 says authoring needs a session.",
        "fix": "Accept agent keys (with an authoring permission on the key's role) on the authoring routes, "
        "or document a supported way to give the authoring server a session and make the server say so at startup.",
        "leverage": 5,
    },
)
def authoring_with_agent_key(ctx):
    space_id = smoke_space(ctx)
    key = ctx.admin.mint_agent_key(space_id, "qa-authoring-stock")
    authoring = ctx.authoring(space_id, stock=True, agent_key=key["token"])
    spaces = authoring.call_raw("list_spaces", {})
    described = authoring.call_raw("describe_space", {"space_id": space_id})
    ctx.admin.revoke_agent_key(space_id, str(key.get("id") or ""))
    ctx.check(
        not spaces["is_error"] and not described["is_error"],
        f"list_spaces -> {spaces['message'][:160]!r}; describe_space -> {described['message'][:160]!r}",
        json.dumps({"list_spaces": spaces["message"], "describe_space": described["message"]}, indent=2)[:3000],
    )
    return "the stock authoring server works with an agent key"


@scenario(
    id="reg.mcp.instance-flat-create",
    category="MCP / Authoring",
    description="With create_operation, save 'create a record of an existing type' using the flat "
    "instance_properties argument the tool describes, for a type whose only key is the automatic id.",
    expected="The operation is saved (and can run), as the same intent does from the workbench.",
    tool="verify_mcp",
    order=410,
    defect={
        "key": "mcp:create-operation-instance-flat-always-rejected",
        "severity": "P1",
        "component": "mcp",
        "title": "create_operation cannot create an INSTANCE from instance_properties: 'requires a key property value'",
        "area": "Authoring MCP",
        "hypothesis": "App/authoring/src/intent.ts instanceProperties() builds the node's properties without "
        "the SCHEMA's schematic_properties, so the automatic UID key (auto_generate) is not recognised and "
        "instanceKeyRequiresValue is always true. Passing a raw `query` whose properties carry the "
        "schematic_properties from describe_schema is accepted, which is the workaround the harness uses.",
        "fix": "Have the flat INSTANCE path load the SCHEMA definition and attach each property's "
        "schematic_properties (including the auto-generated id key) before validation.",
        "leverage": 4,
    },
)
def instance_flat_create(ctx):
    space_id = smoke_space(ctx)
    builder = ctx.builder(space_id)
    schema = builder.schema("note", [{"key": "title", "value_type": "string", "is_required": True, "is_label": True}])
    result = builder.authoring.call_raw(
        "create_operation",
        {
            "space_id": space_id,
            "name": builder.label("add note"),
            "operation": "create",
            "node_label": "INSTANCE",
            "attributive_label": schema,
            "instance_properties": [{"key": "title", "value": "$title"}],
            "parameters": [{"name": "title", "is_required": True}],
            "add_as_sequence": True,
        },
    )
    ctx.check(not result["is_error"], f"create_operation was rejected: {result['message'][:300]}", result["message"][:3000])
    return "create_operation saved a create-INSTANCE operation from instance_properties"


@scenario(
    id="reg.mcp.read-alias-n1",
    category="MCP / Authoring",
    description="Save a read with return_items [{expression: 'n1.title'}], the form the tool's own "
    "description gives as its example, then run it.",
    expected="Either the save is refused with a message naming the right alias, or the run returns rows.",
    tool="verify_mcp",
    order=420,
    defect={
        "key": "mcp:read-return-items-n1-alias-fails-at-run",
        "severity": "P2",
        "component": "mcp",
        "title": "create_operation accepts the documented 'n1.<prop>' projection, then every run fails with "
        "'Variable `n1` not defined'",
        "area": "Authoring MCP",
        "hypothesis": "The composed MATCH names the node after its attributive_label, not n1. "
        "rewriteDefaultNodeAlias only rewrites a bare `n`, and nothing validates RETURN expressions against "
        "the aliases in the MATCH when the operation is saved, so the error only appears at run time.",
        "fix": "Validate return_items / set_expressions aliases at save time, and either rewrite n1 to the "
        "node's alias or change the tool description to the alias that actually works.",
        "leverage": 3,
    },
)
def read_alias_n1(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    builder = ctx.builder(space_id)
    try:
        read = builder.read_instances_operation(
            "n1 read", fixtures.ticket_schema, [{"expression": "n1.title", "alias": "found_title"}]
        )
    except ToolError as err:
        ctx.check("alias" in err.message.lower() or "n1" in err.message, f"refused, but unhelpfully: {err.message[:200]}")
        return f"the save was refused with guidance: {err.message[:120]}"
    response = ctx.admin.post(f"/api/spaces/{space_id}/sequences/{read['sequence_id']}/run", {"params": {}})
    body = response.text
    failed = response.status_code >= 400 or '"status":"error"' in body.replace(" ", "")
    ctx.check(not failed, f"the saved read fails when run: HTTP {response.status_code} {body[:300]}", body[:3000])
    return "the n1 projection ran"


@scenario(
    id="reg.mcp.documented-url",
    category="MCP / Docs",
    description="POST a tools/list request to the gateway URL exactly as printed in public-docs/api.md "
    "(/api/spaces/{space}/mcp, no trailing slash).",
    expected="HTTP 200 with the tool list.",
    tool="verify_mcp",
    order=430,
    defect={
        "key": "mcp:documented-gateway-url-redirects",
        "severity": "P2",
        "component": "mcp",
        "title": "Documented MCP URL /api/spaces/{id}/mcp answers 307 to /mcp/; the docs' curl commands return nothing",
        "area": "MCP gateway / Docs",
        "hypothesis": "The gateway is a mounted sub-application, so Starlette redirects the bare mount path to "
        "the trailing-slash path. curl (without -L) and MCP clients that do not replay a POST across a "
        "redirect get an empty 307 instead of the JSON-RPC reply.",
        "fix": "Serve the gateway on both paths (route the bare path to the same handler), or print the "
        "trailing-slash URL everywhere: docs, the agent-key dialog and the MCP config snippets.",
        "leverage": 4,
    },
)
def documented_url(ctx):
    space_id = smoke_space(ctx)
    agent = ctx.agent(space_id, "qa-doc-url")
    findings = vm.check_documented_url(agent, space_id)
    ctx.check(not findings, findings[0]["detail"] if findings else "")
    return "the documented URL returns the tool list"


@scenario(
    id="reg.mcp.operation-params-undiscovered",
    category="MCP / Schemas",
    description="A sequence whose only input is read by an operation (decision) step: $amount in "
    "'amount > 100'. Look for amount in REST discovery and in the MCP tool's inputSchema.",
    expected="The tool advertises amount, so an agent knows the sequence takes it.",
    tool="verify_mcp",
    order=440,
    defect={
        "key": "mcp:operation-step-inputs-missing-from-tool-schema",
        "severity": "P2",
        "component": "mcp",
        "title": "Inputs read by decision steps are missing from discovery and from the MCP tool inputSchema",
        "area": "MCP gateway",
        "hypothesis": "list_runnable_sequences() aggregates parameters from saved query steps only. A $name "
        "referenced in an operation step's statements is not a declared parameter, so the tool is published "
        "with no properties; an agent calling it with no arguments gets a silent 'false' branch.",
        "fix": "Collect $name references from operation steps (statements and assignments) into the sequence's "
        "parameter list, minus names produced by upstream steps.",
        "leverage": 4,
    },
)
def operation_params_undiscovered(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    agent = ctx.agent(space_id, "qa-params")
    branch_id = fixtures.sequences["branch"]
    listed = next((s for s in agent.list_sequences(space_id) if s.get("id") == branch_id), {})
    tool = next((t for t in agent.mcp_tools(space_id) if t.get("name") == branch_id), {})
    discovered = [p.get("name") for p in listed.get("parameters") or []]
    properties = sorted(((tool.get("inputSchema") or {}).get("properties") or {}).keys())
    ctx.check(
        "amount" in discovered and "amount" in properties,
        f"discovery parameters: {discovered}; MCP inputSchema properties: {properties}; neither names 'amount'",
        json.dumps({"discovery": listed, "tool": tool}, indent=2)[:3000],
    )
    return "amount is advertised in discovery and in the tool schema"
