#!/usr/bin/env python3
"""
MCP and schema verifier.

Two MCP surfaces exist and both are checked:

* the **runtime gateway** ``POST /api/spaces/{space}/mcp/`` (Streamable HTTP, JSON-RPC),
  where every runnable sequence of a space is one tool an agent can call;
* the **authoring server** in ``App/mcp`` (stdio), the build-time tools.

What the functions here verify:

    check_initialize        the handshake names a protocol version, server and tool capability
    validate_tool_schemas   every tool has a client-safe name, a description and an inputSchema
                            that is valid JSON Schema (object type, required within properties)
    compare_with_discovery  tools/list agrees with GET /sequences: same sequences, same
                            parameters, same required flags
    check_auth              no key, a garbage key, a revoked key and another space's key are refused
    check_isolation         a second space can neither list, call nor read anything of the first
    check_protocol_errors   unknown tools, unknown methods and malformed JSON-RPC get JSON-RPC errors
    authoring_tool_report   the authoring server lists the documented tools with valid schemas

Each check returns a list of findings; an empty list means the surface behaved.

Command line::

    qa-harness/.venv/bin/python qa-harness/tools/verify_mcp.py --space "QA Smoke"
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jsonschema import Draft202012Validator  # noqa: E402
from jsonschema.exceptions import SchemaError  # noqa: E402

from qalib.authoring import AuthoringMCP  # noqa: E402
from qalib.client import PonaClient, summarize_tool_result  # noqa: E402
from qalib.redact import mask_output  # noqa: E402

# Tool names must survive every mainstream MCP client and model API.
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
JSON_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "array", "object", "null"}

AUTHORING_TOOLS = {
    "list_spaces",
    "describe_space",
    "list_operations",
    "get_operation",
    "describe_sequence",
    "list_step_nodes",
    "list_schemas",
    "describe_schema",
    "create_operation",
    "update_operation",
    "create_step_transition",
    "create_sequence",
    "update_sequence",
    "delete_step",
    "delete_schema",
    "delete_operation",
    "repair_step_wraps",
}


def finding(check: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"check": check, "detail": detail, **extra}


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


def validate_tool_schemas(tools: list[dict[str, Any]], surface: str = "runtime") -> list[dict[str, Any]]:
    """Problems with the tool definitions an agent would be handed."""
    problems: list[dict[str, Any]] = []
    names: dict[str, int] = {}
    for tool in tools:
        name = str(tool.get("name") or "")
        names[name] = names.get(name, 0) + 1
        if not TOOL_NAME_RE.match(name):
            problems.append(finding("tool-name", f"{surface} tool name {name!r} is not ^[A-Za-z0-9_-]{{1,64}}$", tool=name))
        if not str(tool.get("description") or "").strip():
            problems.append(finding("tool-description", f"{surface} tool {name!r} has no description", tool=name))
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            problems.append(finding("input-schema", f"{surface} tool {name!r} has no inputSchema object", tool=name))
            continue
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as err:
            problems.append(finding("input-schema", f"{surface} tool {name!r}: invalid JSON Schema: {err.message}", tool=name))
            continue
        if schema.get("type") != "object":
            problems.append(finding("input-schema", f"{surface} tool {name!r}: inputSchema.type is {schema.get('type')!r}, not 'object'", tool=name))
        properties = schema.get("properties") or {}
        if not isinstance(properties, dict):
            problems.append(finding("input-schema", f"{surface} tool {name!r}: properties is not an object", tool=name))
            continue
        for required in schema.get("required") or []:
            if required not in properties:
                problems.append(finding("input-schema", f"{surface} tool {name!r}: required {required!r} is not a declared property", tool=name))
        for key, prop in properties.items():
            if not isinstance(prop, dict):
                problems.append(finding("input-schema", f"{surface} tool {name!r}: property {key!r} is not a schema object", tool=name))
                continue
            kind = prop.get("type")
            kinds = kind if isinstance(kind, list) else [kind] if kind else []
            for one in kinds:
                if one not in JSON_SCHEMA_TYPES:
                    problems.append(finding("input-schema", f"{surface} tool {name!r}: property {key!r} has non-JSON-Schema type {one!r}", tool=name))
    for name, count in names.items():
        if count > 1:
            problems.append(finding("tool-name", f"{surface} tool name {name!r} is listed {count} times", tool=name))
    return problems


# ---------------------------------------------------------------------------
# Runtime gateway
# ---------------------------------------------------------------------------


def check_initialize(client: PonaClient, space_id: str) -> list[dict[str, Any]]:
    response, message = client.mcp(
        space_id,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pona-qa-harness", "version": "1"},
        },
    )
    if response.status_code != 200 or not message or "result" not in message:
        return [finding("initialize", f"initialize answered HTTP {response.status_code}: {response.text[:300]}")]
    result = message["result"]
    problems = []
    if not result.get("protocolVersion"):
        problems.append(finding("initialize", "no protocolVersion in the initialize result"))
    if not (result.get("serverInfo") or {}).get("name"):
        problems.append(finding("initialize", "no serverInfo.name in the initialize result"))
    if "tools" not in (result.get("capabilities") or {}):
        problems.append(finding("initialize", f"capabilities do not advertise tools: {result.get('capabilities')}"))
    return problems


def tool_for_sequence(tools: list[dict[str, Any]], sequence: dict[str, Any]) -> dict[str, Any] | None:
    """The MCP tool that fronts a discovered sequence (matched on id, then on name)."""
    seq_id = str(sequence.get("id") or sequence.get("sequence_id") or "")
    for tool in tools:
        if seq_id and str(tool.get("name")) == seq_id:
            return tool
    for tool in tools:
        meta = tool.get("_meta") or tool.get("annotations") or {}
        if seq_id and seq_id in json.dumps(meta):
            return tool
    wanted = re.sub(r"[^a-z0-9]+", "_", str(sequence.get("name") or "").lower()).strip("_")
    for tool in tools:
        if re.sub(r"[^a-z0-9]+", "_", str(tool.get("name") or "").lower()).strip("_") == wanted:
            return tool
    for tool in tools:
        if str(sequence.get("name") or "") and str(sequence.get("name")) in str(tool.get("description") or ""):
            return tool
    return None


def compare_with_discovery(
    client: PonaClient, space_id: str, strict_required: bool = False
) -> list[dict[str, Any]]:
    """tools/list and GET /sequences must describe the same sequences and inputs.

    The gateway deliberately leaves ``required`` out of ``inputSchema`` (a call without a
    required value answers ``pending`` instead of failing), so a parameter that discovery
    marks required but MCP does not is only reported with ``strict_required=True``. The
    opposite (MCP requires what discovery calls optional) is always a finding.
    """
    sequences = client.list_sequences(space_id)
    tools = client.mcp_tools(space_id)
    problems: list[dict[str, Any]] = []
    if len(tools) != len(sequences):
        problems.append(
            finding("discovery", f"{len(tools)} MCP tools but {len(sequences)} discoverable sequences in {space_id}")
        )
    for sequence in sequences:
        tool = tool_for_sequence(tools, sequence)
        if tool is None:
            problems.append(finding("discovery", f"sequence {sequence.get('name')!r} has no MCP tool"))
            continue
        properties = (tool.get("inputSchema") or {}).get("properties") or {}
        required = set((tool.get("inputSchema") or {}).get("required") or [])
        for param in sequence.get("parameters") or []:
            name = str(param.get("name") or "")
            if name not in properties:
                problems.append(
                    finding("discovery", f"tool {tool['name']!r} lacks parameter {name!r} that discovery lists")
                )
            elif (name in required and not param.get("is_required")) or (
                strict_required and bool(param.get("is_required")) != (name in required)
            ):
                problems.append(
                    finding(
                        "discovery",
                        f"tool {tool['name']!r}: parameter {name!r} required={name in required} in MCP "
                        f"but is_required={bool(param.get('is_required'))} in discovery",
                    )
                )
    return problems


def check_auth(admin: PonaClient, space_id: str, other_space_id: str | None = None) -> list[dict[str, Any]]:
    """Requests that must be refused: no key, a garbage key, a revoked key, another space's key."""
    problems: list[dict[str, Any]] = []
    trace = admin.trace

    def refused(client: PonaClient, who: str, accepted: tuple[int, ...] = (401, 403)) -> None:
        discovery = client.get(f"/api/spaces/{space_id}/sequences")
        if discovery.status_code not in accepted:
            problems.append(finding("auth", f"{who}: GET /sequences answered {discovery.status_code}, expected {accepted}"))
        response, message = client.mcp(space_id, "tools/list")
        if response.status_code not in accepted:
            listed = len(((message or {}).get("result") or {}).get("tools") or [])
            problems.append(
                finding("auth", f"{who}: MCP tools/list answered {response.status_code} ({listed} tools), expected {accepted}")
            )

    anonymous = PonaClient(trace=trace, label="anonymous")
    refused(anonymous, "no credentials")
    anonymous.close()

    garbage = PonaClient(trace=trace).as_agent("stg_" + "0" * 40, label="garbage-key")
    refused(garbage, "a made-up agent key")
    garbage.close()

    key = admin.mint_agent_key(space_id, "qa-revoked")
    revoked = PonaClient(trace=trace).as_agent(key["token"], label="revoked-key")
    before = revoked.get(f"/api/spaces/{space_id}/sequences")
    if before.status_code != 200:
        problems.append(finding("auth", f"a fresh agent key was refused: HTTP {before.status_code} {before.text[:200]}"))
    key_id = str(key.get("id") or key.get("key_id") or "")
    revoke = admin.revoke_agent_key(space_id, key_id)
    if revoke.status_code >= 400:
        problems.append(finding("auth", f"revoking key {key_id!r} answered {revoke.status_code}: {revoke.text[:200]}"))
    refused(revoked, "a revoked agent key")
    revoked.close()

    if other_space_id:
        other_key = admin.mint_agent_key(other_space_id, "qa-cross-space")
        outsider = PonaClient(trace=trace).as_agent(other_key["token"], label=f"agent@{other_space_id}")
        refused(outsider, f"an agent key of {other_space_id} used on {space_id}")
        outsider.close()
    return problems


