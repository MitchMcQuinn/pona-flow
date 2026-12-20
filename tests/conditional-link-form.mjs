/**
 * Conditional STEP links accept `$paramName` and show the true/false choice.
 *
 * When the source step is an operation, the form binds to that step's evaluation
 * name so a builder can pick true / false / always without typing a hidden name.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/conditional-link-form.mjs
 */
import assert from "node:assert/strict";
import composer from "../App/composer/src/index.ts";
import {
  branchChoiceOf,
  normalizeConditionParameter,
  patchForBranchChoice,
  patchForConditionInput,
  sourceOperationEvaluationName,
  storedConditionParameter,
  usesOperationBranchPicker
} from "../App/ui/src/components/builder/fields/stepRelCondition.ts";

assert.equal(normalizeConditionParameter("$approved"), "approved");
assert.equal(normalizeConditionParameter("approved"), "approved");
assert.equal(normalizeConditionParameter("  $approved  "), "approved");
assert.equal(normalizeConditionParameter("$"), "");

assert.equal(
  sourceOperationEvaluationName({
    sequencial_properties: {
      step_type: "operation",
      operation_evaluation: { name: "approved" }
    }
  }),
  "approved"
);
assert.equal(
  sourceOperationEvaluationName({
    sequencial_properties: { step_type: "wait" }
  }),
  ""
);

const emptyLink = { condition_type: "null", condition: "" };
assert.equal(usesOperationBranchPicker(emptyLink, "approved"), true);
assert.equal(branchChoiceOf(emptyLink), "always");

const truePatch = patchForBranchChoice("true", "approved");
assert.deepEqual(truePatch, {
  condition_type: "parameter",
  condition: "approved",
  condition_expected: true
});
assert.equal(branchChoiceOf(truePatch), "true");

const falsePatch = patchForBranchChoice("false", "$approved");
assert.equal(falsePatch.condition, "approved");
assert.equal(falsePatch.condition_expected, false);
assert.equal(branchChoiceOf(falsePatch), "false");

assert.deepEqual(patchForBranchChoice("always", "approved"), {
  condition_type: "null",
  condition: "",
  condition_expected: undefined
});

const hinted = patchForConditionInput("$approved");
assert.equal(hinted.condition_type, "parameter");
assert.equal(hinted.condition, "$approved");
assert.equal(hinted.condition_expected, true);
assert.equal(storedConditionParameter(hinted), "approved");
assert.equal(branchChoiceOf(hinted), "true");
assert.equal(usesOperationBranchPicker(hinted, "approved"), true);

const otherParam = {
  condition_type: "parameter",
  condition: "ok",
  condition_expected: false
};
assert.equal(
  usesOperationBranchPicker(otherParam, "approved"),
  false,
  "a stored gate on a different parameter stays editable as text"
);

function transitionQuery(condition) {
  return {
    id: "query-transition",
    name: "DECIDE -> PUBLISH",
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
                  variable: "a1",
                  alias_mode: "define",
                  node_source: "existing",
                  attributive_label: "DECIDE",
                  id_binding: { key: "id", value: "step-decide" },
                  properties: []
                }
              },
              {
                kind: "relationship",
                relationship: {
                  variable: "rel1",
                  alias_mode: "define",
                  type: "POINTS_TO",
                  attributive_label: "NEXT",
                  id_binding: { key: "id", value: "rel-next" },
                  properties: [],
                  condition_type: "parameter",
                  condition,
                  condition_expected: true
                }
              },
              {
                kind: "node",
                node: {
                  variable: "b1",
                  alias_mode: "define",
                  node_source: "existing",
                  attributive_label: "PUBLISH",
                  id_binding: { key: "id", value: "step-publish" },
                  properties: []
                }
              }
            ]
          }
        ]
      }
    ]
  };
}

for (const written of ["$approved", "approved"]) {
  const composed = composer.composeQuery(transitionQuery(written));
  const sqlite = (composed.sqlite || []).join("\n");
  assert.match(
    sqlite,
    /"condition":"approved"/,
    `${written} is stored as the bare evaluation name`
  );
  assert.doesNotMatch(
    sqlite,
    /"condition":"\$approved"/,
    `${written} is not stored with the hint's leading $`
  );
  assert.match(
    composed.cypher,
    /condition: 'approved'/,
    `${written} is written to the graph as the bare evaluation name`
  );
  assert.doesNotMatch(
    composed.cypher,
    /condition: '\$approved'/,
    `${written} is not written to the graph as a $ parameter token`
  );
}

console.log("conditional-link-form: ok");
