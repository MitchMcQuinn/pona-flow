# MCP Authoring Gateway — Developer Guide

This guide covers the **authoring** MCP server: a local Node process that exposes pona flow's
configuration surface — SCHEMAs, INSTANCEs, STEP nodes, transitions, and sequences — as tools
an agent in Cursor can call in natural language.

It is a different thing from the gateway in [MCP-GATEWAY.md](MCP-GATEWAY.md). That one serves
a space's sequences as **runnable** tools. This one serves the surface that **creates** them.
The two are complementary and can be connected at the same time.

> **One-sentence version:** Run `npm start` in `App/mcp`, point Cursor at it, and say
> "create a customer schema with a unique email, then a sequence that logs a shipment and
> notifies the customer" — the agent builds it, and everything it builds opens in the visual
> builder like anything a human made.

---

## 1. Why this is a separate Node server

The obvious implementation — model "create a STEP" as a sequence and expose it through the
existing gateway — does not work, for three independent reasons:

- **Sequence steps run Cypher only.** `_execute_query_step` in
  [Engine/server/execution_run.py](../Engine/server/execution_run.py) reads
  `referenced.get("cypher")` and never a `sqlite` array; `Docs/Example JSON schema/EXECUTION-package.schema.json` has
  no `sqlite` field at all. STEP and SCHEMA definitions live in the per-space SQLite
  `entities.payload`, so a meta-operation running as a step would write nothing.
- **A run cannot write the catalog, deliberately.** `_is_queries_catalog_upsert_sql` in
  [Engine/server/catalog.py](../Engine/server/catalog.py) strips queries-table upserts out of
  stored `queries.sqlite`.
- **Composition is TypeScript.** `@pona-flow/composer` turns a QueryObject into Cypher, and
  there is no Python equivalent.

A Node process calling `POST /api/execute-create` sidesteps all three: that endpoint does run
SQLite (`packages._run_sqlite_list`), and a Node process imports the composer directly.

```mermaid
flowchart LR
  cursor[Cursor] -->|stdio| mcp["@pona-flow/mcp"]
  mcp --> authoring["@pona-flow/authoring"]
  ui[React builder] --> authoring
  authoring --> composer["@pona-flow/composer"]
  authoring --> connector["@pona-flow/connector"]
  connector -->|HTTP| api[FastAPI /api/*]
```

The important edge is the one from the React builder: **both clients call the same authoring
package**. Validation, naming rules, and the save choreography are defined once, so an
agent-authored operation and a human-authored operation are the same artifact.

---

## 2. Setup

```bash
cd pona-flow/App/mcp
npm install
```

Then add the server to Cursor's `mcp.json` (`~/.cursor/mcp.json`, or `.cursor/mcp.json` in a
project):

```json
{
  "mcpServers": {
    "pona-flow-authoring": {
      "command": "/absolute/path/to/pona-flow/App/mcp/run-mcp.sh"
    }
  }
}
```

On macOS, Cursor launched from the Dock often has no nvm `PATH` and may ignore `cwd`,
so the package ships `App/mcp/run-mcp.sh`: it `cd`s into the package, uses an absolute
Node binary, and starts `tsx`. Prefer that over a bare `npx tsx …` entry.

| Variable | Required | Meaning |
|---|---|---|
| `PONA_FLOW_API_BASE` | no | Engine base URL. Defaults to `http://127.0.0.1:8765`. |
| `PONA_FLOW_SPACE_ID` | no | Default space. Without it every tool call must pass `space_id`. |
| `PONA_FLOW_KEY` | yes* | Agent key, sent as `X-Pona-Flow-Key`. Mint one in the space's **Agents** tab. |
| `PONA_FLOW_DISABLE_AUTH` | no | Set to `1` to allow an empty key against a local dev server. |

\*Required unless `PONA_FLOW_DISABLE_AUTH=1`. For local `npm start`, these may live in the
engine root `pona-flow/.env` (the same file the Python server reads) — the MCP process
loads that file when a variable is not already set in the shell or Cursor `mcp.json`.

The transport is **stdio** — Cursor launches the process and speaks MCP over its pipes. The
server writes nothing to stdout except protocol frames; diagnostics go to stderr.

