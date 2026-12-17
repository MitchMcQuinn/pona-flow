/**
 * DEF-harness-004: a flat INSTANCE create_operation loads the type first.
 *
 * The documented create names properties with instance_properties and does not
 * repeat the type's automatic id key. Without the SCHEMA definition those
 * properties have no schematic_properties, so validation rejects the save with
 * "INSTANCE node requires a key property value for create." The workbench and
 * the chat path already copy the live definition, including that UID key, onto
 * the node before they validate. create_operation has to do the same.
 *
 * A concrete (non-UID) key still needs a value. A raw query is left alone.
 *
 * Run: npx tsx tests/instance-flat-create.mjs   (tsx lives in App/ui)
 */

import assert from "node:assert/strict";

import { buildOperationQuery, validateQuery } from "../App/authoring/src/index.ts";
import connector from "../App/connector/src/index.ts";
import { connectTestClient } from "../App/mcp/src/testing.ts";

const SPACE_ID = "space-flat-instance";

const noteSchema = {
  schema_id: "schema-note",
  schemata: [
    {
      key: "id",
      value_type: "UID",
      is_required: true,
      is_key: true,
      is_label: false,
      is_indexed: false,
      is_embedded: false,
    },
    {
      key: "title",
      value_type: "string",
      is_required: true,
      is_key: false,
      is_label: true,
      is_indexed: false,
      is_embedded: false,
    },
  ],
};

// The stored payload omitted is_key. The definition load still has to attach
// the automatic UID id before validation.
const bareNoteSchema = {
  schema_id: "schema-bare-note",
  schemata: [
    {
      key: "body",
      value_type: "string",
      is_required: true,
      is_key: false,
      is_label: true,
      is_indexed: false,
    },
  ],
};

const skuSchema = {
  schema_id: "schema-sku",
  schemata: [
    {
      key: "sku",
      value_type: "string",
      is_required: true,
      is_key: true,
      is_label: false,
      is_indexed: true,
    },
    {
      key: "name",
      value_type: "string",
      is_required: true,
      is_key: false,
      is_label: true,
      is_indexed: false,
    },
  ],
};

const schemas = new Map([
  ["q1471e5_note", noteSchema],
  ["bare_note", bareNoteSchema],
  ["sku_item", skuSchema],
]);

const queries = new Map();
const stepNodes = new Map();
let idCounter = 0;

function json(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function fakeFetch(url, init = {}) {
  const parsed = new URL(url);
  const path = parsed.pathname;
  const method = (init.method || "GET").toUpperCase();
  const body = init.body ? JSON.parse(init.body) : undefined;

  if (path === "/api/generate-id") {
    idCounter += 1;
    return json({ id: `id-${idCounter}` });
  }
  if (path === "/api/schema/definition") {
    const label = parsed.searchParams.get("attributive_label") || "";
    const schema = schemas.get(label);
    if (!schema) {
      return json({ error: `No SCHEMA node with attributive_label '${label}'` }, 404);
    }
    return json({
      space_id: SPACE_ID,
      attributive_label: label,
      ...schema,
    });
  }
  if (path === "/api/graph/nodes-by-label") {
    const nodeLabel = parsed.searchParams.get("node_label");
    if (nodeLabel !== "STEP") return json({ nodes: [] });
    return json({
      nodes: [...stepNodes.entries()].map(([attributive_label, node]) => ({
        attributive_label,
        ...node,
      })),
    });
  }
  if (path === "/api/graph/attributive-label-exists") {
    return json({ exists: stepNodes.has(parsed.searchParams.get("attributive_label")) });
  }
  if (path === "/api/graph/id-exists") return json({ exists: false });
  if (path === "/api/graph/instance-property-exists") return json({ exists: false });
  if (path === "/api/graph/step-wrap-entity-id") return json({ entity_id: "" });
  if (path === "/api/queries/upsert") {
    queries.set(body.id, body);
    return json({ id: body.id });
  }
  if (path === "/api/execute-create") {
    for (const label of body.attributive_labels ?? []) {
      stepNodes.set(label, { id: (body.attributive_label_owner_ids ?? [])[0] ?? "" });
    }
    return json({ ok: true, result: { cypher: [] } });
  }
  return json({ error: `unhandled ${method} ${path}` }, 500);
}

connector.configure({ apiBase: "http://fake.local", fetch: fakeFetch, headers: () => ({}) });

const { client, close } = await connectTestClient({
  apiBase: "http://fake.local",
  spaceId: SPACE_ID,
  agentKey: "",
});

function parse(result) {
  const payload = JSON.parse(result.content[0].text);
  return { isError: result.isError === true, payload };
}

function createdNode(operationId) {
  const row = queries.get(operationId);
  assert.ok(row, `catalog row ${operationId} was saved`);
  return row.builder_config.query.match[0].patterns[0].path[0].node;
}

const bare = buildOperationQuery(
  {
    name: "q1471e5_add note",
    operation: "create",
    node_label: "INSTANCE",
    attributive_label: "q1471e5_note",
    instance_properties: [{ key: "title", value: "$title" }],
    parameters: [{ name: "title", is_required: true }],
  },
  { queryId: "preview", entityIds: ["preview-entity"] }
);
assert.ok(
  validateQuery(bare, true).some((warning) =>
    warning.includes("INSTANCE node requires a key property value for create.")
  ),
  "the flat query still fails validation until the type definition is loaded"
);

const created = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "q1471e5_add note",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: "q1471e5_note",
      instance_properties: [{ key: "title", value: "$title" }],
      parameters: [{ name: "title", is_required: true }],
      add_as_sequence: true,
    },
  })
);
assert.equal(created.isError, false, created.payload.error);
assert.equal(created.payload.ok, true);
assert.ok(created.payload.operation_id, "the create is saved");

