/**
 * Live authoring-MCP check: create_sequence and update_sequence refuse a
 * for/while condition whose name is not a declared parameter or RETURN alias.
 *
 * Expects a running local engine:
 *   PONA_FLOW_API_BASE, PONA_FLOW_SPACE_ID, PONA_FLOW_KEY, ENTRY_STEP
 *
 * Run from App/ui: ``tsx ../../tests/undeclared-loop-name-mcp.mjs``
 */

import assert from "node:assert/strict";

import { connectTestClient } from "../App/mcp/src/testing.ts";
import { configureConnector } from "../App/mcp/src/config.ts";

const apiBase = (process.env.PONA_FLOW_API_BASE || "").replace(/\/$/, "");
const spaceId = (process.env.PONA_FLOW_SPACE_ID || "").trim();
const agentKey = (process.env.PONA_FLOW_KEY || "").trim();
const entryStep = (process.env.ENTRY_STEP || "").trim();
const REASON =
  "for/while tests 'hp_left', which is not a parameter of this sequence or a RETURN alias projected by any of its steps.";

if (!apiBase || !spaceId || !agentKey || !entryStep) {
  console.log("undeclared-loop-name-mcp: skip (live engine env is not set)");
  process.exit(0);
}

const config = { apiBase, spaceId, agentKey };
configureConnector(config);
const { client, close } = await connectTestClient(config);

function parse(result) {
  const text = result.content?.[0]?.text || "{}";
  return { ...JSON.parse(text), isError: Boolean(result.isError) };
}

const createdBad = parse(
  await client.callTool({
    name: "create_sequence",
    arguments: {
      space_id: spaceId,
      entry_step: entryStep,
      name: "undeclared while mcp",
      group_title: "QA",
      loop: {
        type: "for_while",
        condition: { parameter: "hp_left", operator: "=", value: "1" },
        max_iterations: 4,
      },
    },
  })
);
assert.equal(createdBad.isError, true, JSON.stringify(createdBad));
assert.equal(createdBad.ok, false);
assert.equal(createdBad.error, REASON);

const createdOk = parse(
  await client.callTool({
    name: "create_sequence",
    arguments: {
      space_id: spaceId,
      entry_step: entryStep,
      name: "alias while mcp",
      group_title: "QA",
      loop: {
        type: "for_while",
        condition: { parameter: "message", operator: "=", value: "keep" },
        max_iterations: 4,
      },
    },
  })
);
assert.equal(createdOk.ok, true, JSON.stringify(createdOk));
assert.ok(createdOk.sequence_id);

const updatedBad = parse(
  await client.callTool({
    name: "update_sequence",
    arguments: {
      space_id: spaceId,
      sequence_id: createdOk.sequence_id,
      loop: {
        type: "for_while",
        condition: { parameter: "hp_left", operator: "=", value: "1" },
        max_iterations: 4,
      },
    },
  })
);
assert.equal(updatedBad.isError, true, JSON.stringify(updatedBad));
assert.equal(updatedBad.ok, false);
assert.equal(updatedBad.error, REASON);

await close();
console.log("undeclared-loop-name-mcp: ok");