**Permissions.** The agent key's role decides what it can do, the same as any other client.
The engine accepts that key on the authoring routes. A key minted with the default Member
role can list and describe its own space. Saving a package requires `create STEP`, enforced
server-side on `/api/queries/upsert` and `/api/execute-create` — an agent key that cannot
author operations gets a `403` rather than a partially applied change. The key is a member
of one space, so another space's tools answer `403`.

---

## 3. Build order

This is the one piece of sequencing the agent cannot infer from the tool schemas, so it is
also stated in the server's `instructions` string.

```mermaid
flowchart TD
  A[create_operation per step] -->|query wrap or publish STEP| B[STEP nodes exist in Neo4j]
  B --> C[create_step_transition for each edge]
  C --> D[POINTS_TO chain exists]
  D --> E[create_sequence]
```

A sequence's read Cypher matches STEP nodes **by attributive_label at run time**, and a
transition attaches to STEP nodes **by graph id**. Both need their nodes to already exist.

- **INSTANCE / read / update / delete:** saving a catalog query auto-wraps a STEP
  (and, by default, a one-step sequence). That wrap is what later sequences MATCH.
- **Create SCHEMA:** saving the package auto-wraps a STEP and does not publish a runtime
  sequence. A type definition is not an agent tool. Pass `add_as_sequence=true` to publish
  one anyway.
- **Create STEP (HTTP / Wait / Join / Operation):** `create_operation` materializes the designed STEP.
  A **single new STEP** (no hops) is published as a one-step sequence by default. A chain
  of STEPs is materialized only — call `create_sequence` after the transitions exist. It
  does not save a factory whose wrap STEP would mint more STEPs when run. Pass
  `add_as_sequence=false` for a STEP-only building block. `add_as_sequence=true` on a
  multi-step create is rejected.

