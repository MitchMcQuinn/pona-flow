/**
 * STEP transition gates the executor evaluates.
 *
 * ``null`` always follows. ``parameter`` gates on a boolean run value. Any other
 * type (cypher, implicit, query) is stored and then treated as unconditional, so
 * authoring refuses it before the edge is saved.
 */

export const ENFORCED_TRANSITION_TYPES = new Set(["null", "parameter"]);

export function transitionConditionType(value: unknown): string {
  return String(value ?? "").trim().toLowerCase();
}

export function isUnevaluatedTransitionType(value: unknown): boolean {
  const kind = transitionConditionType(value);
  return kind !== "" && !ENFORCED_TRANSITION_TYPES.has(kind);
}

export function unevaluatedTransitionMessage(conditionType: string): string {
  const shown = transitionConditionType(conditionType) || "unknown";
  return (
    `A transition condition_type of '${shown}' is not evaluated, so it cannot be saved. ` +
    "Use 'parameter' to gate the branch on a boolean, or 'null' to always follow."
  );
}
