"""Graph shapes that break naive engines: recursive definitions, cycles, deep chains."""

import itertools
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _dev_bom import (  # noqa: E402
    MAX_HOPS,
    BomBuilder,
    agent_for,
    bom_fixture,
    bom_space,
    node,
    query_object,
    relationship,
    schematic,
)

from qalib import scenario  # noqa: E402
from qalib.flows import new_prefix  # noqa: E402

NAME = [{"key": "name", "value": "", "schematic_properties": schematic(is_required=True, is_label=True)}]


def _skus(rows):
    return sorted(row["component_sku"] for row in rows)


@scenario(
    id="dev.graph.recursive-definitions",
    category="Graph / Ontology",
    description="Define two types that point at each other in one authoring call (department -led_by-> "
    "person -member_of-> department), next to the part type that already points at itself.",
    expected="The definition is accepted without looping, both types exist once, and each lists its "
    "relationship to the other.",
    tool="authoring-mcp",
    order=110,
)
def recursive_definitions(ctx):
    space_id = bom_space(ctx)
    authoring = ctx.authoring(space_id)
    builder = BomBuilder(authoring, ctx.admin, space_id, prefix=new_prefix("r"))
    dept, person = builder.label("dept"), builder.label("person")
    led_by, member_of = builder.label("led_by"), builder.label("member_of")
    ctx.step(f"create_operation (SCHEMA, execute): ({dept})-[{led_by}]->({person})-[{member_of}]->({dept})")
    started = time.monotonic()
    query = query_object(
        ctx.admin.generate_id(),
        f"{builder.prefix} org",
        "create",
        "SCHEMA",
        [
            node(dept, dept, source="new", id_value=ctx.admin.generate_id(), properties=NAME),
            relationship("r1", led_by, id_value=ctx.admin.generate_id()),
            node(person, person, source="new", id_value=ctx.admin.generate_id(), properties=NAME),
            relationship("r2", member_of, id_value=ctx.admin.generate_id()),
            node(dept, dept, reference=True),
        ],
    )
    created = builder.call_raw(
        "create_operation",
        name=f"{builder.prefix} org",
        operation="create",
        node_label="SCHEMA",
        execute=True,
        add_as_sequence=False,
        query=query,
    )
    seconds = time.monotonic() - started
    ctx.check(not created["is_error"], "a pair of mutually referencing types was rejected", created["message"][:1500])
    ctx.check(seconds < 10, f"defining two mutually referencing types took {seconds:.1f}s")
    try:
        described = {label: builder.call("describe_schema", attributive_label=label) for label in (dept, person)}
        links = {
            label: {(o["rel_attributive_label"], o["target_attributive_label"]) for o in d.get("outgoing") or []}
            for label, d in described.items()
        }
        ctx.check(links[dept] == {(led_by, person)}, f"{dept} lists the relationships {links[dept]}")
        ctx.check(links[person] == {(member_of, dept)}, f"{person} lists the relationships {links[person]}")
        counts = {
            label: ctx.graph.count_nodes("SCHEMA", label) for label in (dept, person)
        }
        ctx.check(counts == {dept: 1, person: 1}, f"type nodes in the graph: {counts}")
    finally:
        for label in (person, dept):
            builder.remove("delete_schema", attributive_label=label)
    return f"{dept} <-> {person} defined in {seconds:.2f}s; each lists the other"


@scenario(
    id="dev.graph.cyclic-records",
    category="Graph / Traversal",
    description="Through the MCP tools build parts that contain each other in a ring (A -> B -> C -> A), a "
    "part that contains itself, and six parts that all contain each other, then ask for every "
    f"component at any depth (a 1..{MAX_HOPS}-hop read).",
    expected="Every read returns within five seconds, lists each reachable part exactly once, and the "
    "ring's read includes the starting part (it is inside itself through the ring).",
    tool="verify_mcp",
    order=120,
)
def cyclic_records(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "cycles")
    tag = secrets.token_hex(2).upper()
    ring = [f"RING-{tag}-{letter}" for letter in "ABC"]
    ids = [agent.add_part(sku) for sku in ring]
    for parent, child in zip(ids, ids[1:] + ids[:1]):
        agent.link(parent, child)
    started = time.monotonic()
    rows = agent.rows("components", sku=ring[0])
    ring_seconds = time.monotonic() - started
    ctx.check(_skus(rows) == ring, f"components of a three-part ring: {_skus(rows)}")

    loop_sku = f"SELF-{tag}"
    loop_id = agent.add_part(loop_sku)
    agent.link(loop_id, loop_id)
    ctx.check(_skus(agent.rows("components", sku=loop_sku)) == [loop_sku], "a part that contains itself is not its own only component")

    clique = [f"MESH-{tag}-{index}" for index in range(6)]
    clique_ids = [agent.add_part(sku) for sku in clique]
    for parent, child in itertools.permutations(clique_ids, 2):
        agent.link(parent, child)
    started = time.monotonic()
    rows = agent.rows("components", sku=clique[0])
    clique_seconds = time.monotonic() - started
    ctx.check(_skus(rows) == clique, f"components in a six-part mesh (30 links): {_skus(rows)}")
    ctx.check(
        ring_seconds < 5 and clique_seconds < 5,
        f"cyclic reads took {ring_seconds:.1f}s (ring) and {clique_seconds:.1f}s (mesh)",
    )
    return f"ring read in {ring_seconds:.2f}s, self-loop ok, 30-link mesh read in {clique_seconds:.2f}s; no duplicates"


