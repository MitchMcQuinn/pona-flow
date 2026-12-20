/** Copy and outcome helpers for a run parked on a human sign-off. */

export interface ParkedWait {
  status?: string | null;
  reason?: string | null;
  event_id?: string | null;
  event_name?: string | null;
  step_id?: string | null;
  step_name?: string | null;
}

export interface SignOffOutcome {
  decision: string;
  branch: string;
  resolved: Record<string, unknown>;
}

export function parkedWaitLabel(
  wait: ParkedWait | null | undefined,
  names?: { eventName?: string | null; stepName?: string | null }
): string | null {
  if (!wait || wait.status !== "waiting") return null;
  const eventName = String(names?.eventName || wait.event_name || wait.event_id || "").trim();
  const stepName = String(names?.stepName || wait.step_name || wait.step_id || "").trim();
  if (wait.reason === "event" || wait.event_id) {
    if (eventName && stepName) return `waiting for ${eventName} at ${stepName}`;
    if (eventName) return `waiting for ${eventName}`;
    if (stepName) return `waiting for a sign-off at ${stepName}`;
    return "waiting for a sign-off";
  }
  if (stepName) return `waiting at ${stepName}`;
  return "waiting";
}

export function isEventSignOff(wait: ParkedWait | null | undefined): boolean {
  return Boolean(wait && wait.status === "waiting" && (wait.reason === "event" || wait.event_id));
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function signOffBranch(resolved: Record<string, unknown> | null | undefined): string {
  const values = resolved ?? {};
  for (const key of ["status", "branch", "decision", "approved", "published"]) {
    if (values[key] !== undefined && values[key] !== null && String(values[key]).trim() !== "") {
      return `${key}: ${formatValue(values[key])}`;
    }
  }
  return "finished";
}

export function signOffOutcomeFromResult(result: {
  decision?: unknown;
  resolved?: Record<string, unknown> | null;
}): SignOffOutcome {
  const resolved = result.resolved && typeof result.resolved === "object" ? result.resolved : {};
  const decision = String(result.decision || resolved.decision || "").trim() || "finished";
  return {
    decision,
    branch: signOffBranch(resolved),
    resolved
  };
}