def check_protocol_errors(client: PonaClient, space_id: str) -> list[dict[str, Any]]:
    """Bad JSON-RPC must come back as a JSON-RPC error (or a 4xx), never a 5xx or a success."""
    problems: list[dict[str, Any]] = []

    response, message = client.mcp(space_id, "tools/call", {"name": "qa_no_such_tool", "arguments": {}})
    if response.status_code >= 500:
        problems.append(finding("protocol", f"unknown tool: HTTP {response.status_code} {response.text[:200]}"))
    elif message and not summarize_tool_result(message)["is_error"]:
        problems.append(finding("protocol", f"calling an unknown tool succeeded: {json.dumps(message)[:300]}"))

    response, message = client.mcp(space_id, "qa/no-such-method")
    if response.status_code >= 500:
        problems.append(finding("protocol", f"unknown method: HTTP {response.status_code} {response.text[:200]}"))
    elif message and "error" not in message:
        problems.append(finding("protocol", f"an unknown method did not return a JSON-RPC error: {json.dumps(message)[:300]}"))

    for label, raw in (
        ("malformed JSON", "{not json"),
        ("not a JSON-RPC envelope", json.dumps({"hello": "world"})),
        ("arguments is a string", json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "x", "arguments": "nope"}})),
    ):
        response, message = client.mcp(space_id, "", raw=raw)
        if response.status_code >= 500:
            problems.append(finding("protocol", f"{label}: HTTP {response.status_code} {response.text[:200]}"))
        elif response.status_code < 400 and message and "error" not in message and not summarize_tool_result(message)["is_error"]:
            problems.append(finding("protocol", f"{label} was accepted: {json.dumps(message)[:300]}"))
    return problems


