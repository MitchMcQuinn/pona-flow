/**
 * Join STEP authoring helpers.
 *
 * A join is a barrier: incoming POINTS_TO edges are the arms, and the outgoing
 * edge is "then". There are no duration / URL fields; compose rejects a join
 * with no inbound arm, a join inside a loop body, or a join that can reach
 * another join. A lone join is saved as a STEP and is not filed as a sequence.
 */

import type { QueryObject, SequencialProperties } from "./types.js";

/** Shown when a join is saved without inbound arms, or compose refuses that sequence. */
export const JOIN_NEEDS_INBOUND_STEPS =
  "A join needs inbound steps. Draw the arms into the join; the outgoing edge is the continuation.";

export function isJoinStep(sp: SequencialProperties | null | undefined): boolean {
  return Boolean(sp && sp.query_id === undefined && sp.step_type === "join");
}

/** True when a create-STEP package writes a join node. */
export function createdStepIsJoin(query: QueryObject): boolean {
  if (query.operation !== "create" || query.match?.[0]?.label !== "STEP") return false;
  for (const clause of query.match ?? []) {
    for (const pattern of clause.patterns ?? []) {
      for (const el of pattern.path ?? []) {
        if (el.kind === "relationship") continue;
        if (el.node.alias_mode === "reference") continue;
        if (isJoinStep(el.node.sequencial_properties)) return true;
      }
    }
  }
  return false;
}

/**
 * Shape problems the builder can see on its own. Empty array = complete enough to save.
 * Graph-level checks (inbound edges, join-in-loop, nested joins) are compose-only.
 */
export function joinStepWarnings(sp: SequencialProperties | null | undefined): string[] {
  if (!isJoinStep(sp)) return [];
  return [];
}
