import {
  CHANCE_COLLISIONS,
  CHANCE_MODES,
  type ChanceMode,
  type OperationCollision,
  type SequencialProperties
} from "@pona-flow/authoring";
import { FieldLabel } from "../FieldTip";
import { SegmentToggle } from "../SegmentToggle";

interface ChanceStepConfigProps {
  sp: SequencialProperties;
  onChange: (patch: Partial<SequencialProperties>) => void;
}

function numberOrParam(raw: string): number | string {
  const text = raw.trim();
  if (text.startsWith("$")) return text;
  if (!text) return "";
  const number = Number(text);
  return Number.isFinite(number) ? number : text;
}

export function ChanceStepConfig({ sp, onChange }: ChanceStepConfigProps) {
  const mode: ChanceMode = sp.chance_mode === "dice" ? "dice" : "percent";
  const collision: OperationCollision = (CHANCE_COLLISIONS as readonly string[]).includes(
    String(sp.chance_collision ?? "")
  )
    ? (sp.chance_collision as OperationCollision)
    : "overwrite";

  return (
    <div className="builderBlock">
      <div className="builderField builderSegmentField">
        <label id="builder-chance-mode-label">chance</label>
        <SegmentToggle
          labelledBy="builder-chance-mode-label"
          value={mode}
          testId="builder-chance-mode"
          options={CHANCE_MODES.map((value) => ({
            value,
            label: value === "dice" ? "dice" : "percent"
          }))}
          onChange={(next) => onChange({ chance_mode: next })}
        />
      </div>
      <div className="builderField">
        <FieldLabel tip="Parameter name the result is written under. Dice writes a number. Percent writes true or false.">
          result name
        </FieldLabel>
        <input
          className="builderMono"
          data-testid="builder-chance-name"
          value={sp.chance_name ?? ""}
          placeholder="chance"
          onChange={(e) => onChange({ chance_name: e.target.value })}
        />
      </div>
      {mode === "dice" ? (
        <>
          <div className="builderField">
            <FieldLabel tip="How many dice to roll. A $parameter is allowed.">count</FieldLabel>
            <input
              className="builderMono"
              data-testid="builder-chance-count"
              value={sp.chance_count ?? 1}
              onChange={(e) => onChange({ chance_count: numberOrParam(e.target.value) })}
            />
          </div>
          <div className="builderField">
            <FieldLabel tip="Sides on each die. 20 is a d20. A $parameter is allowed.">sides</FieldLabel>
            <input
              className="builderMono"
              data-testid="builder-chance-sides"
              value={sp.chance_sides ?? 20}
              onChange={(e) => onChange({ chance_sides: numberOrParam(e.target.value) })}
            />
          </div>
          <span className="createSequenceHint">
            each die rolls from 1 to sides. the result is the total. a later decision can compare it.
          </span>
        </>
      ) : (
        <>
          <div className="builderField">
            <FieldLabel tip="Whole number from 0 to 100. A $parameter is allowed.">percent</FieldLabel>
            <input
              className="builderMono"
              data-testid="builder-chance-percent"
              value={sp.chance_percent ?? 30}
              onChange={(e) => onChange({ chance_percent: numberOrParam(e.target.value) })}
            />
          </div>
          <span className="createSequenceHint">
            draws 1 to 100. the result is true when the draw is at most this percent. a later link
            can branch on that true or false.
          </span>
        </>
      )}
      <div className="builderField">
        <FieldLabel tip="What happens when the result name is already in the run.">collision</FieldLabel>
        <select
          data-testid="builder-chance-collision"
          value={collision}
          onChange={(e) => onChange({ chance_collision: e.target.value as OperationCollision })}
        >
          {CHANCE_COLLISIONS.map((value) => (
            <option key={value} value={value}>
              {value}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}