@scenario(
    id="dev.graph.deep-traversal",
    category="Graph / Traversal",
    description=f"Build a chain of 65 parts, each containing the next, through the MCP tools. Read all "
    f"components of the part 50 links above the end, of the first part ({MAX_HOPS}-hop limit in the tool's "
    "definition), and the direct components of the first part.",
    expected=f"50 components from the first read, exactly {MAX_HOPS} from the second (the limit the "
    "developer set, no more), one from the third, each within five seconds.",
    tool="verify_mcp",
    order=130,
)
def deep_traversal(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "deep-chain")
    tag = secrets.token_hex(2).upper()
    length = 65
    skus = [f"CHAIN-{tag}-{index:02d}" for index in range(length)]
    ctx.step(f"add_part x{length} ({skus[0]} .. {skus[-1]}), then link_parts x{length - 1} so each part contains the next")
    quiet = agent.client.trace
    agent.client.trace = []  # 129 identical calls would bury the steps that matter
    try:
        ids = [agent.add_part(sku) for sku in skus]
        for parent, child in zip(ids, ids[1:]):
            agent.link(parent, child)
    finally:
        agent.client.trace = quiet
    timings = {}
    started = time.monotonic()
    fifty = agent.rows("components", sku=skus[14])
    timings["50 hops"] = time.monotonic() - started
    ctx.check(_skus(fifty) == skus[15:], f"50 links below {skus[14]} the read returned {len(fifty)} components")
    started = time.monotonic()
    bounded = agent.rows("components", sku=skus[0])
    timings["limit"] = time.monotonic() - started
    ctx.check(
        _skus(bounded) == skus[1 : MAX_HOPS + 1],
        f"with a {MAX_HOPS}-hop limit the read of a 64-link chain returned {len(bounded)} components",
    )
    direct = agent.rows("direct_components", sku=skus[0])
    ctx.check(
        direct == [{"component_sku": skus[1], "component_quantity": 1}],
        f"direct components of {skus[0]}: {direct}",
    )
    slow = {name: round(value, 2) for name, value in timings.items() if value >= 5}
    ctx.check(not slow, f"deep reads were slow: {slow}")
    return f"50-hop read in {timings['50 hops']:.2f}s; {MAX_HOPS}-hop limit respected in {timings['limit']:.2f}s"


@scenario(
    id="dev.graph.shared-subassembly",
    category="Graph / Traversal",
    description="A diamond: a bicycle contains a front and a rear wheel, and both wheels contain the "
    "same hub. Read every component of the bicycle.",
    expected="The hub is listed once, with the two wheels: three components.",
    tool="verify_mcp",
    order=140,
)
def shared_subassembly(ctx):
    bom = bom_fixture(ctx)
    agent = agent_for(ctx, bom, "diamond")
    tag = secrets.token_hex(2).upper()
    skus = {name: f"{name}-{tag}" for name in ("BIKE", "FRONT", "REAR", "HUB")}
    ids = {name: agent.add_part(sku) for name, sku in skus.items()}
    for parent, child in (("BIKE", "FRONT"), ("BIKE", "REAR"), ("FRONT", "HUB"), ("REAR", "HUB")):
        agent.link(ids[parent], ids[child])
    rows = agent.rows("components", sku=skus["BIKE"])
    ctx.check(
        _skus(rows) == sorted([skus["FRONT"], skus["REAR"], skus["HUB"]]),
        f"components of the diamond: {_skus(rows)}",
    )
    return "shared sub-assembly listed once"
