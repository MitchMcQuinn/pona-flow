"""MCP smoke: the runtime gateway an agent connects to, and the authoring server."""

import verify_mcp as vm
from qalib import scenario
from qalib.fixtures import runtime_fixtures, smoke_space

TOOL = "verify_mcp"


def _report(ctx, findings, what: str) -> None:
    ctx.check(
        not findings,
        f"{what}: {len(findings)} finding(s), first: {findings[0]['detail'] if findings else ''}",
        "\n".join(f"[{f['check']}] {f['detail']}" for f in findings),
    )


@scenario(
    id="smoke.mcp.handshake-and-schemas",
    category="MCP / Schemas",
    description="Connect to the space's MCP gateway with an agent key, initialize, and list tools.",
    expected="The handshake names a protocol version and server; every tool has a client-safe "
    "name, a description and an inputSchema that is valid JSON Schema.",
    tool=TOOL,
    order=200,
)
def handshake_and_schemas(ctx):
    space_id = smoke_space(ctx)
    runtime_fixtures(ctx, space_id)
    agent = ctx.agent(space_id, "qa-mcp-smoke")
    _report(ctx, vm.check_initialize(agent, space_id), "initialize")
    tools = agent.mcp_tools(space_id)
    ctx.check(tools, "tools/list returned no tools although the space has sequences")
    _report(ctx, vm.validate_tool_schemas(tools), "tool schemas")
    return f"handshake ok; {len(tools)} tools with valid schemas"


@scenario(
    id="smoke.mcp.discovery-parity",
    category="MCP / Schemas",
    description="Compare MCP tools/list with REST discovery (GET /sequences) for the same key.",
    expected="One tool per discoverable sequence, with the same parameters.",
    tool=TOOL,
    order=210,
)
def discovery_parity(ctx):
    space_id = smoke_space(ctx)
    runtime_fixtures(ctx, space_id)
    agent = ctx.agent(space_id, "qa-mcp-parity")
    _report(ctx, vm.compare_with_discovery(agent, space_id), "MCP vs discovery")
    return f"{len(agent.mcp_tools(space_id))} tools match discovery"


@scenario(
    id="smoke.mcp.tool-call",
    category="MCP / Runtime",
    description="Call sequences as MCP tools: a plain run, then a run that pauses for a required "
    "parameter and is resumed with the returned state_id.",
    expected="The linear tool returns the finished run; the create tool returns a pending payload "
    "naming the missing parameter, then finishes when called again with state_id and the value.",
    tool=TOOL,
    order=220,
)
def tool_call(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    agent = ctx.agent(space_id, "qa-mcp-call")

    linear = agent.mcp_call(space_id, fixtures.sequences["linear"], {})
    payload = linear["payload"] or {}
    ctx.check(not linear["is_error"], f"the linear tool returned an error: {linear['message'][:300]}")
    ctx.check(payload.get("status") == "inactive", f"linear tool status {payload.get('status')!r}")
    ctx.check((payload.get("resolved") or {}).get("trail") == "a.b.c.", f"linear tool trail {payload.get('resolved')}")

    create = fixtures.sequences["create ticket"]
    paused = agent.mcp_call(space_id, create, {})["payload"] or {}
    ctx.check(paused.get("status") == "pending", f"calling without the title returned {paused.get('status')!r}, expected pending")
    asked = [p.get("name") for p in paused.get("parameters") or []]
    ctx.check(asked == ["title"], f"the pending payload asks for {asked}, expected ['title']")
    title = f"mcp ticket {ctx.run_id[-13:]}"
    resumed = agent.mcp_call(space_id, create, {"state_id": paused.get("state_id"), "title": title})["payload"] or {}
    ctx.check(resumed.get("status") == "inactive", f"the resumed call ended {resumed.get('status')!r}")
    count = ctx.graph.scalar("MATCH (n:INSTANCE {title: $title}) RETURN count(n) AS c", title=title)
    ctx.check(count == 1, f"{count} record(s) titled {title!r} in Neo4j after the MCP call, expected 1")
    return "linear tool ran; create tool paused for title, resumed, and wrote one record"


@scenario(
    id="smoke.mcp.auth",
    category="MCP / Auth",
    description="Try the gateway and REST discovery with no key, a made-up key, a revoked key and "
    "a key that belongs to another space.",
    expected="Every one of them is refused with 401 or 403; a fresh key works until it is revoked.",
    tool=TOOL,
    order=230,
)
def auth(ctx):
    space_id = smoke_space(ctx)
    other = ctx.space("QA Other", "second space for cross-space checks")
    _report(ctx, vm.check_auth(ctx.admin, space_id, other), "auth")
    return "anonymous, made-up, revoked and other-space keys were all refused"


@scenario(
    id="smoke.mcp.protocol-errors",
    category="MCP / Robustness",
    description="Send the gateway an unknown method and malformed JSON-RPC bodies.",
    expected="Each gets a JSON-RPC error or a 4xx, never a 5xx.",
    tool=TOOL,
    order=240,
)
def protocol_errors(ctx):
    space_id = smoke_space(ctx)
    agent = ctx.agent(space_id, "qa-mcp-protocol")
    findings = vm.check_protocol_errors(agent, space_id)
    # Calling an unknown tool "succeeds"; that one is tracked by reg.runtime.unknown-sequence.
    findings = [f for f in findings if "unknown tool succeeded" not in f["detail"]]
    _report(ctx, findings, "protocol errors")
    return "unknown method and malformed bodies were rejected cleanly"


@scenario(
    id="smoke.mcp.authoring-tools",
    category="MCP / Authoring",
    description="Start the authoring MCP server and list its tools.",
    expected="All 17 documented tools are listed with valid JSON Schema inputs, and list_spaces "
    "returns the spaces of this instance.",
    tool=TOOL,
    order=250,
)
def authoring_tools(ctx):
    space_id = smoke_space(ctx)
    authoring = ctx.authoring(space_id)
    _report(ctx, vm.authoring_tool_report(authoring), "authoring tools")
    spaces = authoring.call("list_spaces")
    listed = [s.get("id") for s in (spaces.get("spaces") if isinstance(spaces, dict) else spaces) or []]
    ctx.check(space_id in listed, f"list_spaces returned {listed}, missing {space_id}")
    return f"{len(vm.AUTHORING_TOOLS)} authoring tools valid; list_spaces sees {len(listed)} space(s)"