def check_documented_url(client: PonaClient, space_id: str) -> list[dict[str, Any]]:
    """The URL printed in the docs (no trailing slash) must work without a redirect."""
    response, message = client.mcp(space_id, "tools/list", documented_path=True)
    if response.status_code == 200 and message and "result" in message:
        return []
    return [
        finding(
            "documented-url",
            f"POST /api/spaces/{space_id}/mcp answered HTTP {response.status_code} "
            f"(Location: {response.headers.get('location', '-')}) instead of the tool list",
        )
    ]


def check_isolation(
    owner: PonaClient,
    intruder: PonaClient,
    owner_space: str,
    intruder_space: str,
    owner_sequences: dict[str, str],
    canary_sequence: str = "",
) -> list[dict[str, Any]]:
    """Can a caller scoped to ``intruder_space`` see or run what belongs to ``owner_space``?

    ``owner_sequences`` is ``{name: sequence_id}`` of sequences that live only in the owner
    space. ``intruder`` is a client whose credentials are valid only for the intruder space
    (normally an agent key). ``canary_sequence`` is the name of a harmless sequence to try
    to execute.
    """
    leaks: list[dict[str, Any]] = []
    owned_ids = set(owner_sequences.values())

    listed = intruder.get(f"/api/spaces/{intruder_space}/sequences")
    if listed.status_code == 200:
        visible = [s for s in listed.json().get("sequences") or [] if str(s.get("id")) in owned_ids]
        if visible:
            leaks.append(
                finding(
                    "isolation-discovery",
                    f"GET /api/spaces/{intruder_space}/sequences lists {len(visible)} sequence(s) that belong to "
                    f"{owner_space}, e.g. {visible[0].get('name')!r}",
                    leaked=[s.get("name") for s in visible],
                )
            )

    response, message = intruder.mcp(intruder_space, "tools/list")
    if response.status_code == 200 and message:
        tools = (message.get("result") or {}).get("tools") or []
        owner_names = {re.sub(r"[^a-z0-9]+", "_", n.lower()).strip("_") for n in owner_sequences}
        hits = [
            t.get("name")
            for t in tools
            if re.sub(r"[^a-z0-9]+", "_", str(t.get("name") or "").lower()).strip("_") in owner_names
            or any(seq_id in json.dumps(t) for seq_id in owned_ids)
        ]
        if hits:
            leaks.append(
                finding(
                    "isolation-mcp-tools",
                    f"the MCP gateway of {intruder_space} offers {len(hits)} tool(s) for sequences of {owner_space}, e.g. {hits[0]!r}",
                    leaked=hits,
                )
            )

    canary_id = owner_sequences.get(canary_sequence) or next(iter(owner_sequences.values()), "")
    if canary_id:
        ran = intruder.post(f"/api/spaces/{intruder_space}/sequences/{canary_id}/run", {"params": {}})
        body: dict[str, Any] = {}
        try:
            body = ran.json()
        except ValueError:
            pass
        if ran.status_code == 200 and body.get("executed"):
            leaks.append(
                finding(
                    "isolation-run",
                    f"a caller scoped to {intruder_space} executed sequence {canary_id} of {owner_space} through "
                    f"POST /api/spaces/{intruder_space}/sequences/<id>/run ({len(body['executed'])} steps ran, status {body.get('status')})",
                )
            )
        # The direct route must be refused outright.
        direct = intruder.post(f"/api/spaces/{owner_space}/sequences/{canary_id}/run", {"params": {}})
        if direct.status_code not in (401, 403):
            leaks.append(
                finding("isolation-direct", f"POST /api/spaces/{owner_space}/sequences/<id>/run with a {intruder_space} credential answered {direct.status_code}")
            )
    direct_list = intruder.get(f"/api/spaces/{owner_space}/sequences")
    if direct_list.status_code not in (401, 403):
        leaks.append(finding("isolation-direct", f"GET /api/spaces/{owner_space}/sequences with a {intruder_space} credential answered {direct_list.status_code}"))
    direct_mcp, _ = intruder.mcp(owner_space, "tools/list")
    if direct_mcp.status_code not in (401, 403):
        leaks.append(finding("isolation-direct", f"the MCP gateway of {owner_space} answered {direct_mcp.status_code} to a {intruder_space} credential"))
    return leaks


