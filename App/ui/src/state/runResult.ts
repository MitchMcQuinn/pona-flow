/** Map a finished sequence run onto the workbench result panel. */

import type { RunExecutedStep, RunResult } from "./builder/types";

export interface FinishedRunPayload {
  resolved?: Record<string, unknown> | null;
  executed?: unknown;
  executed_count?: unknown;
  final_result?: {
    kind?: string;
    columns?: string[];
    rows?: Array<Record<string, unknown>>;
    graph?: RunResult["graph"];
    response?: string;
    status?: number;
    ok?: boolean;
    error?: string;
  } | null;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asExecuted(value: unknown): RunExecutedStep[] {
  if (!Array.isArray(value)) return [];
  const steps: RunExecutedStep[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== "object") continue;
    const row = entry as Record<string, unknown>;
    const stepId = String(row.step_id ?? "").trim();
    if (!stepId) continue;
    const step: RunExecutedStep = { step_id: stepId };
    if (row.query_id != null && String(row.query_id).trim()) {
      step.query_id = String(row.query_id);
    }
    if (row.endpoint != null && String(row.endpoint).trim()) {
      step.endpoint = String(row.endpoint);
    }
    if (row.kind != null && String(row.kind).trim()) {
      step.kind = String(row.kind);
    }
    if (row.resource_id != null && String(row.resource_id).trim()) {
      step.resource_id = String(row.resource_id);
    }
    if (typeof row.iteration === "number" && Number.isFinite(row.iteration)) {
      step.iteration = row.iteration;
    }
    steps.push(step);
  }
  return steps;
}

/** Loop pass count from the stamped iterations, or 0 when the run did not loop. */
export function loopPassCount(executed: RunExecutedStep[]): number {
  let max = -1;
  for (const step of executed) {
    if (typeof step.iteration === "number" && step.iteration > max) {
      max = step.iteration;
    }
  }
  return max >= 0 ? max + 1 : 0;
}

function responseBody(final: FinishedRunPayload["final_result"]): string {
  return String(final?.response ?? "").trim();
}

function hasEndpointOutcome(final: FinishedRunPayload["final_result"]): boolean {
  if (!final || final.kind !== "response") return false;
  if (responseBody(final)) return true;
  if (typeof final.status === "number" && final.status > 0) return true;
  if (typeof final.error === "string" && final.error.trim()) return true;
  return false;
}

/**
 * Graph and table results stay as they are. An endpoint with a body, status, or
 * error stays a response. An empty operation-step response shows the run values
 * and the executed steps instead of "No response body returned."
 */
export function finishedRunToPanelResult(result: FinishedRunPayload): RunResult | null {
  const final = result.final_result ?? null;
  if (final && final.kind === "graph") {
    return {
      kind: "graph",
      columns: final.columns,
      rows: final.rows,
      graph: final.graph
    };
  }
  if (final && final.kind === "table") {
    return { kind: "table", columns: final.columns, rows: final.rows };
  }
  if (hasEndpointOutcome(final)) {
    return {
      kind: "response",
      response: final?.response,
      status: final?.status,
      ok: final?.ok,
      error: final?.error
    };
  }

  const resolved = asRecord(result.resolved);
  const executed = asExecuted(result.executed);
  const passCount = loopPassCount(executed);
  const executedCount =
    typeof result.executed_count === "number" && Number.isFinite(result.executed_count)
      ? result.executed_count
      : executed.length;

  if (Object.keys(resolved).length === 0 && executed.length === 0 && !final) {
    return null;
  }

  return {
    kind: "run",
    resolved,
    executed,
    passCount,
    executedCount,
    ok: final?.ok
  };
}

export function formatRunValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/** One-based pass label for a zero-based engine iteration. */
export function passLabel(iteration: number | undefined): string {
  if (typeof iteration !== "number" || !Number.isFinite(iteration)) return "";
  return `pass ${iteration + 1}`;
}