const note = createdNode(created.payload.operation_id);
const idKey = note.properties.find((property) => property.key === "id");
const title = note.properties.find((property) => property.key === "title");
assert.equal(idKey.schematic_properties.is_key, true);
assert.equal(idKey.schematic_properties.value_type, "UID");
assert.equal(title.value, "$title");
assert.equal(title.schematic_properties.is_label, true);
assert.equal(note.id_binding, undefined, "a UID key is minted at run time, not baked in");

const saved = queries.get(created.payload.operation_id);
const cypher = saved.cypher.join("\n");
assert.match(cypher, /\$id__q1471e5_note/);
assert.match(cypher, /\$title/);
const minted = saved.parameters.find((parameter) => parameter.name === "id__q1471e5_note");
assert.equal(minted.auto_generate, true);
assert.equal(minted.value_type, "UID");
assert.deepEqual(validateQuery(saved.builder_config.query, true), []);

const bareNote = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "add bare note",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: "bare_note",
      instance_properties: [{ key: "body", value: "hello" }],
      add_as_sequence: false,
    },
  })
);
assert.equal(bareNote.isError, false, bareNote.payload.error);
const bareNode = createdNode(bareNote.payload.operation_id);
const bareId = bareNode.properties.find((property) => property.key === "id");
assert.equal(bareId.schematic_properties.value_type, "UID");
assert.equal(bareId.schematic_properties.is_key, true);
assert.match(queries.get(bareNote.payload.operation_id).cypher.join("\n"), /\$id__bare_note/);

const missingKey = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "add sku item",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: "sku_item",
      instance_properties: [{ key: "name", value: "Widget" }],
      add_as_sequence: false,
    },
  })
);
assert.equal(missingKey.isError, true);
assert.match(missingKey.payload.error, /requires a key property value/);

const withKey = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "add sku item keyed",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: "sku_item",
      instance_properties: [
        { key: "sku", value: "SKU-1" },
        { key: "name", value: "Widget" },
      ],
      add_as_sequence: false,
    },
  })
);
assert.equal(withKey.isError, false, withKey.payload.error);
const skuNode = createdNode(withKey.payload.operation_id);
assert.equal(skuNode.id_binding.value, "SKU-1");
assert.doesNotMatch(queries.get(withKey.payload.operation_id).cypher.join("\n"), /\$id__/);

const unknown = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "add missing",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: "no_such_type",
      instance_properties: [{ key: "title", value: "x" }],
      add_as_sequence: false,
    },
  })
);
assert.equal(unknown.isError, true);
assert.match(unknown.payload.error, /No SCHEMA named "no_such_type"/);
assert.doesNotMatch(unknown.payload.error, /requires a key property value/);

const raw = buildOperationQuery(
  {
    name: "raw note",
    operation: "create",
    node_label: "INSTANCE",
    attributive_label: "q1471e5_note",
    instance_properties: [{ key: "title", value: "hello" }],
  },
  { queryId: "raw-query", entityIds: ["raw-entity"] }
);
const rawResult = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: "raw note",
      operation: "create",
      node_label: "INSTANCE",
      query: raw,
      add_as_sequence: false,
    },
  })
);
assert.equal(rawResult.isError, true);
assert.match(
  rawResult.payload.error,
  /requires a key property value/,
  "a raw query is not rewritten from the type definition"
);

await close();
connector.resetConfig();

console.log("instance-flat-create: ok");