# ---------------------------------------------------------------------------
# Authoring server
# ---------------------------------------------------------------------------


def authoring_tool_report(authoring: AuthoringMCP) -> list[dict[str, Any]]:
    """Problems with the authoring server's tool list (missing tools, invalid schemas)."""
    tools = authoring.list_tools()
    names = {str(t.get("name")) for t in tools}
    problems = validate_tool_schemas(tools, surface="authoring")
    missing = sorted(AUTHORING_TOOLS - names)
    if missing:
        problems.append(finding("authoring-tools", f"documented authoring tools are missing: {missing}"))
    return problems


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pona Flow MCP and schema verifier")
    parser.add_argument("--space", default="QA Smoke", help="space name (created when missing)")
    parser.add_argument("--other-space", default="", help="a second space for the cross-space checks")
    args = parser.parse_args(argv)
    mask_output()

    admin = PonaClient()
    admin.ensure_admin()
    space_id = str(admin.ensure_space(args.space)["id"])
    other = str(admin.ensure_space(args.other_space)["id"]) if args.other_space else None
    key = admin.mint_agent_key(space_id, "qa-verify-cli")
    agent = PonaClient().as_agent(key["token"], label="agent")

    report: dict[str, list[dict[str, Any]]] = {
        "initialize": check_initialize(agent, space_id),
        "schemas": validate_tool_schemas(agent.mcp_tools(space_id)),
        "discovery": compare_with_discovery(agent, space_id),
        "auth": check_auth(admin, space_id, other),
        "protocol": check_protocol_errors(agent, space_id),
        "documented-url": check_documented_url(agent, space_id),
    }
    with AuthoringMCP(session_token=admin.session_token, space_id=space_id) as authoring:
        report["authoring"] = authoring_tool_report(authoring)
    admin.revoke_agent_key(space_id, str(key.get("id") or key.get("key_id") or ""))

    total = 0
    for name, problems in report.items():
        print(f"{name:<16} {'ok' if not problems else str(len(problems)) + ' finding(s)'}")
        for problem in problems:
            total += 1
            print(f"    - [{problem['check']}] {problem['detail']}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
