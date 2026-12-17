/**
 * Authoring schemas no longer offer a STEP transition gate the executor does not
 * evaluate. cypher, implicit, and query are refused before the edge is saved.
 *
 * Run: npx tsx tests/transition-gate-types.mjs   (from App/ui, or via tests/run-all.sh)
 */
import assert from "node:assert/strict";

import { validateQuery } from "../App/authoring/src/index.ts";
import { buildStepTransitionQuery } from "../App/mcp/src/index.ts";
import { connectTestClient } from "../App/mcp/src/testing.ts";

const config = { apiBase: "http://127.0.0.1:8765", spaceId: "", agentKey: "" };
const { client, close } = await connectTestClient(config);
const { tools } = await client.listTools();
const transition = tools.find((tool) => tool.name === "create_step_transition");
assert.ok(transition, "create_step_transition is an authoring tool");
const conditionType = transition.inputSchema.properties.condition_type;
const enumValues = conditionType.enum ?? conditionType.anyOf?.map((entry) => entry.const);
assert.deepEqual(
  [...enumValues].sort(),
  ["null", "parameter"],
  "the authoring tool schema only offers the gates the executor evaluates"
);
assert.match(
  String(conditionType.description || ""),
  /not accepted/,
  "the tool description must not advertise cypher, implicit, or query as gates"
);
await close();

const ids = { queryId: "q-gate", entityIds: ["rel-1"] };
const endpoints = {
  from: { id: "step-start", attributive_label: "start" },
  to: { id: "step-never", attributive_label: "never" },
  relationship_label: "next",
};

for (const conditionTypeName of ["cypher", "implicit", "query"]) {
  assert.throws(
    () =>
      buildStepTransitionQuery(
        {
          ...endpoints,
          condition_type: conditionTypeName,
          condition: conditionTypeName === "query" ? "ID_does_not_exist" : "false",
        },
        ids
      ),
    /not evaluated/,
    `${conditionTypeName} is refused before the transition query is built`
  );
}

const parameter = buildStepTransitionQuery(
  { ...endpoints, condition_type: "parameter", condition: "$never_set", condition_expected: false },
  ids
);
assert.equal(
  validateQuery(parameter, false).some((warning) => /not evaluated/.test(warning)),
  false,
  "a parameter gate still validates"
);

function stepTransition(conditionTypeName, condition) {
  return {
    id: "query-transition",
    name: "start -> never",
    operation: "create",
    parameters: [],
    match: [
      {
        label: "STEP",
        optional: false,
        patterns: [
          {
            path: [
              {
                kind: "node",
                node: {
                  variable: "start",
                  alias_mode: "define",
                  node_source: "existing",
                  attributive_label: "start",
                  id_binding: { key: "id", value: "step-start" },
                  properties: [],
                },
              },
              {
                kind: "relationship",
                relationship: {
                  variable: "rel1",
                  alias_mode: "define",
                  type: "POINTS_TO",
                  attributive_label: "next",
                  id_binding: { key: "id", value: "rel-1" },
                  properties: [],
                  condition_type: conditionTypeName,
                  condition,
                },
              },
              {
                kind: "node",
                node: {
                  variable: "never",
                  alias_mode: "define",
                  node_source: "existing",
                  attributive_label: "never",
                  id_binding: { key: "id", value: "step-never" },
                  properties: [],
                },
              },
            ],
          },
        ],
      },
    ],
  };
}

for (const conditionTypeName of ["cypher", "implicit", "query"]) {
  const warnings = validateQuery(stepTransition(conditionTypeName, "false"), false);
  assert.ok(
    warnings.some((warning) => /not evaluated/.test(warning)),
    `${conditionTypeName} blocks the workbench save`
  );
}

const schemaEdge = stepTransition("cypher", "EXISTS { MATCH (n:INSTANCE) }");
schemaEdge.match[0].label = "SCHEMA";
assert.equal(
  validateQuery(schemaEdge, false).some((warning) => /not evaluated/.test(warning)),
  false,
  "a SCHEMA relationship condition is not a sequence transition"
);

console.log("transition-gate-types: ok");
