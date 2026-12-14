"""The AI developer's first hour: define an ontology, expose it over MCP, connect an agent.

The steps are the ones a first-time developer takes, in order. A check that needs a
credential or a request shape the UI and docs do not give is written down as such.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))

import _dev_llm as llm  # noqa: E402
from _dev_bom import MAX_HOPS, agent_for, bom_fixture, bom_space  # noqa: E402

from qalib import Skip, config, scenario  # noqa: E402

MCP_ACCEPT = "application/json, text/event-stream"
TOKEN_RE = re.compile(r"stg_[A-Za-z0-9_\-]{16,}")


def _tools_list_body() -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


@scenario(
    id="dev.journey.connect-from-ui",
    category="Journey / Connect",
    description="In space settings open the agents tab, read the MCP server URL, create an agent key in "
    "the browser, and send one tools/list request to the URL exactly as shown, the way the docs' curl does.",
    expected="The tab shows an MCP URL for this space, the key is displayed once, and the URL as shown "
    "answers the request with the tool list.",
    tool="ui_driver",
    order=10,
    defect={
        "key": "mcp:documented-gateway-url-redirects",
        "severity": "P2",
        "component": "mcp",
        "title": "Documented MCP URL /api/spaces/{id}/mcp answers 307 to /mcp/; the docs' curl commands return nothing",
        "area": "MCP gateway / Docs",
        "hypothesis": "The gateway is a mounted sub-application, so the bare mount path redirects to the "
        "trailing-slash path. The agents tab and the key dialog print the bare path.",
        "fix": "Serve the gateway on both paths, or print the trailing-slash URL in the UI and the docs.",
        "leverage": 4,
    },
)
def connect_from_ui(ctx):
    space_id = bom_space(ctx)
    name = f"ui-agent-{secrets.token_hex(2)}"
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.step("open space settings (gear icon), then the agents tab")
        ui.click_testid("nav-space-settings")
        ui.click_testid("space-tab-agents")
        ui.page.wait_for_timeout(800)
        text = ui.text()
        ctx.attach(ui.shot("agents-tab"))
        shown = re.search(r"MCP server URL\s+(\S+)", text)
        ctx.check(shown, "the agents tab shows no MCP server URL", text[:1200])
        url = shown.group(1)
        ctx.check(
            url.rstrip("/").endswith(f"/api/spaces/{space_id}/mcp"),
            f"the MCP URL shown is {url!r}, not this space's gateway",
        )
        ctx.check("X-Pona-Flow-Key" in text, "the agents tab does not name the header the key goes in")
        ui.step(f"type the agent name {name!r} and press 'create key'")
        ui.page.get_by_placeholder("new agent name").fill(name)
        ui.page.get_by_role("button", name="create key").click()
        dialog = ui.wait_for('[data-testid="modal-agent-key"]', timeout_ms=10000)
        found = TOKEN_RE.search(dialog.inner_text() + " ".join(dialog.locator("input, textarea, code").evaluate_all(
            "els => els.map(e => e.value || e.innerText || '')"
        )))
        ctx.check(found, "the key-created dialog does not show the new key")
        token = found.group(0)
        ui.click_testid("modal-confirm-btn")
        ui.page.wait_for_timeout(600)
        ctx.check(TOKEN_RE.search(ui.text()) is None, "the key is still readable on the page after the dialog closed")
        ctx.check(name in ui.text(), f"the new key {name!r} is not in the keys list")
        problems = [e for e in ui.console_problems() if 'unique "key" prop' not in e]
        ctx.check(not problems, f"console errors on the agents tab: {problems[:3]}")

    ctx.step(f"POST {url} with X-Pona-Flow-Key and a tools/list body, without following redirects (curl's default)")
    with httpx.Client(timeout=20, follow_redirects=False) as http:
        response = http.post(
            url, json=_tools_list_body(), headers={"X-Pona-Flow-Key": token, "Accept": MCP_ACCEPT}
        )
        ctx.step(f"-> HTTP {response.status_code}, {len(response.content)} bytes, location: {response.headers.get('location', '-')}")
        followed = http.post(
            url.rstrip("/") + "/", json=_tools_list_body(), headers={"X-Pona-Flow-Key": token, "Accept": MCP_ACCEPT}
        )
    ctx.check(
        followed.status_code == 200 and '"tools"' in followed.text,
        f"the key created in the browser is not accepted by the gateway: HTTP {followed.status_code} {followed.text[:200]}",
    )
    ctx.check(
        response.status_code == 200 and '"tools"' in response.text,
        f"the MCP URL shown in the agents tab ({url}) answers HTTP {response.status_code} with "
        f"{len(response.content)} bytes; the tool list is only at {url.rstrip('/')}/",
        f"POST {url}\n-> HTTP {response.status_code}\nlocation: {response.headers.get('location')}\nbody: {response.text[:300]!r}",
    )
    return f"URL shown: {url}; key created in the browser and accepted; tools listed at the URL as shown"


@scenario(
    id="dev.journey.define-ontology",
    category="Journey / Ontology",
    description="Define a bill-of-materials ontology through the authoring MCP tools: a part type "
    "(required sku, name, numeric unit cost) that contains parts with an integer quantity, and a "
    "supplier type (required name, email) that supplies parts. Then read both types back.",
    expected="Both types exist with their properties, value types and required flags, and each lists "
    "its relationship and target type.",
    tool="authoring-mcp",
    order=20,
)
def define_ontology(ctx):
    bom = bom_fixture(ctx)
    authoring = ctx.authoring(bom.space_id)
    described_part = authoring.call("describe_schema", attributive_label=bom.part)
    described_supplier = authoring.call("describe_schema", attributive_label=bom.supplier)
    part, part_out = described_part["definition"], described_part.get("outgoing") or []
    supplier, supplier_links = described_supplier["definition"], described_supplier.get("outgoing") or []
    props = {p["key"]: p for p in part["schemata"]}
    ctx.check({"sku", "name", "unit_cost"} <= set(props), f"part properties are {sorted(props)}")
    ctx.check(props["sku"]["is_required"] is True, "sku was defined as required and came back optional")
    ctx.check(props["unit_cost"]["value_type"] == "number", f"unit_cost came back as {props['unit_cost']['value_type']}")
    outgoing = {(o.get("rel_attributive_label"), o.get("target_attributive_label")) for o in part_out}
    ctx.check(
        (bom.contains, bom.part) in outgoing,
        f"the part type does not list its 'contains' relationship to itself: {sorted(outgoing)}",
        json.dumps(described_part, indent=2)[:2000],
    )
    quantity = [
        s
        for o in part_out
        if o.get("rel_attributive_label") == bom.contains
        for s in o.get("rel_schemata") or []
        if s.get("key") == "quantity"
    ]
    ctx.check(
        quantity and quantity[0].get("value_type") == "integer",
        f"the contains relationship does not carry an integer quantity: {quantity}",
    )
    supplier_out = {(o.get("rel_attributive_label"), o.get("target_attributive_label")) for o in supplier_links}
    ctx.check(
        (bom.supplies, bom.part) in supplier_out,
        f"the supplier type does not list 'supplies' -> part: {sorted(supplier_out)}",
    )
    email = {p["key"]: p for p in supplier["schemata"]}.get("email") or {}
    ctx.check(email.get("format") == "email", f"supplier.email came back with format {email.get('format')!r}")
    built = f"authored in {bom.built_seconds}s this run" if ctx.shared.get("dev_bom_fresh") else "authored by an earlier run"
    return f"types {bom.part} and {bom.supplier} with relationships {bom.contains} and {bom.supplies} ({built})"


@scenario(
    id="dev.journey.mcp-round-trip",
    category="Journey / MCP",
    description="With a new agent key: list the tools, create a part through the add_part tool, read it "
    "back through find_part, and check the record in Neo4j. Time the whole exchange.",
    expected="Every published tool is listed with typed input schemas; the write returns the new record's id; the read "
    "returns what was written; the graph holds one matching record; all within five seconds.",
    tool="verify_mcp",
    order=30,
)
def mcp_round_trip(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "round-trip")
    started = time.monotonic()
    tools = {t["name"]: t for t in agent.client.mcp_tools(bom.space_id)}
    missing = [short for short, tool_id in bom.tools.items() if tool_id not in tools]
    ctx.check(not missing, f"tools/list does not include the published tools {missing}")
    add = tools[bom.tool("add_part")]
    properties = add["inputSchema"]["properties"]
    ctx.check(add.get("title") == bom.title("add_part"), f"add_part is titled {add.get('title')!r}")
    ctx.check(
        properties.get("unit_cost", {}).get("type") == "number" and properties.get("sku", {}).get("type") == "string",
        f"add_part's input types are {{sku: {properties.get('sku')}, unit_cost: {properties.get('unit_cost')}}}",
    )
    sku = f"RT-{secrets.token_hex(3)}"
    part_id = agent.add_part(sku, "Round trip", 12.5)
    rows = agent.rows("find_part", sku=sku)
    seconds = time.monotonic() - started
    ctx.check(
        rows == [{"part_id": part_id, "part_sku": sku, "part_name": "Round trip", "part_unit_cost": 12.5}],
        f"find_part returned {rows}",
    )
    stored = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label, sku: $sku}) RETURN n.id AS id, n.unit_cost AS cost",
        label=bom.part,
        sku=sku,
    )
    ctx.check(stored == [{"id": part_id, "cost": 12.5}], f"Neo4j holds {stored} for sku {sku}")
    ctx.check(seconds < 5, f"list + write + read took {seconds:.1f}s")
    return f"{len(tools)} tools listed; wrote and read back {sku} in {seconds:.2f}s"


SDK_CLIENT = r'''
import asyncio, json, os, sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main(url, tool, sku):
    async with streamablehttp_client(url, headers={"X-Pona-Flow-Key": os.environ["QA_AGENT_KEY"]}) as (read, write, _):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            result = await session.call_tool(tool, {"sku": sku})
            text = "".join(getattr(block, "text", "") for block in result.content)
            print(json.dumps({"server": init.serverInfo.name, "instructions": init.instructions or "",
                              "tools": len(tools.tools), "is_error": bool(result.isError), "text": text}))

asyncio.run(main(*sys.argv[1:4]))
'''


@scenario(
    id="dev.journey.sdk-client",
    category="Journey / MCP",
    description="Connect the official MCP Python SDK client (streamable HTTP) to the gateway URL exactly "
    "as the agents tab and the docs print it, list the tools and call find_part.",
    expected="The SDK client initializes, receives server instructions, lists the tools and gets the part back.",
    tool="mcp-sdk",
    order=40,
)
def sdk_client(ctx):
    python = config.REPO_ROOT / ".venv" / "bin" / "python"
    probe = subprocess.run([str(python), "-c", "import mcp"], capture_output=True, text=True)
    if probe.returncode != 0:
        raise Skip("the product virtualenv has no 'mcp' package, so there is no official SDK client to connect")
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "sdk-client")
    sku = f"SDK-{secrets.token_hex(3)}"
    agent.add_part(sku, "SDK part", 1)
    url = f"{config.API_BASE}/api/spaces/{bom.space_id}/mcp"
    ctx.step(f"MCP Python SDK: streamablehttp_client({url!r}) -> initialize, tools/list, tools/call find_part {{sku: {sku!r}}}")
    done = subprocess.run(
        [str(python), "-c", SDK_CLIENT, url, bom.tool("find_part"), sku],
        capture_output=True,
        text=True,
        timeout=90,
        env={**os.environ, "QA_AGENT_KEY": agent.client.agent_key},
    )
    output = done.stdout.strip().splitlines()
    ctx.check(
        done.returncode == 0 and output,
        "the official MCP SDK client could not complete a session against the documented URL",
        (done.stderr or done.stdout)[-2500:],
    )
    reply = json.loads(output[-1])
    ctx.check(not reply["is_error"] and sku in reply["text"], f"find_part through the SDK returned {reply['text'][:300]}")
    ctx.check(reply["tools"] >= len(bom.tools), f"the SDK client listed {reply['tools']} tools")
    ctx.check(reply["instructions"].strip(), "the server sent no instructions (the space description) on initialize")
    return f"SDK client connected to {url} (it follows the redirect), listed {reply['tools']} tools, read {sku}"


AGENT_SYSTEM = (
    "You maintain a bill of materials through the tools you are given. Use only the tools; never "
    "invent ids. When a tool needs a part id, look the part up first. Finish with a short plain-text "
    "summary of what you did and what you found."
)


@scenario(
    id="dev.journey.llm-agent",
    category="Journey / LLM agent",
    description="Give the chat model from the environment the gateway's tool list (name, description, "
    "inputSchema, nothing else) and a task: create three parts, record that the bicycle contains two "
    "wheels and each wheel 36 spokes, list everything inside the bicycle, and raise the wheel's cost.",
    expected="The model completes the task with tool calls alone: three parts, two links with the right "
    "quantities and the new cost are in the graph, the other fields of the wheel are intact, and its "
    "answer names both components.",
    tool="llm-agent",
    order=50,
    tags=("llm",),
)
def llm_agent(ctx):
    try:
        model = llm.settings()
    except llm.ModelUnavailable as err:
        raise Skip(str(err))
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "llm-agent")
    wanted = ("add_part", "find_part", "link_parts", "components", "direct_components", "set_unit_cost")
    ids = {bom.tool(short): short for short in wanted}
    tools = [t for t in agent.client.mcp_tools(bom.space_id) if t["name"] in ids]
    ctx.check(len(tools) == len(wanted), f"the gateway lists {len(tools)} of the {len(wanted)} tools the agent needs")
    ctx.step(
        "hand the model these tools exactly as tools/list returns them (other sequences the gateway lists are "
        "left out so the task is the developer's own toolset): " + ", ".join(sorted(ids.values()))
    )

    def call_tool(name: str, arguments: dict) -> str:
        result = agent.client.mcp_call(bom.space_id, name, arguments)
        return result["message"] or json.dumps(result.get("rpc_error"))

    tag = secrets.token_hex(2).upper()
    bike, wheel, spoke = f"BIKE-{tag}", f"WHL-{tag}", f"SPK-{tag}"
    task = (
        f"1. Create three parts: sku {bike} named Bicycle costing 250; sku {wheel} named Wheel costing 40; "
        f"sku {spoke} named Spoke costing 0.5.\n"
        f"2. Record that {bike} contains 2 of {wheel}, and that {wheel} contains 36 of {spoke}.\n"
        f"3. List every part inside {bike} at any depth.\n"
        f"4. Change the unit cost of {wheel} to 45.\n"
        "Then tell me which skus are inside the bicycle."
    )
    ctx.step(f"task given to the chat model configured in the environment: {task}")
    runner = llm.ToolAgent(model, tools, call_tool)
    try:
        transcript = runner.run(AGENT_SYSTEM, task)
    except llm.ModelError as err:
        raise Skip(f"the chat model endpoint was not usable: {err}")
    finally:
        runner.close()
    rendered = transcript.render(ids)
    ctx.write_artifact("agent-transcript.txt", rendered)
    ctx.keep_artifacts = True
    ctx.step(f"the model made {len(transcript.turns)} tool calls in {transcript.rounds} rounds ({transcript.seconds:.1f}s)")

    parts = {
        row["sku"]: row
        for row in ctx.graph.query(
            "MATCH (n:INSTANCE {attributive_label: $label}) WHERE n.sku IN $skus "
            "RETURN n.sku AS sku, n.name AS name, n.unit_cost AS cost",
            label=bom.part,
            skus=[bike, wheel, spoke],
        )
    }
    links = {
        (row["parent"], row["child"]): row["quantity"]
        for row in ctx.graph.query(
            "MATCH (a:INSTANCE)-[r:POINTS_TO {attributive_label: $rel}]->(b:INSTANCE) WHERE a.sku IN $skus "
            "RETURN a.sku AS parent, b.sku AS child, r.quantity AS quantity",
            rel=bom.contains,
            skus=[bike, wheel, spoke],
        )
    }
    ctx.check(not transcript.stopped, f"the agent did not finish: {transcript.stopped}", rendered)
    ctx.check(set(parts) == {bike, wheel, spoke}, f"parts in the graph: {sorted(parts)}", rendered)
    ctx.check(
        links == {(bike, wheel): 2, (wheel, spoke): 36},
        f"links in the graph: {links}",
        rendered,
    )
    ctx.check(
        parts[wheel]["cost"] == 45 and parts[wheel]["name"] == "Wheel",
        f"after the cost change the wheel is {parts[wheel]}",
        rendered,
    )
    ctx.check(
        wheel in transcript.final_text and spoke in transcript.final_text,
        f"the agent's answer does not name both components: {transcript.final_text[:300]!r}",
        rendered,
    )
    return (
        f"the model finished in {transcript.seconds:.0f}s with {len(transcript.turns)} tool calls; "
        f"graph has 3 parts, 2 links (2 and 36), wheel cost 45; components read to depth {MAX_HOPS}"
    )
