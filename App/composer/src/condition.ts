/** STEP POINTS_TO parameter conditions name a run value, with or without a leading `$`. */

export function normalizeConditionParameter(raw: unknown): string {
  return String(raw ?? "")
    .trim()
    .replace(/^\$+/, "")
    .trim();
}