`http_step`, `wait_step`, `join_step`, and `operation_step` are mutually exclusive on create/update
operation. A wait STEP parks a run (`duration` seconds, `until` an ISO datetime, or
until a catalog `event_id` fires) without blocking the request thread. A join STEP is a
barrier: incoming `POINTS_TO` edges are the arms, the outgoing edge is then, and default
diamonds (no join box) still run on first arrival. An operation STEP evaluates groups of
comparisons against the current run's parameters and writes the boolean (under the
evaluation `name`) plus matching assignments. `collision` is `overwrite`, `skip`,
`append`, or `sequence`. X and Y are literals or `$name` / `$name.field`. Assignment
values are boolean, string, or number literals. HTTP STEPs publish `ok` and `status`
into run state for `POINTS_TO` conditions. Call a local LLM through `http_step` against
[local-llm-server](https://github.com/MitchMcQuinn/local-llm-server)
(`POST /configs/<id>/generate`, timeout 300). They accept `timeout_seconds` (HTTP default
30, cap 300), `max_attempts` (default 1), and `backoff_seconds` (0 retries immediately; `>0`
parks as `retry_backoff`). Sequence `loop` accepts `delay_seconds` to park between
completed loop passes (not before the first). `loop.collect` accumulates named scalars
across those passes (`from` / `as` / optional `reduce` of `list` or `count`) so a later
step can use every id, not just the last pass.
`create_sequence` / `update_sequence` `parameters` bake values into existing STEP inputs
for that sequence only (`name` + `value`). Bound names skip HITL and runtime MCP/webhook
collection; a caller can still override them. Call `describe_sequence` first so the names
match the chain. `is_required` on that argument is ignored — requiredness stays on the STEP.

Getting it wrong fails quietly rather than loudly: a sequence created before its steps exist
matches nothing and runs as a no-op.

---

## 4. Tool reference

### Introspection (read-only)

| Tool | Returns |
|---|---|
| `list_spaces` | Every space id and name. Start here when no default is configured. |
| `describe_space` | Connections, registered attributive labels, navigation groups. |
| `list_operations` | Saved catalog packages, filterable by `kind`. |
| `get_operation` | One package in full, including its `builder_config` snapshot. |
| `describe_sequence` | A sequence's package plus the STEP chain its Cypher traverses, bindable STEP inputs (`step_parameters`), and baked-in values (`parameter_values`). |
| `list_step_nodes` | Every STEP node, what it wraps, and its outgoing `POINTS_TO` edges. |
| `list_schemas` | Every SCHEMA node. |
| `describe_schema` | A SCHEMA's property constraints and its edges to other SCHEMAs. |

`describe_space` matters more than it looks: attributive labels are **globally unique across
STEP and SCHEMA** within a space, so it is how the agent avoids proposing a name that is
already taken.

### Authoring

| Tool | Effect |
|---|---|
| `create_operation` | INSTANCE/read/update/delete: saves a catalog query, auto-wraps a STEP, and (by default) a one-step sequence. Create SCHEMA: saves the type and wraps a STEP, and does not publish a runtime sequence unless `add_as_sequence=true`. Create STEP: materializes the designed STEP. A single new STEP is published as a one-step sequence by default; a chain is materialized only (`create_sequence` publishes it). Agents can pass `add_as_sequence=false`. `execute=true` also runs a create INSTANCE/SCHEMA package (create STEP always materializes). |
| `update_operation` | Recompiles and overwrites a package in place. The catalog name always saves and is shared with the paired one-step sequence title; the wrap STEP label follows only when the name is free and no multi-step sequence MATCHES the current wrap. Returns `wrap_retargeted` / `wrap_label`. |
| `create_step_transition` | Writes a `POINTS_TO` edge between two existing STEP nodes, optionally conditional. |
| `create_sequence` | Saves a runnable sequence starting at an existing STEP node. Optional `parameters` bake values into STEP inputs for this sequence only. |
| `update_sequence` | Overwrites a sequence in place (title, entry step, traversal, parameter values, description). Passing only `parameters` does not rebuild the MATCH query. The wrap STEP label follows a new title only when that name is free in the graph. A one-step sequence title and its wrapped operation name are the same value — renaming either writes both. |

**Intent arguments, not raw QueryObjects.** A QueryObject nests clause → pattern → path →
node → property → schematic properties, with interdependent fields. Asking a model to emit
one correctly in a single shot is the least reliable part of this surface, so the tools take
small flat arguments (`node_label`, `attributive_label`, `schema_properties`, `where`, …) and
the server assembles the nesting. A relationship, a link between two records, and a multi-hop
read are hops on those arguments, not a hand-built QueryObject. Every tool also accepts a raw
`query` argument as an escape hatch for shapes hops cannot express (an incoming edge, an
undirected walk). The schema is
[Docs/Example JSON schema/QUERY-package.schema.json](Example%20JSON%20schema/QUERY-package.schema.json).
`get_operation` returns a stored package whose `builder_config.query` is a valid example.

### Relationships, record links, and multi-hop reads

`hops` is a list of same-kind steps after the anchor. Each hop names the relationship and the
type it reaches. The server mints ids, so a caller does not call `/api/generate-id`.

| Argument | Meaning |
|---|---|
| `anchor_source` | `existing` matches a type or record that is already saved. `new` mints the anchor. |
| `anchor_id` | Graph id, or exactly `$name`. Required for an existing INSTANCE anchor. A SCHEMA anchor is matched by `attributive_label` when this is omitted. On a read it filters the anchor. |
| `hops[].relationship_label` | The edge name, for example `contains`. |
| `hops[].target_label` | The type the edge reaches. The same name as the anchor, on a SCHEMA create, is a self-relationship. |
| `hops[].target_source` | `existing` (default) or `new`. |
| `hops[].target_id` | Graph id, or exactly `$name`. Required for an existing INSTANCE target. |
| `hops[].properties` | SCHEMA create: the contract (`key`, `value_type`). INSTANCE link: values written on the edge (`value` is a literal or `$name`). Read: filters. |
| `hops[].min_hops`, `hops[].max_hops` | Read only, each 0–15. Together they walk a variable-length path. `n1` is the anchor and `n2` is that hop's target. |

**Schema link.** The `part` type already exists. This adds `part -contains {quantity: integer}-> part`.
`execute=true` writes it.

```json
{
  "name": "part contains part",
  "operation": "create",
  "node_label": "SCHEMA",
  "attributive_label": "part",
  "anchor_source": "existing",
  "add_as_sequence": false,
  "execute": true,
  "hops": [
    {
      "relationship_label": "contains",
      "target_label": "part",
      "target_source": "existing",
      "properties": [{ "key": "quantity", "value_type": "integer" }]
    }
  ]
}
```

The assembled QueryObject matches the saved `part` node and merges a new relationship back onto it.
The quantity contract is stored on that relationship, not as a second `part` type:

```json
{
  "operation": "create",
  "match": [
    {
      "label": "SCHEMA",
      "patterns": [
        {
          "path": [
            {
              "kind": "node",
              "node": {
                "variable": "part",
                "attributive_label": "part",
                "node_source": "existing",
                "properties": []
              }
            },
            {
              "kind": "relationship",
              "relationship": {
                "variable": "contains",
                "alias_mode": "define",
                "type": "POINTS_TO",
                "attributive_label": "contains",
                "node_source": "new",
                "id_binding": { "key": "id", "value": "ID_contains" },
                "properties": [
                  {
                    "key": "quantity",
                    "schematic_properties": { "value_type": "integer" }
                  }
                ]
              }
            },
            {
              "kind": "node",
              "node": {
                "variable": "part",
                "alias_mode": "reference",
                "alias_ref": "part",
                "attributive_label": "part",
                "properties": []
              }
            }
          ]
        }
      ]
    }
  ]
}
```

**Record link.** Both records already exist. The edge is matched by its type, the id is set
only when the edge is created, and `quantity` is assigned onto the edge that was found.

```json
{
  "name": "link parts",
  "operation": "create",
  "node_label": "INSTANCE",
  "attributive_label": "part",
  "anchor_source": "existing",
  "anchor_id": "$parent",
  "add_as_sequence": true,
  "parameters": [
    { "name": "parent", "is_required": true },
    { "name": "child", "is_required": true },
    { "name": "quantity", "value_type": "integer" }
  ],
  "hops": [
    {
      "relationship_label": "contains",
      "target_label": "part",
      "target_source": "existing",
      "target_id": "$child",
      "properties": [{ "key": "quantity", "value": "$quantity", "value_type": "integer" }]
    }
  ]
}
```

**Multi-hop read.** One hop with a range walks every `contains` edge out to that depth.
`n1.sku` is the part you start from. `n2.sku` is a part it contains, including nested parts.

```json
{
  "name": "read sub parts",
  "operation": "read",
  "node_label": "INSTANCE",
  "attributive_label": "part",
  "anchor_id": "$parent",
  "parameters": [{ "name": "parent", "is_required": true }],
  "return_items": [
    { "expression": "n1.sku", "alias": "sku" },
    { "expression": "n2.sku", "alias": "component_sku" }
  ],
  "hops": [
    {
      "relationship_label": "contains",
      "target_label": "part",
      "min_hops": 1,
      "max_hops": 8
    }
  ]
}
```

The same read as a QueryObject uses `length` on the relationship. `n1` in the arguments above
is rewritten to the anchor's variable before this is stored:

```json
{
  "operation": "read",
  "parameters": [{ "name": "parent", "value_type": "string" }],
  "match": [
    {
      "label": "INSTANCE",
      "patterns": [
        {
          "path": [
            {
              "kind": "node",
              "node": {
                "variable": "part",
                "attributive_label": "part",
                "properties": [],
                "where_enabled": true,
                "where": { "operator": "AND", "items": [{ "property_key": "id", "operator": "=", "value": "$parent" }] }
              }
            },
            {
              "kind": "relationship",
              "relationship": {
                "variable": "contains",
                "type": "POINTS_TO",
                "attributive_label": "contains",
                "direction": "outgoing",
                "length": { "min": 1, "max": 8 },
                "properties": []
              }
            },
            {
              "kind": "node",
              "node": {
                "variable": "part_2",
                "attributive_label": "part",
                "properties": []
              }
            }
          ]
        }
      ]
    }
  ],
  "return": {
    "items": [
      { "expression": "part.sku", "alias": "sku" },
      { "expression": "part_2.sku", "alias": "component_sku" }
    ]
  }
}
```

**Naming is normalized, not rejected.** Attributive labels and property keys are UPPER_SNAKE.
An agent writing `email address` gets `EMAIL_ADDRESS` rather than a validation error, which
mirrors the builder rewriting the field as you type. Operation names use the same UPPER_SNAKE
form. On create, the wrapping STEP takes the resolved name, with a numeric suffix if it
collides. On update, the catalog title always saves and stays in lockstep with the paired
one-step sequence title; the wrap label follows only when that name is free and no multi-step
sequence MATCHES the current wrap.

**Saving is not running (INSTANCE / SCHEMA).** A create-INSTANCE or create-SCHEMA package
*describes* nodes; it materializes them only when it runs. Pass `execute=true` to
`create_operation` when the SCHEMA or INSTANCE should exist immediately. A create-STEP
package always materializes the designed STEP. `create_step_transition` always writes
immediately — an edge is not a reusable package.

### Destructive (two-phase)

| Tool | Cascade |
|---|---|
| `delete_step` | The STEP node, its edges, the operation it wraps, and every sequence through it. |
| `delete_schema` | The SCHEMA, its instances, and the operations bound to it. |
| `delete_operation` | A sequence unlinks from the nav. An operation deletes its wrap STEP and one-step sequence; multi-step sequences that MATCH that STEP are suspended, not deleted. |

Each refuses to write on its first call. It returns the `/preview` blast radius and a
`confirm_token`; only a second call carrying that token performs the deletion. Tokens are
bound to the exact action and target and expire after ten minutes, so one cannot be replayed
against a different label.

### Repair

`repair_step_wraps` finds operations whose wrapping STEP node was left half-written. Saving an
operation touches the catalog database, the per-space SQLite mirror, and Neo4j with no
transaction spanning them, so an interrupted save can leave a graph node with no entity row —
the operation looks saved but cannot run. The tool reports what it finds; `apply=true` re-runs
the wrap for each.

---

## 5. What makes agent-authored artifacts editable

A saved package's Cypher is forward-only — the composer has no decompiler. The builder reopens
an operation from the `builder_config` snapshot stored alongside it in the catalog. Because the
MCP server saves through the same `@pona-flow/authoring` functions the builder uses, it writes
the same snapshot, so anything an agent creates can be opened, inspected, and edited visually.

`tests/mcp-authoring-roundtrip.mjs` is the test that pins this down: it creates a catalog
query through the real MCP tools, fetches it back, and asserts the stored snapshot recomposes
to byte-identical Cypher and parameters. Create-STEP packages take the publish path instead
(materialize the designed STEP; wrap it as a one-step sequence only when it is a single new
STEP with no hops).

One cosmetic gap: `matchPositions` is canvas layout and is empty on agent-created operations.
The match canvas auto-lays-out via `App/ui/src/utils/graphLayout.ts`, so they open tidy anyway.

---

## 6. Verification

Run from `App/ui`:

```bash
npm run typecheck:mcp        # tsc over App/mcp
npm run typecheck:authoring  # tsc over App/authoring
npm run test:authoring       # tests/authoring-parity.mjs
npm run test:mcp             # tool schemas + the round-trip
```

- **`tests/authoring-parity.mjs`** — a golden AuthoringContext still composes to pinned
  cypher / sqlite / parameters, and `services/execute.ts` re-exports the identical function
  objects from the authoring package instead of keeping a divergent copy.
- **`tests/mcp-authoring-tools.mjs`** — the tool schemas build, bad arguments are rejected,
  intent output passes validation and composes to the expected Cypher, and confirmation
  tokens are single-use and target-bound. No engine required.
- **`tests/relationship-authoring.mjs`** — a schema link, a record link, and a multi-hop
  read accept the hop arguments above, compose, and run. A flat read of `n1.title` still
  returns that property.
- **`tests/mcp-authoring-roundtrip.mjs`** — the full choreography against an in-memory engine,
  ending in the recompose assertion described above.

And on the Python side, `.venv/bin/python tests/authoring-server-gates.py` covers the two
server-side gates: the ownership-aware attributive-label uniqueness check (a re-save of your
own label passes, someone else's does not) and the `create STEP` requirement on
`/api/queries/upsert`.

---

## 7. The two MCP surfaces side by side

| | Authoring gateway (this doc) | Runtime gateway ([MCP-GATEWAY.md](MCP-GATEWAY.md)) |
|---|---|---|
| Implementation | Node, `App/mcp` | Python, `Engine/server/mcp_gateway.py` |
| Transport | stdio (local process) | Streamable HTTP, per space |
| Tools | Fixed authoring verbs | The space's runnable sequences |
| Purpose | Configure the engine | Run what was configured |
| Decision record | D11 | D9 |

A natural loop: author a sequence with this server, then call it through the runtime gateway.
