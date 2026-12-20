/**
 * Composer STEP payload for chance kind.
 *
 * Run: ``npx tsx tests/chance-step-payload.mjs`` from App/ui, or via tests/run-all.sh.
 */
import assert from "node:assert/strict";
import { isStepChance, isStepOperation, stepEntityPayload } from "../App/composer/src/step/endpoint.ts";
import { chanceStepWarnings, defaultChanceStep } from "../App/authoring/src/chanceStep.ts";

assert.equal(isStepChance({ step_type: "chance" }), true);
assert.equal(isStepChance({ step_type: "operation" }), false);
assert.equal(isStepOperation({ step_type: "chance" }), false);

const percent = JSON.parse(
  stepEntityPayload({
    step_type: "chance",
    chance_mode: "percent",
    chance_name: " ambush ",
    chance_collision: "overwrite",
    chance_percent: 30
  })
);
assert.equal(percent.kind, "chance");
assert.equal(percent.mode, "percent");
assert.equal(percent.name, "ambush");
assert.equal(percent.percent, 30);
assert.equal(percent.sides, undefined);

const dice = JSON.parse(
  stepEntityPayload({
    step_type: "chance",
    ...defaultChanceStep(),
    chance_mode: "dice",
    chance_name: "d20",
    chance_count: 1,
    chance_sides: 20
  })
);
assert.equal(dice.kind, "chance");
assert.equal(dice.mode, "dice");
assert.equal(dice.count, 1);
assert.equal(dice.sides, 20);
assert.equal(dice.percent, undefined);

assert.deepEqual(
  chanceStepWarnings({
    step_type: "chance",
    ...defaultChanceStep()
  }),
  []
);
assert.ok(
  chanceStepWarnings({
    step_type: "chance",
    chance_mode: "percent",
    chance_name: "",
    chance_percent: 30
  }).some((message) => message.includes("required"))
);
assert.ok(
  chanceStepWarnings({
    step_type: "chance",
    chance_mode: "dice",
    chance_name: "d20",
    chance_count: 1,
    chance_sides: 1
  }).some((message) => message.includes("sides"))
);

console.log("chance-step-payload checks passed");
