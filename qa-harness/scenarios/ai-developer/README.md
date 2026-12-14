# Scenarios: The AI Developer / Context Engineer

A developer defines a domain ontology, exposes it through the MCP gateway and connects an
LLM agent that reads and changes graph state. The domain is a bill of materials: parts that
contain parts (a type that points at itself), and suppliers that supply parts.

```bash
qa-harness/run.sh --persona ai-developer                        # smoke + regressions + this suite
qa-harness/run.sh --persona ai-developer --suite ai-developer   # this suite only
qa-harness/run.sh --persona ai-developer --only 'dev.mcp.*'     # one group
qa-harness/tools/sync.sh ai-developer                           # publish journal, scenarios and evidence
```

| File | Scenarios | What it covers |
|---|---|---|
| `d01_journey.py` | `dev.journey.*` | The first hour: MCP URL and key from the agents tab, the ontology through the authoring tools, an MCP write and read, the official MCP SDK client, and the chat model from the environment acting as the agent. |
| `d02_graph.py` | `dev.graph.*` | Mutually recursive type definitions, rings, self-loops and a fully connected mesh of records, a 64-link chain against a 60-hop read, a shared sub-assembly. |
| `d03_mcp_adversarial.py` | `dev.mcp.*` | Wrong JSON types, the type's own contract on write, a unique property, missing and blank required values, partial updates, links to the wrong type, writes that match nothing, concurrent updates, two answers to one paused run, re-linking, type definitions listed as tools, parameter descriptions. |
| `d04_code_execution_removed.py` | `dev.codeexec.*` | Sweep for leftovers of the removed code-execution STEP: builder controls, authoring tool arguments, archived routes and storage, the engine's refusal of an old step, the shipped bundle, and schema file references. |
| `_dev_bom.py` | (helper) | Authors the ontology and its nine tools through the authoring MCP, once per instance (ids cached in `qa-harness/.state/dev-bom.json`), and wraps an agent's tool calls. |
| `_dev_llm.py` | (helper) | A small tool-calling loop over the model named by `PONA_FLOW_CHAT_*`. The key is sent in a header and scrubbed from errors and transcripts. |

Notes for whoever extends this:

- The fixture lives in the space `QA_DEV`. Every scenario writes records under its own random sku
  prefix, so runs do not see each other's data.
- Relationships, links between records and multi-hop reads are authored with the raw `query`
  argument of `create_operation`; `_dev_bom.py` has builders for those shapes.
- `dev.journey.llm-agent` skips when there is no chat key or the configured provider's API is one
  the client does not speak (it reads the provider table from `Engine/server/chat_models.py`).
  The provider and model names are registered secrets here, so results never name them. The model sees only the fixture's own tools, because the gateway also lists
  other spaces' sequences (DEF-harness-001).
- A scenario that fails for a known reason carries that defect's key, so a failure is counted as a
  re-observation and a pass is recorded on the defect as "not reproduced".
- Not automated: opening a pre-removal code STEP in the builder. That needs a `kind: "code"` node
  in the graph, which can only be created by writing Cypher directly.

This persona commits only `qa-harness/journal/ai-developer.jsonl`, `qa-harness/scenarios/ai-developer/`
and `qa-harness/artifacts/ai-developer/`.
