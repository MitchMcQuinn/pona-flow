/**
 * A sequence can include the steps downstream of its entry, and adding the next
 * step onto a sequence does not publish that step as its own sequence.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/sequence-downstream-steps.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import composer from "./helpers/composer.mjs";
import {
  appendFollowingStepToPathQuery,
  buildAddNextStepQuery,
  composeDownstreamSequenceCypher,
  downstreamSequenceBuilderConfig,
  isSingleNewStepCreate,
  oneStepSequenceBuilderConfig,
  sequenceWalksOpenDownstream,
  stepCreateHasRelationships
} from "../App/authoring/src/index.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");

const oneStep = oneStepSequenceBuilderConfig("SEQ_ONE", "draft_post");
assert.equal(
  sequenceWalksOpenDownstream({
    cypher: ["MATCH (step:STEP { attributive_label: 'draft_post' }) RETURN *"],
    builder_config: oneStep
  }),
  false,
  "a one-step wrap stays scoped to its entry"
);

const downstream = downstreamSequenceBuilderConfig("SEQ_PIPE", "draft_post");
assert.equal(downstream.query.read_traversal, "downstream");
assert.equal(
  sequenceWalksOpenDownstream({
    cypher: composeDownstreamSequenceCypher("draft_post"),
    builder_config: downstream
  }),
  true,
  "a downstream snapshot walks the steps that follow the entry"
);

const cypher = composeDownstreamSequenceCypher("draft_post").join("\n");
assert.match(cypher, /\[\*\s*\]\s*->/, "downstream Cypher walks POINTS_TO from the entry");
assert.match(cypher, /draft_post/, "downstream Cypher still names the entry STEP");

const composed = composer.composeQuery(downstream.query);
assert.match(
  composed.cypher,
  /\[\*\s*\]\s*->/,
  "the create-sequence default composes a downstream walk"
);

const addQuery = buildAddNextStepQuery({
  from: { id: "STEP_DRAFT", attributive_label: "draft_post", sequencial_properties: {} },
  relationshipId: "REL_NEXT"
});
assert.equal(addQuery.operation, "create");
assert.equal(stepCreateHasRelationships(addQuery), true, "add next step writes a hop");
assert.equal(
  isSingleNewStepCreate(addQuery),
  false,
  "a following step is not a lone STEP that would publish as its own sequence"
);
const path = addQuery.match[0].patterns[0].path;
assert.equal(path[0].kind, "node");
assert.equal(path[0].node.node_source, "existing");
assert.equal(path[0].node.attributive_label, "draft_post");
assert.equal(path[1].kind, "relationship");
assert.equal(path[1].relationship.attributive_label, "NEXT");
assert.equal(path[2].kind, "node");
assert.equal(path[2].node.node_source === "existing", false);

const pathQuery = {
  ...oneStep.query,
  match: [
    {
      label: "STEP",
      patterns: [
        {
          path: [
            {
              kind: "node",
              node: { variable: "n1", attributive_label: "draft_post", properties: [] }
            },
            {
              kind: "relationship",
              relationship: {
                variable: "r1",
                type: "POINTS_TO",
                attributive_label: "NEXT",
                properties: []
              }
            },
            {
              kind: "node",
              node: { variable: "n2", attributive_label: "copy_check", properties: [] }
            }
          ]
        }
      ]
    }
  ]
};
const extended = appendFollowingStepToPathQuery(pathQuery, "copy_check", "design_check");
assert.ok(extended, "a named path can grow by one following step");
const tail = extended.match[0].patterns[0].path.at(-1);
assert.equal(tail.kind, "node");
assert.equal(tail.node.attributive_label, "design_check");
assert.equal(
  appendFollowingStepToPathQuery(pathQuery, "draft_post", "design_check"),
  null,
  "adding from a step that is not the path tail leaves the path unchanged"
);

const builderSrc = readFileSync(join(root, "App/ui/src/components/builder/BuilderPanel.tsx"), "utf8");
const returnSrc = readFileSync(join(root, "App/ui/src/components/builder/ReturnSection.tsx"), "utf8");
const configSrc = readFileSync(join(root, "App/ui/src/components/ConfigPanel.tsx"), "utf8");
const appSrc = readFileSync(join(root, "App/ui/src/App.tsx"), "utf8");

assert.match(
  builderSrc,
  /patchQuery\(setReadTraversal\("downstream"\)\)/,
  "create a sequence starts with the steps that follow the entry"
);
assert.match(
  returnSrc,
  /include the steps that follow/,
  "the sequence form names the downstream walk in the user's words"
);
assert.match(configSrc, /sequence-add-next-step/, "a selected sequence offers add next step");
assert.match(appSrc, /kind: "addNextStep"/, "add next step opens the builder on that sequence");
assert.match(
  builderSrc,
  /includeFollowingStepsInSequence/,
  "saving a following step updates the parent sequence walk"
);
assert.match(
  builderSrc,
  /add to sequence/,
  "the following-step save does not publish a new sequence"
);
assert.match(
  builderSrc,
  /publishCreatedStepAsSequence\(state/,
  "saving a lone first step as a sequence is unchanged"
);

console.log("sequence-downstream-steps: ok");
