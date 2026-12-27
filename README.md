# pona flow

A runtime where **domain types, records, and workflows** share one graph. Humans run sequences from a dashboard. Agents run the same sequences as MCP tools. Missing inputs pause the run instead of disappearing into a prompt.

[![CI](https://github.com/MitchMcQuinn/pona-flow/actions/workflows/ci.yml/badge.svg)](https://github.com/MitchMcQuinn/pona-flow/actions/workflows/ci.yml)

The public front door is the guide chat at [https://mitchmcquinn.github.io/pona-flow/](https://mitchmcquinn.github.io/pona-flow/). Visitor-facing documentation is the topic graph in [`Docs/public/`](Docs/public/), also served as `docs.html` next to the guide (small **docs** link in the footer). The guide chat looks those topics up. Operator and API docs stay in [`Docs/`](Docs/) and [`public-docs/`](public-docs/).

## Editions

| Edition | Price | What you get |
|---------|-------|--------------|
| **Local** | Free software. Support priced separately. | Fork [the GitHub repo](https://github.com/MitchMcQuinn/pona-flow) and run it yourself. |
| **Self-hosted** | Free software. Support priced separately. | Get started configures your Fly.io app and your Neo4j Aura database. The terminal installer remains in [`scripts/fly-setup.sh`](scripts/fly-setup.sh). |
| **Hosted Basic** | Subscription. The price is on the checkout page. | We run pona flow and Neo4j Community on a VM for you. You can download the catalog and graph and move them. |
| **Hosted Business** | Coming soon | Same as Basic, with Neo4j Aura. |
| **Sandbox** | Code `sandbox` | A 7-day preview on your own graph, with a usage window. Not a shared demo. |

The public front door is the guide chat. Ask a question, then use **Get started** on the right of the top bar. That chat is served by the control plane (`/`), not by a customer instance.

There is **no shared public sandbox** — every deployment has its own Neo4j so schema names cannot collide across customers.

### Local (Docker)

```bash
curl -fsSL https://github.com/MitchMcQuinn/pona-flow/releases/latest/download/pona-flow-selfhost.tar.gz | tar xz
cd pona-flow-selfhost
cp .env.docker.example .env      # set NEO4J_PASSWORD
docker compose up -d
open http://localhost:8765       # create the first admin account
```

Settings → Update → **Update locally** pulls a newer image later.
Full guide: [Docs/SELF-HOSTING.md](Docs/SELF-HOSTING.md). Dev from source: [Docs/FIRST-TIME-SETUP.md](Docs/FIRST-TIME-SETUP.md).

### Self-hosted (Fly + Aura)

Get started asks for a Fly org token, an optional app deploy token, and the Aura URI, user, and password, then deploys `ghcr.io/mitchmcquinn/pona-flow:main` into your Fly account. Create the org token with `fly tokens create org` and paste only that token. An app deploy token (`fly tokens create deploy -a <app>`) can only be created once the app exists; paste it if you already have the app, or add it later under Instance settings. The org token is not stored. Aura Free's user is the instance id in the URI, not `neo4j`. Aura Pro's user is `neo4j`.

The same deploy from a terminal, if you prefer not to send the token through Get started:

```bash
curl -fsSL https://raw.githubusercontent.com/MitchMcQuinn/pona-flow/main/scripts/fly-setup.sh -o pona-flow-fly-setup.sh
bash pona-flow-fly-setup.sh
```

Template: [`fly.toml`](fly.toml). Hosted Basic and sandbox use `ghcr.io/mitchmcquinn/pona-flow-hosted:main` (app and Neo4j Community on one VM).

**Learn the model:** [Docs/5-MINUTE-ARCHITECTURE.md](Docs/5-MINUTE-ARCHITECTURE.md) ·
[Docs/WHY-PONA-FLOW.md](Docs/WHY-PONA-FLOW.md) · [Docs/PITCH.md](Docs/PITCH.md) ·
[Docs/GETTING-STARTED.md](Docs/GETTING-STARTED.md)

## Development setup

**First-time local instance (clone → venv → Neo4j → run):** follow
[Docs/FIRST-TIME-SETUP.md](Docs/FIRST-TIME-SETUP.md) end to end. The compressed version:

```bash
git clone https://github.com/MitchMcQuinn/pona-flow && cd pona-flow
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # set NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD
(cd App/ui && npm ci && npm run build)
python Engine/dev_server.py     # http://127.0.0.1:8765 → setup page creates the admin
```

Auth defaults to built-in accounts (`PONA_FLOW_AUTH_MODE=local`); no third-party service is
needed. Clerk remains available as an alternative provider
([Docs/DEPLOYMENT.md](Docs/DEPLOYMENT.md) § Clerk). For UI work run `cd App/ui && npm run dev`
and open `http://127.0.0.1:5273` (Vite proxies `/api` to 8765). Rebuild (`npm run build`)
before the Python server picks up UI changes.

Tests: `SKIP_EXTERNAL=1 bash tests/run-all.sh` runs the Python and composer suites
(`SKIP_EXTERNAL` skips the ones that need a live Neo4j). Operations:
[Docs/DEPLOYMENT.md](Docs/DEPLOYMENT.md) · [Docs/OPERATOR-BACKUP.md](Docs/OPERATOR-BACKUP.md).

## Query composer (`App/composer/`)

The QUERY package composer builds Neo4j Cypher and SQLite statements from declarative query objects. It lives in [`App/composer/`](App/composer/) as a standalone ES module package (`@pona-flow/composer`), imported by the React UI via Vite.

```bash
cd App/ui
npm run test:composer    # run composer characterization + golden tests
npm run typecheck:composer
```

Composer tests live in [`tests/`](tests/) and import via [`tests/helpers/composer.mjs`](tests/helpers/composer.mjs).

## Regex validator (`App/regex-validator/`)

Validates SCHEMA property default values against patterns from the catalog `regex` table. Package: `@pona-flow/regex-validator`.

```bash
cd App/ui
npm run test:validator
npm run typecheck:validator
```

## API connector (`App/connector/`)

HTTP client for the dev-server JSON API (spaces, graph checks, package execution). Package: `@pona-flow/connector`.

```bash
cd App/ui
npm run test:connector
npm run typecheck:connector
```

## Engine (`Engine/`)

The engine is a FastAPI app served by uvicorn. It serves the built React UI and JSON APIs that read and write the **catalog** SQLite file (`data.db`) and, for a selected **space**, that space’s Neo4j graph and per-space SQLite database. `Engine/dev_server.py` is the convenience launcher for a source checkout; the container image runs `uvicorn server.app:app` directly.

| Module | Role |
|--------|------|
| [`Engine/dev_server.py`](Engine/dev_server.py) | Dev launcher: load `.env`, bind `PONA_FLOW_HOST` / `PONA_FLOW_PORT` (default `127.0.0.1:8765`), start uvicorn serving the FastAPI app. |
| [`Engine/server/config.py`](Engine/server/config.py) | Project paths (`ROOT`, `App/`, `PONA_FLOW_DATA_DIR`), `.env` loading, catalog DB path resolution, SQLite connections. |
| [`Engine/server/local_auth.py`](Engine/server/local_auth.py) | Built-in accounts: scrypt password hashing, cookie sessions, first-run setup, invite-gated sign-up, login throttling. |
| [`Engine/server/id_generator.py`](Engine/server/id_generator.py) | `ID_<uuid>` entity id generation (`GET /api/generate-id`). CLI: `python Engine/server/id_generator.py`. |
| [`Engine/server/spaces.py`](Engine/server/spaces.py) | `spaces` table: list environments, resolve each row’s `*_key` columns to real Neo4j/SQLite settings in `.env`. |
| [`Engine/server/graph.py`](Engine/server/graph.py) | Neo4j: run Cypher, check global `id` / `attributive_label` uniqueness, list nodes for form pickers. Requires `pip install neo4j`. |
| [`Engine/server/catalog.py`](Engine/server/catalog.py) | Catalog DB: table metadata and row CRUD (`/api/db/*`), `queries` upsert, `regex` auto-migration, saved query list. |
| [`Engine/server/packages.py`](Engine/server/packages.py) | `POST /api/execute-create`: run composed Cypher + per-space SQLite + optional catalog `queries` upsert. |
| [`Engine/server/auth.py`](Engine/server/auth.py) | Principal resolution (local session, Clerk JWT, or agent key) and space-membership authorization (FastAPI dependencies). |
| [`Engine/server/migrations.py`](Engine/server/migrations.py) | Deterministic, ordered catalog schema application at startup. |
| [`Engine/server/sequence_service.py`](Engine/server/sequence_service.py) | Transport-agnostic run primitive (`run_sequence_once`, `list_runnable_sequences`) shared by the webhook and MCP gateway. |
| [`Engine/server/agent_keys.py`](Engine/server/agent_keys.py) | Agent API keys: mint/verify/revoke (`stg_` tokens, stored as SHA-256 hashes) for non-human principals. |
| [`Engine/server/mcp_gateway.py`](Engine/server/mcp_gateway.py) | Per-space Model Context Protocol server (Streamable HTTP); exposes sequences as agent-callable tools. |
| [`Engine/server/execution_run.py`](Engine/server/execution_run.py) | Sequence executor: walk STEPs, pause for required parameters, run a query / HTTP call / local LLM, bind response parameters. |
| [`Engine/server/embeddings.py`](Engine/server/embeddings.py) | Vector search: Ollama (default) or a Gemini-compatible host, Neo4j vector indexes, reindex, and `resolve_search_params` before a vector-search Cypher statement runs. |
| [`Engine/server/app.py`](Engine/server/app.py) | FastAPI routing, authenticated JSON API, static files under `/App/`. |

Each module file includes a longer module docstring describing logic and how it fits the project.

## Agents: sequence webhooks & MCP gateway

Sequences can be run by **agents** (AI tools, external systems) as well as people. Two
agent-facing surfaces share one underlying run primitive (`Engine/server/sequence_service.py`):

- **Webhook** — `POST /api/spaces/{space_id}/sequences/{sequence_id}/run` composes and runs a
  sequence in one call, returning either the final result or a `pending` payload listing the
  parameters it still needs (human-in-the-loop), with a `state_id` to resume. Discovery:
  `GET /api/spaces/{space_id}/sequences`. See [Docs/SEQUENCE-WEBHOOKS.md](Docs/SEQUENCE-WEBHOOKS.md).
- **MCP gateway** — each space is served as a Model Context Protocol server at
  `/api/spaces/{space_id}/mcp` (Streamable HTTP, stateless), exposing the space's runnable
  sequences as MCP tools. Connect any MCP client (Claude, IDE assistants, agents) with an
  agent key. See [Docs/MCP-GATEWAY.md](Docs/MCP-GATEWAY.md).

Both authenticate with either a signed-in session (humans) or a per-space **agent API key**
(`X-Pona-Flow-Key: stg_...`, or a Bearer token). Agent keys are managed in the **Agents**
tab of a space's settings (which also shows the MCP URL and webhook base), or via
`/api/spaces/{space_id}/agent-keys`. A key maps to an `agent` principal whose space role
governs which sequences it may run, reusing the existing RBAC allowlist. The MCP gateway
requires the optional `mcp` dependency (in `requirements.txt`); without it the gateway is
inert and the rest of the API is unaffected. See [Docs/MCP-GATEWAY.md](Docs/MCP-GATEWAY.md)
and [Docs/SEQUENCE-WEBHOOKS.md](Docs/SEQUENCE-WEBHOOKS.md).

Public integration guide (authentication, sequence runs, the runtime MCP gateway, and the
HTTP endpoints the authoring MCP calls): [public-docs/api.md](public-docs/api.md).

## Design Philosophy

Graph databases are the ideal substrate for context engineering due to their capacity to represent diverse patterns of information. In the pona flow system we identify and group these patterns into three main categories: 

- **Sequencial**: Conditional, branching, and looping operations
- **Schematic**: Hierarchical taxonomies or heterarchical ontologies
- **Spatial**: Actual data implementations of schematic patterns

While graph databases provide several key advantages over traditional approaches, a relevant limitation is their capacity for querying nested datasets and arrays. To overcome this constraint, the pona flow system uses a blended approach, where entities exhibit both graph and SQLite-based components.

By constraining the method of performing CRUD operations on these dual graph entities, the pona flow system facilitates a shared environment for maintaing state, memory, tools, protocols, and the broader context of an agent's working environment. This approach makes controlling and reasoning upon an agent's output scalable as the quantity and complexity of factors grow. 

Possible applications include but are not limited to:

- Content management systems (CMS)
- Customer relationship management (CRM)
- Agency/Project management systems (AMS)
- Personal/Institutional knowledge management (PKM)
- Decision support systems (DSS)

## Data Structure

### The Graph Ontology

At the highest level of abstraction pona flow implements a minimalist ontology consisting of only three types of nodes and only one type of relationship. Nodes are only connected to others of the same type and correspond with the three categories of graph patterns (sequencial, schematic, and instantial).

- (STEP)-[POINTS_TO]->(STEP)
- (SCHEMA)-[POINTS_TO]->(SCHEMA)
- (INSTANCE)-[POINTS_TO]->(INSTANCE)

| Label | What it is |
| --- | --- |
| **SCHEMA** | A property contract: which keys exist, their types, which are required or unique. An INSTANCE of that type must satisfy it. |
| **INSTANCE** | One record that satisfies a SCHEMA. This is the data a sequence reads, writes, and (optionally) vector-searches. |
| **STEP** | An executable unit. A sequence is a chain of STEPs linked by `POINTS_TO`. |

A **sequence** is a saved, runnable entry point that names the STEP the run starts at. At run time the executor walks outgoing `POINTS_TO` edges. An edge may be unconditional, or gated on a parameter (optionally compared to an expected boolean, which is how two sibling edges branch).

Saving a catalog operation auto-wraps it in a STEP node. A STEP that does not wrap an operation is a custom step: an outbound HTTP call (including a call to [local-llm-server](https://github.com/MitchMcQuinn/local-llm-server)), a wait, a join, an operation, or a chance. Build order matters — operations (and their wrapping STEPs) first, then transitions, then the sequence. A sequence created before its STEPs exist matches nothing and runs as a no-op.

### STEPs

Every STEP is one of five kinds. The executor (`Engine/server/execution_run.py`) picks the runner from the step payload: a `query_id` runs a saved operation; an `endpoint` URL runs an HTTP request; `kind: "wait"` / `"join"` park or barrier the walk; `kind: "operation"` evaluates a boolean and writes run parameters; `kind: "chance"` rolls dice or draws a percent.

| Kind | How it is authored | What runs |
| --- | --- | --- |
| **Saved operation** | QUERY builder (create / read / update / delete on STEP, SCHEMA, or INSTANCE). Save wraps a STEP that stores the catalog `query_id`. | The stored Cypher (and any SQLite) against the space's Neo4j / per-space SQLite. Parameters declared on the catalog row are supplied by the sequence; required ones pause the run as `pending` until a human or an upstream step fills them. |
| **HTTP (custom endpoint)** | STEP create with an endpoint URL, method, headers, and JSON body. Body fields may contain `$parameter` tokens; headers and body may contain `$secret.NAME` tokens resolved from the space credential store at request time. | An outbound HTTP request. Loopback, link-local, and other non-public addresses are blocked (D7) unless the host is on `PONA_FLOW_OUTBOUND_ALLOWLIST`. Allowlist `127.0.0.1` to call [local-llm-server](https://github.com/MitchMcQuinn/local-llm-server) (`POST /configs/<id>/generate`, timeout 300). Do not allowlist Ollama itself. |
| **Wait / Join** | STEP create with `step_type: "wait"` or `"join"`. | Wait parks the run; join continues after every taken inbound arm finishes. |
| **Operation** | STEP create with `step_type: "operation"`. | Evaluates a named boolean from the current run's parameters (`$name` or `$name.field`) and writes that boolean plus matching typed assignments back into the same run. A collision policy (`overwrite`, `skip`, `append`, `sequence`) decides what happens when the evaluation name already exists. An assignment can also `add` or `subtract` a number on its key. Does not query the graph. |
| **Chance** | STEP create with `step_type: "chance"`. | Dice writes the total of `count` rolls of `sides`. Percent draws 1 to 100 and writes true when the draw is at most `percent`. Count, sides, and percent may be a `$name`. Does not query the graph. A simulated event can still pick weighted outcomes on a tic timeline. |

`response_parameters` on an HTTP STEP map a JSON path in the result onto a parameter name so a later STEP (or a condition on a `POINTS_TO` edge) can use it. That is how an HTTP step can populate `$searchTerm` for a downstream vector-search read, or map local-llm-server `response` / `parsed` into later parameters. An operation step's evaluation name and assignment keys land in that same parameter map, so a later edge can branch on the boolean.

Sequences are run from the dashboard, from `POST /api/spaces/{space_id}/sequences/{sequence_id}/run`, or as MCP tools. All three share `Engine/server/sequence_service.py`.

### Vector search

Local nearest-neighbour search over opted-in INSTANCE records. There is no sidecar vector database: the engine embeds the text, Neo4j stores the vector on the node (and on INSTANCE-to-INSTANCE `POINTS_TO` edges), and a hit *is* the record. A sequence that wants "find similar, then traverse" does two steps — search, then `MATCH` — because the search itself never walks `POINTS_TO`.

The default embedder is a local Ollama. A space can instead use a Gemini-compatible `embedContent` host (Google's API, or another https server that speaks the same call). This is not a document-chunk RAG engine, not a per-SCHEMA embedding model, and not vectorization of STEP or SCHEMA nodes. HTTP STEPs cannot call the embedder (D7). Do not allowlist Ollama (`:11434`).

**How a record becomes a vector.** A SCHEMA opts in with `is_vectorized`. Each property opts into the embedded text with `is_embedded`; with nothing marked, the display-label property is used. Embedding every field of every type is the fastest way to make similarity results look random, so ids, emails, and tax IDs usually stay off. The engine serializes the included keys as `KEY: value` lines in schema order, truncates over-long text (one vector per record — no summarization, no chunk nodes), and writes the result onto reserved graph properties `embedding` and `embedding_stale`. Authors cannot declare those keys on a SCHEMA; `embedding` is stripped from default viz / `RETURN *`.

Because every data node is `:INSTANCE` and every data edge is `:POINTS_TO`, a space gets **one** node vector index and **one** relationship vector index. That forces a single embedding model (and therefore a single dimension) per space. Relationship statements match `(:INSTANCE)-[:POINTS_TO]->(:INSTANCE)` only, so STEP and SCHEMA pattern edges are never indexed.

**Turn it on.** Need Neo4j 2025.01+ (or 5.18+ on leftover 5.x) for vector indexes, and a dedicated embedding model — a chat model fails the health check.

Local Ollama:

```bash
ollama pull nomic-embed-text
```

Then either set instance-wide defaults in `.env` (`PONA_FLOW_OLLAMA_URL`, `PONA_FLOW_OLLAMA_EMBED_MODEL`) and restart, or open **Space → Embeddings**, choose **Local (Ollama)**, enable the feature, set the URL (`http://127.0.0.1:11434`) and the exact model name from `ollama list`, and Save. Saving probes the model and stores its vector width. A space that has never saved Embeddings settings inherits the env, so naming a model there enables vector search instance-wide. The URL is loopback-only unless `PONA_FLOW_OLLAMA_ALLOWED_HOSTS` lists another host.

Cloud (Gemini-compatible): choose **Cloud (Gemini-compatible)** in **Space → Embeddings**, name a model such as `gemini-embedding-2`, and pick a space credential that holds the API key. The key is not saved in the embedding settings. Leave the API root blank to use `https://generativelanguage.googleapis.com/v1beta`. Another host must be https and public, unless `PONA_FLOW_EMBED_ALLOWED_HOSTS` names it (an allowlisted host may be private). Record text and search queries are sent to that host. `gemini-embedding-2` gets the retrieval task written into the text; older models such as `gemini-embedding-001` get `taskType` `RETRIEVAL_DOCUMENT` on reindex and `RETRIEVAL_QUERY` on search. Instance-wide cloud, used only until a space saves its own settings, is `PONA_FLOW_EMBED_PROVIDER=gemini`, `PONA_FLOW_EMBED_MODEL`, and `PONA_FLOW_EMBED_API_KEY`.

Changing the model, the provider, or the cloud API root later drops the indexes and clears stored vectors (they are not comparable across models) — reindex after. Changing only the Ollama URL, or only which credential holds the key, does not. Turning the space toggle **off** is destructive to stored vectors, not to SCHEMA opt-in flags.

**Writes vs reindex.** Create/update does not embed inline. A new record has no vector yet; an update of an already-indexed type sets `embedding_stale`. Graph writes never fail because the embedder is down: the write succeeds and the record waits. **Space → Embeddings → Reindex space** (or the periodic sweep, `PONA_FLOW_EMBEDDING_REINDEX_SECONDS`, default 300; `0` is button-only) walks `is_vectorized` types, calls the embedder, and `SET`s the vector. Changing a SCHEMA’s `is_embedded` include list or `is_vectorized` itself marks matching records stale so the next reindex refills them.

**Search from a read.** In the QUERY builder, a **read INSTANCE** can flip `vector_search` on. That replaces the MATCH with `CALL db.index.vector.queryNodes(...)`, filters on the selected `attributive_label` (unless **Search all types** is on), and returns the node plus a `score`. Scope is a single INSTANCE node with no hops, and (unless searching all types) a literal `attributive_label` whose SCHEMA is `is_vectorized`. Per-node WHERE still applies *after* the index returns candidates, so a tight filter can return fewer than `k` rows. The builder hides RETURN projections, DISTINCT, ORDER BY, and SKIP/LIMIT while the toggle is on — `k` is the limit and score is the order.

Two author-facing inputs:

| Field | Literal | Parameter |
| --- | --- | --- |
| **Search text** | Embedded at run time; declared on the catalog row as `vector_query_text` so a sequence can override it. | Exactly `$searchTerm` (the whole field) declares a parameter of that name. The catalog row is tagged `vector_role: "text"` so the engine knows which value to embed. |
| **k** (top results, 1–100) | Declared as `vector_k`. Composed Cypher is `LIMIT $vector_k`. | Exactly `$topK` declares that parameter (`vector_role: "k"`). Composed Cypher is `LIMIT $topK`. Range-checked at run time, not while authoring. |

Author-named parameters are what let two vector searches coexist in one sequence — under the reserved names they would both read the same `vector_query_text`. Once either field is parameterized the builder **Run** button hides (there is no value until a sequence supplies one); save the operation and drive it from a sequence.

The engine fills `$vector_query` (the embedding), `$vector_index`, and `$vector_overfetch` immediately before Cypher runs. Those names are reserved; they are never sent by the client. The embedder is reached only from `Engine/server/embeddings.py`. If it is down at query time, search fails (503) — writes can degrade to stale; a similarity query cannot.

**Search all types** drops the label filter and can return a mix of vectorized types. A broad search names no SCHEMA in its Cypher, so SCHEMA-delete blast radius and template export will not treat it as bound to one type. Prefer a concrete `attributive_label`; mixed-type cosine across `CUSTOMER` and `NOTE` in the shared index is usually noise.

The engine search API (`POST /api/spaces/{space_id}/embeddings/search`) returns the same primitive as scalar hits (`id`, `attributive_label`, `display_label`, `score`). It is also the only way to search relationship vectors (`kind: "relationship"`), which the builder toggle does not cover. Reindex and config save need space manage; search needs `read:INSTANCE`.

### The SQLite Database Structure

#### Entities

The entities table within the SQLite database (located at `data.db`) stores a mapping of node/relationship IDs for entities to their properties stored as a JSON payload (for sequencial and schematic entities) and also includes datestamps for the creation data and last modified date. Apply the DDL with `sqlite3 data.db < Engine/schema/entities-table.sql` on new databases; existing `data.db` files are migrated automatically (rename `label` → `node_label`, add `common_label`) when the dev server opens a space or the catalog DB.

On **create**, `common_label` is set as follows: for `node_label` `STEP` or `SCHEMA`, it equals `attributive_label`; for `INSTANCE`, it equals the value of whichever property has `is_label` true in the schema.

| id          | node_label | common_label | payload                                                                                                              | creation_date               | modified_date               |
| ----------- | ---------- | ------------ | -------------------------------------------------------------------------------------------------------------------- | --------------------------- | --------------------------- |
| UID         | string     | string       | JSON                                                                                                                 | ISO 8601                    | ISO 8601                    |
| `e3kg5mg34` | `INSTANCE` | `Acme Corp`  | `{ "properties": { "name": "Acme Corp", "tax_id": "12-345" } }`                                                    | `2026-04-30T11:53:24-04:00` | `2026-04-30T11:53:24-04:00` |


#### Spaces

A "space" refers to a working environment within the pona flow system. It may optionally be associated with a primary webhook endpoint, an array of specific entities identified by their label property, an array of keys used for authentication, and the names of environment-variable keys (in `.env`) used to connect to that space's Neo4j database. Each space has a unique name and ID, however spaces may share webhook endpoints or entities.

The spaces table within the SQLite database (located at `data.db`) stores all space data mapped to thier IDs. The `neo4j_uri_key`, `neo4j_user_key`, `neo4j_password_key`, and `sqlite_database_path_key` columns store the **names** of keys in the `.env` file (not the secret values themselves); the runtime resolves those names to load the Neo4j and SQLite connections for the space. New spaces get prefixed key names derived from their name (e.g. a space named `New Space` uses `NEW_SPACE_NEO4J_URI`). When a space's prefixed key is not present in the `.env` file, the runtime falls back to the shared default key (`NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, `SQLITE_DATABASE_PATH`), so you only need to define a space-specific key when you want to override the default. Below is a table that demonstrates the column labels with the expected types and examples:


| id          | name       | endpoint                                               | labels                                              | keys                                                    | neo4j_uri_key | neo4j_user_key | neo4j_password_key | sqlite_database_path_key | creation_date               |
| ----------- | ---------- | ------------------------------------------------------ | --------------------------------------------------- | ------------------------------------------------------- | ------------- | -------------- | ------------------ | ------------------------ | --------------------------- |
| UID         | string     | URL or null                                            | JSON                                                | JSON                                                    | string        | string         | string             | string                   | ISO 8601                    |
| `primary`   | `primary`  | null                                                   | `{"labels":["create","read","update","delete"]}`    | `{"keys":["SUPER_ADMIN", "ADMIN", "CLIENT"]}`           | `NEO4J_URI`   | `NEO4J_USER`   | `NEO4J_PASSWORD`   | `SQLITE_DATABASE_PATH`   | `2026-05-18T00:53:54Z`      |
| `e3kg5mg34` | `Personal` | `https://hooks.example.com/webhook/instances/a1b2c3d4` | `{"labels":["person", "place", "event"]}`           | `{"keys":["n8k4m2p9qx", "w7v3y1z6rt", …]}`              | `NEO4J_URI`   | `NEO4J_USER`   | `NEO4J_PASSWORD`   | `SQLITE_DATABASE_PATH`   | `2026-04-30T11:53:24-04:00` |

#### Queries

The `queries` table stores persisted CRUD / QUERY executor packages: Cypher statements, SQLite statements, and parameter definitions as JSON **arrays** in `TEXT` columns (same shapes as `cypher`, `sqlite`, and `parameters` on CRUD package v2 in `Docs/Example JSON schema/QUERY-package.schema.json`). Policy columns control STEP authoring/runtime access: `kind` (`system`/`user`), `operation` (`create`/`read`/`update`/`delete`), `runtime_enabled` (`0`/`1`), and `author_selectable` (`0`/`1`). Apply the DDL with `sqlite3 data.db < Engine/schema/queries-table.sql` on new databases; existing `data.db` files are migrated automatically when the dev server reads or upserts catalog queries. To seed starter system primitives, run `sqlite3 data.db < Engine/schema/queries-seed-system.sql` (includes concrete STEP, SCHEMA, and INSTANCE starter implementations, plus validator-friendly INSTANCE parameter contracts using schema attributive labels and serialized properties payloads).

| id          | name               | kind              | operation            | runtime_enabled | author_selectable | cypher                       | sqlite                       | parameters                    |
| ----------- | ------------------ | ----------------- | -------------------- | --------------- | ----------------- | ---------------------------- | ---------------------------- | ----------------------------- |
| UID         | string             | `system` or `user`| `create/read/update/delete` | 0 or 1          | 0 or 1            | JSON array of Cypher strings | JSON array of SQLite strings | JSON array of parameter objects |
| `a1b2c3d4`  | `create_step_node` | `system`          | `create`             | `1`             | `1`               | `["CREATE (n:STEP {id: $id}) RETURN n"]` | `["INSERT INTO entities (id, node_label, common_label, payload, ...) VALUES (...)"]` | `[{ "name": "id", "type": "string", "location": "id" }]` |

#### State

The `state` table stores persisted EXECUTION packages (JSON matching `Docs/Example JSON schema/EXECUTION-package.schema.json`), a lifecycle status, and an optional run start timestamp. Apply the DDL with `sqlite3 data.db < Engine/schema/state-table.sql` on new databases; the dev server also creates this table automatically on first catalog access if it is missing.

| id  | package                         | status                                      | run_start_date              |
| --- | ------------------------------- | ------------------------------------------- | --------------------------- |
| UID | JSON EXECUTION package object   | `active`, `pending`, or `inactive`          | ISO 8601 (null until run)   |

#### Regex

The `regex` table stores named validation patterns for SCHEMA property `format` when `data_type` is `string`. The React QUERY builder loads rows into the format dropdown (by `name`) and uses [`App/regex-validator/`](App/regex-validator/) to test default values against the `regex` column. The special row `any` uses an empty pattern and skips format validation. Apply the DDL and seed data with `sqlite3 data.db < Engine/schema/regex-table.sql` on new databases; the dev server also creates and seeds this table automatically on first catalog access if it is missing.

| name   | regex                                      |
| ------ | ------------------------------------------ |
| string | JavaScript `RegExp` source (may be empty)  |
| `any`  | (empty — no format validation)             |
| `email`| `^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$` |
| `phone`| `^\+?[\d\s().-]{7,20}$`                    |
| `point`| `^-?\d+(\.\d+)?\s*,\s*-?\d+(\.\d+)?$`      |
| `URL`  | `^https?://[^\s/$.?#][^\s]*$`              |
| `ZIP`  | `^\d{5}(-\d{4})?$`                         |
| `color`| `^(#[0-9A-Fa-f]{3}|#[0-9A-Fa-f]{6}|[a-zA-Z]+)$` |

Users can add patterns from the form via **+ ADD PATTERN** (inserts a new row through `/api/db/rows`) or edit rows in the SQLite CRUD editor.

#### Schedules
The schedule table holds data pertaining to custom trigger events for workflow execution. Each row’s `payload` is a JSON object of calendar lists: `date`, `time`, `datetime`, `weekday`, `day`, `month`, and `year`. Below is a table that demonstrates the column labels with the expected types and examples:


| space_id    | id          | label              | payload                                                                                                              | creation_date               | modified_date               |
| ----------- | ----------- | ------------------ | -------------------------------------------------------------------------------------------------------------------- | --------------------------- | --------------------------- |
| UID         | UID         | string             | JSON                                                                                                                 | ISO 8601                    | ISO 8601                    |
| `s8hm2nq74` | `e3kg5mg34` | `daily_digest_9am` | `{ "date": [], "time": ["T09:00:00Z"], "datetime": [], "weekday": ["1", "2", "3", "4", "5"], "day": [], "month": [], "year": [] }` | `2026-04-30T11:53:24-04:00` | `2026-05-01T08:12:03-04:00` |

## License

[AGPL-3.0-only](LICENSE). You can run, modify, and self-host pona flow freely. If you
modify it and offer that modified version as a network service, you must publish your
source under the same license. Contributions are welcome; we may ask for a CLA before
accepting outside PRs so the project can keep a dual-license option for a future hosted
product.
