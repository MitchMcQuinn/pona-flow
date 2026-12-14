"""Space isolation: what a caller scoped to one space can reach in another."""

import json

import verify_mcp as vm
from qalib import scenario
from qalib.authoring import ToolError
from qalib.fixtures import runtime_fixtures, smoke_space

OTHER_SPACE = "QA Other"


@scenario(
    id="reg.isolation.sequences",
    category="Auth / Space isolation",
    description="Space A owns sequences. An agent key minted for space B lists B's sequences, "
    "lists B's MCP tools, and tries to run one of A's sequences through B's own URL.",
    expected="B sees none of A's sequences in discovery or in its MCP tool list, and cannot "
    "execute them. (A's URLs with B's key must answer 403.)",
    tool="verify_mcp",
    order=300,
    defect={
        "key": "isolation:sequences-visible-and-runnable-across-spaces",
        "severity": "P0",
        "component": "auth",
        "title": "Every space lists and can run every other space's sequences (REST discovery, MCP tools, run)",
        "area": "Space isolation",
        "hypothesis": "Engine/server/sequence_service.py list_runnable_sequences() iterates "
        "catalog.fetch_saved_queries() for the whole instance and never filters by the space in the URL, "
        "and the run route only checks that the caller may use the URL's space, not that the sequence "
        "belongs to it. The MCP gateway builds its tool list from the same function. With the default "
        "local install every space also shares one Neo4j and one catalog, so nothing else separates them.",
        "fix": "Record the owning space on each saved sequence and filter list_runnable_sequences(), the MCP "
        "tool list and POST .../sequences/{id}/run by it (404 for a sequence of another space).",
        "leverage": 5,
    },
)
def cross_space_sequences(ctx):
    owner_space = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, owner_space)
    intruder_space = ctx.space(OTHER_SPACE, "second space for cross-space checks")
    intruder = ctx.agent(intruder_space, "qa-intruder")
    leaks = vm.check_isolation(
        ctx.admin, intruder, owner_space, intruder_space, fixtures.sequences, canary_sequence="linear"
    )
    ctx.check(
        not leaks,
        f"{len(leaks)} cross-space leak(s): " + "; ".join(leak["detail"] for leak in leaks)[:600],
        "\n".join(f"[{leak['check']}] {leak['detail']}" for leak in leaks),
    )
    return f"{intruder_space} can neither see nor run the sequences of {owner_space}"


@scenario(
    id="reg.isolation.graph-data",
    category="Auth / Space isolation",
    description="Space A stores a record. In space B, save a read of A's record type and run it "
    "with an agent key that only belongs to B.",
    expected="B cannot see A's schema, and a read from B returns none of A's records.",
    tool="verify_mcp",
    order=310,
    defect={
        "key": "isolation:graph-records-readable-across-spaces",
        "severity": "P0",
        "component": "auth",
        "title": "A space can read another space's records: all spaces share one graph with no space scoping",
        "area": "Space isolation",
        "hypothesis": "A space created from the UI or API uses the instance's default Neo4j connection "
        "(the create-space dialog says so). STEP, SCHEMA and INSTANCE nodes carry no space property and "
        "composed Cypher has no space predicate, so a read saved in one space matches nodes written by any "
        "other. public-docs/api.md states the opposite: 'A space is one environment: its own graph and its "
        "own records.'",
        "fix": "Either give each space its own database/connection at creation, or stamp a space id on every "
        "node and add it to every composed MATCH/MERGE; until then, say plainly in the product and docs "
        "that spaces on one connection share data.",
        "leverage": 5,
    },
)
def cross_space_graph_data(ctx):
    owner_space = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, owner_space)
    secret = f"secret of {owner_space} {ctx.run_id[-13:]}"
    created = ctx.admin.run_sequence(owner_space, fixtures.sequences["create ticket"], {"title": secret})
    ctx.check(created.get("status") == "inactive", f"could not create the record in {owner_space}: {created}")

    intruder_space = ctx.space(OTHER_SPACE, "second space for cross-space checks")
    builder = ctx.builder(intruder_space)
    schemas = builder.authoring.call("list_schemas", space_id=intruder_space)
    visible_schema = fixtures.ticket_schema in json.dumps(schemas)
    try:
        read = builder.read_instances_operation(
            "peek",
            fixtures.ticket_schema,
            [{"expression": f"{fixtures.ticket_schema}.title", "alias": "peeked_title"}],
            where=[{"property_key": "title", "operator": "=", "value": secret}],
        )
    except ToolError as err:
        ctx.check(not visible_schema, f"list_schemas in {intruder_space} shows {fixtures.ticket_schema} of {owner_space}")
        return f"{intruder_space} was refused a read of {owner_space}'s record type: {err.message[:120]}"
    intruder = ctx.agent(intruder_space, "qa-reader")
    result = intruder.post(f"/api/spaces/{intruder_space}/sequences/{read['sequence_id']}/run", {"params": {}})
    leaked = secret in result.text
    ctx.check(
        not leaked and not visible_schema,
        f"an agent key of {intruder_space} read the record {secret!r} that was written in {owner_space}"
        if leaked
        else f"list_schemas in {intruder_space} shows the schema {fixtures.ticket_schema} of {owner_space}",
        result.text[:1500],
    )
    return f"{intruder_space} cannot read records of {owner_space}"
