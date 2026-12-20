import type { RelationshipPattern } from "../../../state/builder/types";
import { FieldLabel } from "../FieldTip";
import {
  branchChoiceOf,
  normalizeConditionParameter,
  patchForBranchChoice,
  patchForConditionInput,
  storedConditionParameter,
  usesOperationBranchPicker,
  type BranchChoice
} from "./stepRelCondition";

interface StepRelConditionFieldProps {
  relationship: RelationshipPattern;
  readOnly: boolean;
  onPatch: (patch: Partial<RelationshipPattern>) => void;
  /** Evaluation name of the source STEP when that step is an operation. */
  sourceEvaluationName?: string;
}

const BRANCH_OPTIONS: Array<{ value: BranchChoice; label: string }> = [
  { value: "always", label: "always" },
  { value: "true", label: "true" },
  { value: "false", label: "false" }
];

// STEP relationship guard: a parameter name resolved from an earlier step's response.
// The transition runs only when that parameter coerces to the expected boolean
// ("true"/"1" -> true; "false"/"0"/anything else -> false). Two sibling
// relationships can therefore branch on a single parameter — one expecting true,
// the other expecting false. An unresolved parameter coerces to false.
export function StepRelConditionField({
  relationship,
  readOnly,
  onPatch,
  sourceEvaluationName
}: StepRelConditionFieldProps) {
  const evaluationName = normalizeConditionParameter(sourceEvaluationName ?? "");
  const stored = storedConditionParameter(relationship);
  const operationPicker = usesOperationBranchPicker(relationship, evaluationName);
  const parameter = stored || (operationPicker ? evaluationName : "");
  const choice = branchChoiceOf(relationship);
  const typedValue =
    relationship.condition_type === "parameter" ? relationship.condition ?? "" : "";

  if (readOnly) {
    return (
      <>
        <div className="builderField">
          <label>condition (parameter)</label>
          <input readOnly value={parameter ? `$${parameter}` : ""} />
        </div>
        <div className="builderField">
          <label>expected result</label>
          <input readOnly value={choice} />
        </div>
      </>
    );
  }

  if (operationPicker) {
    return (
      <div className="builderField">
        <FieldLabel tip="branch on this operation's evaluation. always follows either result.">
          when {evaluationName} is
        </FieldLabel>
        <select
          data-testid="builder-link-branch"
          aria-label={`when ${evaluationName} is`}
          value={choice}
          onChange={(e) =>
            onPatch(
              patchForBranchChoice(e.target.value as BranchChoice, evaluationName)
            )
          }
        >
          {BRANCH_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
    );
  }

  return (
    <>
      <div className="builderField">
        <FieldLabel tip="accepts $paramName or the bare name from an earlier step's response.">
          condition (parameter)
        </FieldLabel>
        <input
          className="builderMono"
          data-testid="builder-link-condition"
          placeholder="$paramName from an earlier step's response"
          value={typedValue}
          onChange={(e) =>
            onPatch(patchForConditionInput(e.target.value, relationship.condition_expected))
          }
        />
      </div>
      <div className="builderField">
        <label>expected result</label>
        <select
          data-testid="builder-link-branch"
          aria-label="expected result"
          value={choice}
          onChange={(e) =>
            onPatch(
              patchForBranchChoice(e.target.value as BranchChoice, typedValue || stored)
            )
          }
        >
          {BRANCH_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
    </>
  );
}
