/**
 * After a loop of operation steps, the result panel shows the pass count and
 * the run values when there is no response body.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/loop-result-panel.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  finishedRunToPanelResult,
  loopPassCount,
  passLabel
} from "../App/ui/src/state/runResult.ts";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");

const fiveTurnLoop = {
  status: "inactive",
  resolved: { ok: true, alive: false, log: "turn.turn.turn.turn.turn." },
  executed: [0, 1, 2, 3, 4].map((iteration) => ({
    step_id: "take_turn",
    query_id: "",
    endpoint: "",
    kind: "operation",
    iteration
  })),
  executed_count: 5,
  final_result: { kind: "response", ok: true, response: "" }
};

const panel = finishedRunToPanelResult(fiveTurnLoop);
assert.equal(panel?.kind, "run", "an empty operation-step response becomes a run result");
assert.equal(panel?.passCount, 5, "five loop iterations are five passes");
assert.equal(panel?.resolved?.log, "turn.turn.turn.turn.turn.");
assert.equal(panel?.resolved?.alive, false);
assert.equal(panel?.executed?.length, 5);
assert.deepEqual(
  panel?.executed?.map((step) => step.iteration),
  [0, 1, 2, 3, 4]
);
assert.equal(loopPassCount(panel?.executed ?? []), 5);
assert.equal(passLabel(0), "pass 1");
assert.equal(passLabel(4), "pass 5");

const withBody = finishedRunToPanelResult({
  resolved: { ok: true },
  executed: [{ step_id: "call", kind: "endpoint" }],
  final_result: { kind: "response", ok: true, status: 200, response: '{"hello":"world"}' }
});
assert.equal(withBody?.kind, "response", "a real response body stays an HTTP result");
assert.equal(withBody?.response, '{"hello":"world"}');

const emptyEndpoint = finishedRunToPanelResult({
  resolved: {},
  executed: [{ step_id: "call" }],
  final_result: { kind: "response", ok: true, status: 204, response: "" }
});
assert.equal(emptyEndpoint?.kind, "response", "an HTTP status keeps the endpoint result view");
assert.equal(emptyEndpoint?.status, 204);

const graph = finishedRunToPanelResult({
  resolved: { n: 1 },
  final_result: {
    kind: "graph",
    columns: ["id"],
    rows: [{ id: "n1" }],
    graph: { nodes: [{ element_id: "n1", labels: ["Hero"], properties: {} }], relationships: [] }
  }
});
assert.equal(graph?.kind, "graph");

const table = finishedRunToPanelResult({
  final_result: { kind: "table", columns: ["name"], rows: [{ name: "decision" }] }
});
assert.equal(table?.kind, "table", "the sign-off outcome table is unchanged");

const view = readFileSync(join(root, "App/ui/src/components/results/ResultView.tsx"), "utf8");
assert.match(view, /data-testid="result-run"/);
assert.match(view, /data-testid="result-pass-count"/);
assert.match(view, /data-testid="result-run-values"/);
assert.match(view, /data-testid="result-executed-steps"/);
assert.match(view, /data-testid="result-response"/);

const app = readFileSync(join(root, "App/ui/src/App.tsx"), "utf8");
assert.match(app, /finishedRunToPanelResult/);
assert.match(app, /applyParkedResumeResult/);
assert.match(app, /kind: "table"/);
assert.match(app, /sign-off \$\{outcome\.decision\}/);

const signOffPanel = readFileSync(join(root, "App/ui/src/components/ConfigPanel.tsx"), "utf8");
assert.match(signOffPanel, /data-testid="signoff-outcome"/);
assert.match(signOffPanel, /data-testid="signoff-outcome-decision"/);

console.log("loop result panel: ok");
