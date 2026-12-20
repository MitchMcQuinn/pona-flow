/**
 * A parked sign-off names the event and the step, and the finished result
 * names the decision and the branch.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/signoff-gate.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  isEventSignOff,
  parkedWaitLabel,
  signOffOutcomeFromResult
} from "../App/ui/src/state/signOff.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");

assert.equal(
  parkedWaitLabel({
    status: "waiting",
    reason: "event",
    event_id: "EV1",
    event_name: "client signed off",
    step_id: "W1",
    step_name: "wait_for_signoff"
  }),
  "waiting for client signed off at wait_for_signoff"
);

assert.equal(
  parkedWaitLabel(
    { status: "waiting", reason: "event", event_id: "EV1", step_id: "W1" },
    { eventName: "client signed off", stepName: "wait_for_signoff" }
  ),
  "waiting for client signed off at wait_for_signoff"
);

assert.equal(parkedWaitLabel({ status: "waiting", reason: "duration", step_name: "hold" }), "waiting at hold");
assert.equal(parkedWaitLabel({ status: "active", reason: "event" }), null);
assert.equal(isEventSignOff({ status: "waiting", reason: "event", event_id: "EV1" }), true);
assert.equal(isEventSignOff({ status: "waiting", reason: "duration" }), false);

const outcome = signOffOutcomeFromResult({
  decision: "approved",
  resolved: { decision: "approved", status: "published", approved: true }
});
assert.equal(outcome.decision, "approved");
assert.equal(outcome.branch, "status: published");

const panel = readFileSync(join(root, "App/ui/src/components/ConfigPanel.tsx"), "utf8");
assert.match(panel, /data-testid="signoff-waiting-label"/);
assert.match(panel, /data-testid="signoff-approve"/);
assert.match(panel, /data-testid="signoff-reject"/);
assert.match(panel, /data-testid="signoff-outcome"/);

console.log("sign-off gate: ok");
