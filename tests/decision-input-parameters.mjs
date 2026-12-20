/**
 * A decision step's bare $name shows up as an input, with a type and a description.
 *
 * $name.field still reads an object already in the run. $secret is never an input.
 *
 * Run: npx tsx tests/decision-input-parameters.mjs   (tsx lives in App/ui)
 */
import assert from "node:assert/strict";

import { syncParametersFromReferences } from "../App/authoring/src/parameterRefs.ts";

function operationQuery(evaluation, parameters = [], assignments = []) {
  return {
    id: "query-decide",
    name: "decide",
    operation: "read",
    parameters,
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
                  variable: "n1",
                  alias_mode: "define",
                  attributive_label: "DECIDE",
                  properties: [],
                  sequencial_properties: {
                    step_type: "operation",
                    operation_evaluation: evaluation,
                    operation_assignments: assignments
                  }
                }
              }
            ]
          }
        ]
      }
    ]
  };
}

function decide(statements) {
  return {
    name: "big",
    collision: "overwrite",
    group_junction: "AND",
    groups: [{ statement_junction: "AND", statements }]
  };
}

{
  const synced = syncParametersFromReferences(
    operationQuery(decide([{ x: "$amount", operator: ">", y: 100 }]))
  );
  assert.equal(synced.parameters.length, 1);
  assert.equal(synced.parameters[0].name, "amount");
  assert.equal(synced.parameters[0].is_required, true);
  assert.equal(synced.parameters[0].schematic_properties.value_type, "number");
  assert.equal(synced.parameters[0].description, "Read by a decision step.");
}

{
  const synced = syncParametersFromReferences(
    operationQuery(decide([{ x: "$client_sign_off", operator: "=", y: false }]))
  );
  assert.equal(synced.parameters[0].name, "client_sign_off");
  assert.equal(synced.parameters[0].schematic_properties.value_type, "boolean");
  assert.equal(synced.parameters[0].is_required, true);
}

{
  const synced = syncParametersFromReferences(
    operationQuery(
      decide([
        { x: "$user.email", operator: "ENDS WITH", y: "@corp.example.com" },
        { x: "$secret.token", operator: "EXISTS" }
      ])
    )
  );
  assert.deepEqual(
    synced.parameters.map((parameter) => parameter.name),
    [],
    "dotted reads and credentials are not inputs"
  );
}

{
  const synced = syncParametersFromReferences(
    operationQuery(decide([{ x: "$amount", operator: ">", y: 100 }]), [
      {
        name: "amount",
        data_type: "string",
        value: "",
        is_required: false,
        description: "How much the caller meant",
        schematic_properties: { value_type: "string", is_required: false }
      }
    ])
  );
  assert.equal(synced.parameters.length, 1);
  assert.equal(synced.parameters[0].description, "How much the caller meant");
  assert.equal(synced.parameters[0].schematic_properties.value_type, "string");
}

{
  const synced = syncParametersFromReferences(
    operationQuery(decide([{ x: 1, operator: "=", y: 1 }]), [], [
      { when: "always", type: "number", key: "hp", value: 25, collision: "subtract" }
    ])
  );
  assert.equal(synced.parameters.length, 1);
  assert.equal(synced.parameters[0].name, "hp");
  assert.equal(synced.parameters[0].schematic_properties.value_type, "number");
  assert.equal(synced.parameters[0].is_required, true);
}

console.log("All decision-input parameter checks passed.");
