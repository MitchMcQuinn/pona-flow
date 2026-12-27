/**
 * A chat plan reserves an id for each operation before that row is saved.
 * Preflight must not GET /api/queries/{id} for those reserved ids, or the canvas
 * logs a 404 for every planned operation. An id that is already in the catalog
 * is still loaded so an update can reuse the stored package.
 *
 * Run: ./node_modules/.bin/tsx ../../tests/chat-plan-catalog-lookup.mjs  (from App/ui)
 */

import assert from "node:assert/strict";

import { preflightChatItems } from "../App/authoring/src/index.ts";
import connector from "../App/connector/src/index.ts";

const SPACE_ID = "space-plan-lookup";
const reservedGets = [];
const catalogGets = [];
let catalog = [];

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
  if (path === "/api/generate-id") return json({ id: "minted-id" });
  if (path === "/api/schema/definition") return json({ error: "missing schema" }, 404);
  if (path === "/api/graph/nodes-by-label") return json({ nodes: [] });
  if (path === "/api/graph/attributive-label-exists") return json({ exists: false });
  if (path === "/api/graph/id-exists") return json({ exists: false });
  if (path === "/api/graph/instance-property-exists") return json({ exists: false });
  if (path === "/api/queries" && method === "GET") {
    catalogGets.push(parsed.searchParams.get("space_id"));
    return json({ queries: catalog });
  }
  if (path.startsWith("/api/queries/") && method === "GET") {
    const id = decodeURIComponent(path.slice("/api/queries/".length));
    reservedGets.push(id);
    const row = catalog.find((entry) => entry.id === id);
    if (!row) return json({ error: `no query ${id}` }, 404);
    return json(row);
  }
  return json({ error: `unhandled ${method} ${path}` }, 500);
}

connector.configure({ apiBase: "http://fake.local", fetch: fakeFetch, headers: () => ({}) });

function plannedRead(id) {
  return {
    kind: "upsert_query",
    summary: "Load post",
    payload: {
      id,
      name: "read_post",
      kind: "operation",
      operation: "read",
      node_label: "INSTANCE",
      attributive_label: "post",
      add_as_sequence: false,
    },
  };
}

catalog = [];
reservedGets.length = 0;
catalogGets.length = 0;
const reserved = await preflightChatItems(SPACE_ID, [
  plannedRead("ID_planned_one"),
  plannedRead("ID_planned_two"),
]);
assert.deepEqual(reservedGets, [], `reserved ids were fetched: ${reservedGets.join(", ")}`);
assert.ok(catalogGets.length >= 1, "preflight should list the catalog before deciding a reserved id is unsaved");
assert.ok(Array.isArray(reserved));

catalog = [
  {
    id: "ID_saved_read",
    name: "read_post",
    kind: "operation",
    operation: "read",
    runtime_enabled: 1,
    author_selectable: 1,
    cypher: ["MATCH (n:INSTANCE) RETURN n"],
    sqlite: [],
    parameters: [],
    builder_config: {
      query: {
        id: "ID_saved_read",
        name: "read_post",
        operation: "read",
        parameters: [],
        match: [],
      },
    },
  },
];
reservedGets.length = 0;
await preflightChatItems(SPACE_ID, [plannedRead("ID_saved_read")]);
assert.ok(
  reservedGets.includes("ID_saved_read"),
  "an id already in the catalog should still be loaded",
);
