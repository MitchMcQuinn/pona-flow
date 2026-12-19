/**
 * DEF-ai-developer-006: defining a type must not add a runtime agent tool.
 *
 * A documented create_operation that creates a SCHEMA (for example create_part)
 * used to publish a one-step sequence. tools/list then offered that sequence
 * with no inputs except state_id, and calling it returned the SCHEMA node.
 * The type is still saved and, with execute=true, still written. A record tool
 * such as add_part stays listed and still creates an INSTANCE.
 *
 * The catalog assertions always run. When local Neo4j answers, the saved
 * packages are applied to a throwaway SQLite catalog and that graph, tools/list
 * is read from the gateway, and add_part is run. A missing database skips that
 * check. Run from App/ui:
 *   npx tsx ../../tests/type-definition-not-a-tool.mjs
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { applyChatIntents, publishesAsRuntimeSequence } from "../App/authoring/src/index.ts";
import connector from "../App/connector/src/index.ts";
import { connectTestClient } from "../App/mcp/src/testing.ts";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SPACE_ID = "space-type-tools";
const stamp = randomBytes(4).toString("hex");
const label = `qdef006_part_${stamp}`;
const widget = `qdef006_widget_${stamp}`;
const chatLabel = `qdef006_chat_${stamp}`;
const typeTitle = `${label}_type`;
const createWidget = `create_${widget}`;
const addTitle = `add_${label}`;
const addChat = `add_${chatLabel}`;
const SKU = "SKU-1";
const RECORD_NAME = "Widget";

assert.equal(
  publishesAsRuntimeSequence(
    { operation: "create", match: [{ label: "SCHEMA" }] },
    undefined
  ),
  false
);
assert.equal(
  publishesAsRuntimeSequence(
    { operation: "create", match: [{ label: "SCHEMA" }] },
    true
  ),
  true
);
assert.equal(
  publishesAsRuntimeSequence(
    { operation: "create", match: [{ label: "INSTANCE" }] },
    undefined
  ),
  true
);
assert.equal(
  publishesAsRuntimeSequence(
    { operation: "read", match: [{ label: "INSTANCE" }] },
    undefined
  ),
  true
);

const partSchema = {
  schema_id: `schema-${label}`,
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
      key: "sku",
      value_type: "string",
      is_required: true,
      is_key: true,
      is_label: false,
      is_indexed: true,
      is_embedded: false,
    },
    {
      key: "name",
      value_type: "string",
      is_required: true,
      is_key: false,
      is_label: true,
      is_indexed: false,
      is_embedded: false,
    },
  ],
};

const chatSchema = {
  schema_id: `schema-${chatLabel}`,
  schemata: [
    {
      key: "id",
      value_type: "UID",
      is_required: true,
      is_key: true,
      is_label: false,
    },
    {
      key: "name",
      value_type: "string",
      is_required: true,
      is_key: false,
      is_label: true,
    },
  ],
};

const schemas = new Map([
  [label, partSchema],
  [chatLabel, chatSchema],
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

function mintId() {
  idCounter += 1;
  return `ID_${randomBytes(16).toString("hex")}`;
}

const calls = [];

async function fakeFetch(url, init = {}) {
  const parsed = new URL(url);
  const pathName = parsed.pathname;
  const method = (init.method || "GET").toUpperCase();
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ method, path: pathName, body });

  if (pathName === "/api/generate-id") return json({ id: mintId() });
  if (pathName === "/api/schema/definition") {
    const wanted = parsed.searchParams.get("attributive_label") || "";
    const schema = schemas.get(wanted);
    if (!schema) {
      return json({ error: `No SCHEMA node with attributive_label '${wanted}'` }, 404);
    }
    return json({ space_id: SPACE_ID, attributive_label: wanted, ...schema });
  }
  if (pathName === "/api/graph/nodes-by-label") {
    const nodeLabel = parsed.searchParams.get("node_label");
    if (nodeLabel !== "STEP") return json({ nodes: [] });
    return json({
      nodes: [...stepNodes.entries()].map(([attributive_label, node]) => ({
        attributive_label,
        ...node,
      })),
    });
  }
  if (pathName === "/api/graph/attributive-label-exists") {
    return json({ exists: stepNodes.has(parsed.searchParams.get("attributive_label")) });
  }
  if (pathName === "/api/graph/id-exists") return json({ exists: false });
  if (pathName === "/api/graph/instance-property-exists") return json({ exists: false });
  if (pathName === "/api/graph/step-wrap-entity-id") return json({ entity_id: "" });
  if (pathName === "/api/queries/upsert") {
    queries.set(body.id, body);
    return json({ id: body.id });
  }
  if (pathName === "/api/execute-create") {
    for (const taken of body.attributive_labels ?? []) {
      stepNodes.set(taken, { id: (body.attributive_label_owner_ids ?? [])[0] ?? "" });
    }
    return json({ ok: true, result: { cypher: [] } });
  }
  return json({ error: `unhandled ${method} ${pathName}` }, 500);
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

function runtimeTitles() {
  return [...queries.values()]
    .filter(
      (row) =>
        row.kind === "sequence" &&
        row.runtime_enabled &&
        row.triggerable !== false &&
        !row.suspended
    )
    .map((row) => row.name);
}

const defined = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: typeTitle,
      operation: "create",
      node_label: "SCHEMA",
      attributive_label: label,
      schema_properties: [
        { key: "sku", value_type: "string", is_required: true, is_key: true },
        { key: "name", value_type: "string", is_required: true, is_label: true },
      ],
      execute: true,
    },
  })
);
assert.equal(defined.isError, false, defined.payload.error);
assert.equal(defined.payload.ok, true);
assert.equal(defined.payload.executed, true, "execute=true still writes the type");
assert.equal(defined.payload.sequence_id, null, "a type definition is not a sequence");

const colliding = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: widget,
      operation: "create",
      node_label: "SCHEMA",
      attributive_label: widget,
      schema_properties: [
        { key: "name", value_type: "string", is_required: true, is_label: true },
      ],
      execute: true,
    },
  })
);
assert.equal(colliding.isError, false, colliding.payload.error);
assert.equal(colliding.payload.sequence_id, null);
const widgetRows = [...queries.values()].filter((row) => row.name === createWidget);
assert.equal(widgetRows.length, 1, "the wrap is still named create_<type>");
assert.equal(widgetRows[0].kind, "operation");

const added = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: addTitle,
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: label,
      instance_properties: [
        { key: "sku", value: "$sku" },
        { key: "name", value: "$name" },
      ],
      parameters: [
        { name: "sku", is_required: true },
        { name: "name", is_required: true },
      ],
    },
  })
);
assert.equal(added.isError, false, added.payload.error);
assert.ok(added.payload.sequence_id, "add_part stays a runnable sequence");
const addSequence = queries.get(added.payload.sequence_id);
assert.equal(addSequence.kind, "sequence");
assert.equal(addSequence.name, addTitle);
assert.equal(addSequence.runtime_enabled, true);
assert.notEqual(addSequence.triggerable, false);

const listed = runtimeTitles();
assert.ok(!listed.includes(typeTitle), listed.join(", "));
assert.ok(!listed.includes(createWidget), listed.join(", "));
assert.ok(listed.includes(addTitle), listed.join(", "));

const chat = await applyChatIntents(SPACE_ID, [
  {
    kind: "upsert_schema",
    summary: "Type",
    payload: {
      attributive_label: chatLabel,
      properties: [{ key: "name", value_type: "string", is_required: true, is_label: true }],
    },
  },
  {
    kind: "upsert_query",
    summary: "Add",
    payload: {
      name: addChat,
      kind: "operation",
      operation: "create",
      node_label: "INSTANCE",
      attributive_label: chatLabel,
      instance_properties: [{ key: "name", value: "$name" }],
      parameters: [{ name: "name", is_required: true }],
    },
  },
]);
assert.equal(chat.ok, true, chat.failed ? chat.failed.error : "chat apply failed");
const afterChat = runtimeTitles();
assert.ok(!afterChat.includes(`create_${chatLabel}`), afterChat.join(", "));
assert.ok(afterChat.includes(addChat), afterChat.join(", "));

const explicitName = `explicit_${stamp}`;
const explicit = parse(
  await client.callTool({
    name: "create_operation",
    arguments: {
      space_id: SPACE_ID,
      name: explicitName,
      operation: "create",
      node_label: "SCHEMA",
      attributive_label: explicitName,
      schema_properties: [
        { key: "name", value_type: "string", is_required: true, is_label: true },
      ],
      add_as_sequence: true,
    },
  })
);
assert.equal(explicit.isError, false, explicit.payload.error);
assert.ok(explicit.payload.sequence_id, "an explicit add_as_sequence still publishes");

function startLive() {
  const python = path.join(root, ".venv/bin/python");
  const helper = path.join(root, "tests/helpers/type-definition-live.py");
  const child = spawn(python, [helper, root], { stdio: ["pipe", "pipe", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString();
  });
  const lines = [];
  let pending = "";
  const waiters = [];
  child.stdout.on("data", (chunk) => {
    pending += chunk.toString();
    let nl = pending.indexOf("\n");
    while (nl >= 0) {
      const line = pending.slice(0, nl).trim();
      pending = pending.slice(nl + 1);
      if (line) {
        if (waiters.length) waiters.shift()(line);
        else lines.push(line);
      }
      nl = pending.indexOf("\n");
    }
  });
  function nextLine() {
    if (lines.length) return Promise.resolve(lines.shift());
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        reject(new Error(`live helper timed out\n${stderr.slice(-2000)}`));
      }, 60000);
      waiters.push((line) => {
        clearTimeout(timer);
        resolve(line);
      });
      child.on("exit", () => {
        clearTimeout(timer);
        reject(new Error(`live helper exited\n${stderr.slice(-2000)}`));
      });
    });
  }
  function send(command) {
    child.stdin.write(`${JSON.stringify(command)}\n`);
  }
  return { child, nextLine, send };
}

const session = startLive();
try {
  const first = JSON.parse(await session.nextLine());
  if (first.skip) {
    console.log("type-definition-not-a-tool: catalog ok; local neo4j skipped");
  } else if (first.error) {
    throw new Error(first.error);
  } else {
    connector.configure({
      apiBase: first.base,
      fetch: globalThis.fetch,
      headers: () => ({ Authorization: first.authorization, Origin: first.base }),
    });
    const liveType = parse(
      await client.callTool({
        name: "create_operation",
        arguments: {
          space_id: first.space_id,
          name: typeTitle,
          operation: "create",
          node_label: "SCHEMA",
          attributive_label: label,
          schema_properties: [
            { key: "sku", value_type: "string", is_required: true, is_key: true },
            { key: "name", value_type: "string", is_required: true, is_label: true },
          ],
          execute: true,
        },
      })
    );
    assert.equal(liveType.isError, false, liveType.payload.error);
    assert.equal(liveType.payload.executed, true);
    assert.equal(liveType.payload.sequence_id, null);

    const liveAdd = parse(
      await client.callTool({
        name: "create_operation",
        arguments: {
          space_id: first.space_id,
          name: addTitle,
          operation: "create",
          node_label: "INSTANCE",
          attributive_label: label,
          instance_properties: [
            { key: "sku", value: "$sku" },
            { key: "name", value: "$name" },
          ],
          parameters: [
            { name: "sku", is_required: true },
            { name: "name", is_required: true },
          ],
        },
      })
    );
    assert.equal(liveAdd.isError, false, liveAdd.payload.error);
    assert.ok(liveAdd.payload.sequence_id);

    session.send({
      cmd: "run",
      add_title: addTitle,
      label,
      sku: SKU,
      record_name: RECORD_NAME,
    });
    const ran = JSON.parse(await session.nextLine());
    if (ran.error) throw new Error(ran.error);
    const titles = (ran.tools || []).map((tool) => tool.title);
    assert.ok(!titles.includes(typeTitle), titles.join(", "));
    assert.ok(!titles.includes(createWidget), titles.join(", "));
    const add = (ran.tools || []).find((tool) => tool.title === addTitle);
    assert.ok(add, titles.join(", "));
    assert.ok(add.inputs.includes("sku"), add.inputs.join(", "));
    assert.ok(add.inputs.includes("name"), add.inputs.join(", "));
    assert.equal(ran.status, "inactive", JSON.stringify({
      status: ran.status,
      message: ran.message,
      parameters: ran.parameters,
      record_count: ran.record_count,
    }));
    assert.ok(ran.record_count >= 1, JSON.stringify({
      status: ran.status,
      message: ran.message,
      record_count: ran.record_count,
    }));
    console.log("type-definition-not-a-tool: live tools/list and record ok");
  }
} finally {
  try {
    session.send({ cmd: "done" });
  } catch {
    // The helper may already have exited.
  }
  await new Promise((resolve) => {
    if (session.child.exitCode !== null) resolve();
    else {
      const timer = setTimeout(() => {
        session.child.kill();
        resolve();
      }, 8000);
      session.child.on("exit", () => {
        clearTimeout(timer);
        resolve();
      });
    }
  });
}

await close();
connector.resetConfig();

console.log("type-definition-not-a-tool: ok");
