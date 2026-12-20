import { normalizeConditionParameter } from "@pona-flow/composer";
import type { NodePattern, RelationshipPattern } from "../../../state/builder/types";

export type BranchChoice = "always" | "true" | "false";

export { normalizeConditionParameter };

/** Evaluation name of an upstream operation step, or empty when the source is not an operation. */
export function sourceOperationEvaluationName(node: NodePattern | undefined | null): string {
  const sp = node?.sequencial_properties;
  if (!sp || sp.step_type !== "operation") return "";
  return normalizeConditionParameter(sp.operation_evaluation?.name ?? "");
}

export function storedConditionParameter(relationship: RelationshipPattern): string {
  if (relationship.condition_type !== "parameter") return "";
  return normalizeConditionParameter(relationship.condition ?? "");
}

export function branchChoiceOf(relationship: RelationshipPattern): BranchChoice {
  if (relationship.condition_type !== "parameter") return "always";
  return relationship.condition_expected === false ? "false" : "true";
}

/**
 * When the source is an operation, the form can bind the link to that step's
 * evaluation name. A stored condition that names a different parameter stays
 * on the free-text form so an existing `ok` gate is not rewritten.
 */
export function usesOperationBranchPicker(
  relationship: RelationshipPattern,
  evaluationName: string
): boolean {
  const name = normalizeConditionParameter(evaluationName);
  if (!name) return false;
  const stored = storedConditionParameter(relationship);
  return !stored || stored === name;
}

export function patchForBranchChoice(
  choice: BranchChoice,
  parameter: string
): Partial<RelationshipPattern> {
  if (choice === "always") {
    return { condition_type: "null", condition: "", condition_expected: undefined };
  }
  const typed = String(parameter ?? "").trim();
  const name = normalizeConditionParameter(typed);
  return {
    condition_type: "parameter",
    condition: name || typed,
    condition_expected: choice === "true"
  };
}

export function patchForConditionInput(
  raw: string,
  previousExpected?: boolean
): Partial<RelationshipPattern> {
  const typed = raw.trim();
  if (!typed) {
    return { condition_type: "null", condition: "", condition_expected: undefined };
  }
  return {
    condition_type: "parameter",
    condition: typed,
    condition_expected: previousExpected ?? true
  };
}
