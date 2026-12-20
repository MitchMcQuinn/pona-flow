/**
 * Creating a JOIN step saves the STEP and does not file a one-step sequence.
 *
 * The builder used to toast "step published as a one-step sequence" after
 * POST /api/sequence/compose failed. A join with inbound arms is still saved
 * through create-sequence, which is unchanged here.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/join-step-publish.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createdStepIsJoin, JOIN_NEEDS_INBOUND_STEPS } from "../App/authoring/src/joinStep.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");

assert.match(
  JOIN_NEEDS_INBOUND_STEPS,
  /join needs inbound steps/i,
  "the builder sentence says a join needs inbound steps"
);

const joinQuery = {
  id: "Q_JOIN",
  name: "merge_branches_join",
  operation: "create",
  match: [
    {
      label: "STEP",
      patterns: [
        {
          path: [
            {
              kind: "node",
              node: {
                variable: "n",
                properties: [],
                attributive_label: "merge_branches_join",
                node_source: "new",
                sequencial_properties: { step_type: "join" }
              }
            }
          ]
        }
      ]
    }
  ]
};

const httpQuery = {
  ...joinQuery,
  match: [
    {
      label: "STEP",
      patterns: [
        {
          path: [
            {
              kind: "node",
              node: {
                variable: "n",
                properties: [],
                attributive_label: "ping",
                node_source: "new",
                sequencial_properties: { step_type: "http", endpoint: "https://example.test" }
              }
            }
          ]
        }
      ]
    }
  ]
};

assert.equal(createdStepIsJoin(joinQuery), true, "a new join STEP is recognized");
assert.equal(createdStepIsJoin(httpQuery), false, "an HTTP STEP is not treated as a join");

const operationsSrc = readFileSync(join(root, "App/authoring/src/operations.ts"), "utf8");
const publishStart = operationsSrc.indexOf("export async function publishCreatedStepAsSequence");
const publishEnd = operationsSrc.indexOf("export async function withMintedIdParams");
assert.ok(publishStart >= 0 && publishEnd > publishStart, "publishCreatedStepAsSequence is present");
const publishFn = operationsSrc.slice(publishStart, publishEnd);
assert.match(publishFn, /createdStepIsJoin\(ctx\.query\)/, "publish checks whether the STEP is a join");
assert.match(
  publishFn,
  /joinNeedsInbound:\s*true/,
  "a join is saved without wrapping a one-step sequence"
);
assert.match(
  publishFn,
  /if \(joinStep\) \{\s*return \{ stepLabel, joinNeedsInbound: true \};/,
  "join publish returns before autoWrapInSequence"
);
assert.ok(
  publishFn.indexOf("joinNeedsInbound: true") < publishFn.indexOf("autoWrapInSequence"),
  "the join return happens before a one-step sequence is filed"
);

const builderSrc = readFileSync(
  join(root, "App/ui/src/components/builder/BuilderPanel.tsx"),
  "utf8"
);
assert.match(
  builderSrc,
  /result\.joinNeedsInbound/,
  "the builder handles a join that was saved without a sequence"
);
assert.match(
  builderSrc,
  /showToast\(JOIN_NEEDS_INBOUND_STEPS, "error"\)/,
  "the builder shows the inbound-steps error instead of a success toast"
);
assert.doesNotMatch(
  builderSrc.slice(
    builderSrc.indexOf("if (result.joinNeedsInbound)"),
    builderSrc.indexOf("if (result.sequenceId)")
  ),
  /step published as a one-step sequence/,
  "a join save does not claim the step was published as a sequence"
);

const modalSrc = readFileSync(
  join(root, "App/ui/src/components/builder/modals/CreateOperationModal.tsx"),
  "utf8"
);
assert.match(
  modalSrc,
  /a join needs inbound steps/,
  "the save dialog says a join needs inbound steps"
);

console.log("join-step-publish: ok");
