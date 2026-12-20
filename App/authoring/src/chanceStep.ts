/**
 * Chance STEP authoring helpers.
 *
 * A chance step rolls dice or draws a percent and writes the result into the
 * current run. Dice writes a number. Percent writes true or false. Count,
 * sides, and percent are literals or a $parameter.
 */

import { isValidParameterName } from "./stepBodyParams.js";
import type { ChanceMode, OperationCollision, SequencialProperties } from "./types.js";

export const CHANCE_MODES: readonly ChanceMode[] = ["dice", "percent"];
export const CHANCE_COLLISIONS: readonly OperationCollision[] = [
  "overwrite",
  "skip",
  "append",
  "sequence"
];
export const MAX_CHANCE_DICE = 100;
export const MAX_CHANCE_SIDES = 1000;

const PARAM_REF_RE = /^\$[A-Za-z_][A-Za-z0-9_]*$/;

export function isChanceStep(sp: SequencialProperties | null | undefined): boolean {
  return Boolean(sp && sp.query_id === undefined && sp.step_type === "chance");
}

export function defaultChanceStep(): Pick<
  SequencialProperties,
  "chance_mode" | "chance_name" | "chance_collision" | "chance_count" | "chance_sides" | "chance_percent"
> {
  return {
    chance_mode: "percent",
    chance_name: "chance",
    chance_collision: "overwrite",
    chance_count: 1,
    chance_sides: 20,
    chance_percent: 30
  };
}

function wholeNumberWarnings(
  label: string,
  raw: number | string | undefined,
  minimum: number,
  maximum: number
): string[] {
  if (raw === undefined || raw === "") {
    return [`${label} is required.`];
  }
  if (typeof raw === "string") {
    const text = raw.trim();
    if (PARAM_REF_RE.test(text)) return [];
    const number = Number(text);
    if (!Number.isInteger(number)) return [`${label} must be a whole number or a $parameter.`];
    raw = number;
  }
  if (typeof raw !== "number" || !Number.isInteger(raw)) {
    return [`${label} must be a whole number or a $parameter.`];
  }
  if (raw < minimum || raw > maximum) {
    return [`${label} must be from ${minimum} to ${maximum}.`];
  }
  return [];
}

/** Shape problems the builder can see on its own. Empty array = complete enough to save. */
export function chanceStepWarnings(sp: SequencialProperties | null | undefined): string[] {
  if (!isChanceStep(sp) || !sp) return [];
  const warnings: string[] = [];
  const mode = sp.chance_mode === "dice" ? "dice" : sp.chance_mode === "percent" ? "percent" : "";
  if (!mode) warnings.push("Chance mode must be dice or percent.");
  const name = String(sp.chance_name ?? "").trim();
  if (!name) {
    warnings.push("Chance name is required.");
  } else if (!isValidParameterName(name)) {
    warnings.push(
      "Chance name must be a parameter name (letter or underscore, then letters, digits, or underscores)."
    );
  }
  const collision = sp.chance_collision ?? "overwrite";
  if (!(CHANCE_COLLISIONS as readonly string[]).includes(collision)) {
    warnings.push("Collision must be overwrite, skip, append, or sequence.");
  }
  if (mode === "dice") {
    warnings.push(...wholeNumberWarnings("Dice count", sp.chance_count ?? 1, 1, MAX_CHANCE_DICE));
    warnings.push(...wholeNumberWarnings("Dice sides", sp.chance_sides ?? 20, 2, MAX_CHANCE_SIDES));
  }
  if (mode === "percent") {
    warnings.push(...wholeNumberWarnings("Chance percent", sp.chance_percent ?? 30, 0, 100));
  }
  return warnings;
}
