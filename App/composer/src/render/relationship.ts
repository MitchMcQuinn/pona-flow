/** Cypher relationship segment rendering. */

import { GRAPH_PAYLOAD_LABELS } from "../constants.js";
import { renderPropertyAssignment, renderPropertyMap } from "../cypher-keys.js";
import { relationshipPropertiesForCypher } from "../entity/properties.js";
import { isEntityReference } from "../entity/predicates.js";
import type { GraphNodeLabel, PropertyBinding, RelationshipPattern } from "../types.js";

interface RenderRelOpts {
  variable?: string;
  clauseLabel?: GraphNodeLabel | string;
  operation?: string;
}

export function relationshipDirection(rel: RelationshipPattern | null | undefined): "incoming" | "outgoing" {
  return rel && rel.direction === "incoming" ? "incoming" : "outgoing";
}

function cypherPropertyOpts(options: RenderRelOpts): {
  clauseLabel?: GraphNodeLabel | string;
  operation?: string;
  graphOnly: boolean;
} {
  return {
    clauseLabel: options.clauseLabel,
    operation: options.operation,
    graphOnly:
      options.operation === "create" &&
      !!options.clauseLabel &&
      GRAPH_PAYLOAD_LABELS.includes(options.clauseLabel as (typeof GRAPH_PAYLOAD_LABELS)[number]),
  };
}

/**
 * An INSTANCE link is one edge between two records of a relationship type.
 *
 * MERGE matches every property inside the pattern, so a second link with a new
 * quantity (or a newly minted id) would create another edge. The pattern keeps
 * the type. The id is set only when the edge is created. Every other property
 * is assigned afterwards, and a value the caller did not send is left as it was.
 */
function instanceRelationshipWrite(
  rel: RelationshipPattern,
  options: RenderRelOpts
): { pattern: PropertyBinding[]; onCreate: PropertyBinding[]; assign: PropertyBinding[] } {
  const all = relationshipPropertiesForCypher(rel, cypherPropertyOpts(options));
  const variableLength = !!(
    rel.length &&
    (rel.length.min !== undefined || rel.length.max !== undefined)
  );
  const split =
    options.clauseLabel === "INSTANCE" &&
    options.operation === "create" &&
    !isEntityReference(rel) &&
    !variableLength;
  if (!split) return { pattern: all, onCreate: [], assign: [] };
  return {
    pattern: all.filter((p) => p.key === "attributive_label"),
    onCreate: all.filter((p) => p.key === "id"),
    assign: all.filter((p) => p.key !== "attributive_label" && p.key !== "id"),
  };
}

/** SET / ON CREATE SET clauses for one INSTANCE relationship, or empty when it is not a link. */
export function instanceRelationshipAssignments(
  rel: RelationshipPattern | null | undefined,
  opts: RenderRelOpts = {}
): { onCreate: string[]; assign: string[] } {
  if (!rel) return { onCreate: [], assign: [] };
  const variable = (rel.variable || opts.variable || "").trim();
  if (!variable || isEntityReference(rel)) return { onCreate: [], assign: [] };
  const write = instanceRelationshipWrite(rel, opts);
  const line = (property: PropertyBinding) => renderPropertyAssignment(variable, property);
  return { onCreate: write.onCreate.map(line), assign: write.assign.map(line) };
}

export function renderRelationship(rel: RelationshipPattern | null | undefined, opts: RenderRelOpts = {}): string {
  if (!rel) return "-[]->";
  const options = opts || {};
  const relVar = rel.variable || options.variable;
  if (!relVar) return "-[]->";
  if (isEntityReference(rel)) {
    const direction = relationshipDirection(rel);
    if (direction === "incoming") return `<-[${relVar}]-`;
    return `-[${relVar}]->`;
  }
  const relType = rel.type || "POINTS_TO";
  const write = instanceRelationshipWrite(rel, options);
  let mid = "[";
  mid += relVar;
  if (relType) {
    mid += ":";
    mid += relType;
  }
  // Cypher grammar: the variable-length range must precede the property map
  // ([r:TYPE*0..5 { key: value }]), never follow it.
  if (rel.length && (rel.length.min !== undefined || rel.length.max !== undefined)) {
    const min = rel.length.min !== undefined && rel.length.min !== "" ? rel.length.min : 1;
    const max = rel.length.max;
    if (max !== undefined && max !== null && max !== "") {
      mid += `*${min}..${max}`;
    } else {
      mid += `*${min}..`;
    }
  }
  mid += renderPropertyMap(write.pattern);
  mid += "]";

  const direction = relationshipDirection(rel);
  if (direction === "incoming") return `<-${mid}-`;
  return `-${mid}->`;
}
