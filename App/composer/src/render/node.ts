/** Cypher node pattern rendering. */

import { GRAPH_PAYLOAD_LABELS } from "../constants.js";
import { renderPropertyMap } from "../cypher-keys.js";
import { nodePropertiesForCypher } from "../entity/properties.js";
import { isEntityReference, isExistingGraphNode } from "../entity/predicates.js";
import { exactParameterName, formatLiteral } from "../literals.js";
import type { GraphNodeLabel, NodePattern } from "../types.js";

interface RenderNodeOpts {
  variable?: string;
  label?: string;
  clauseLabel?: GraphNodeLabel | string;
  operation?: string;
}

export function renderMatchExistingNode(
  node: NodePattern,
  clauseLabel: GraphNodeLabel | string
): string {
  const variable = node.variable;
  if (!variable) return "";
  const label =
    clauseLabel ||
    (node.labels && node.labels.length ? node.labels.filter(Boolean)[0] : "");
  let s = `MATCH (${variable}`;
  if (label) s += `:${label}`;
  if (isExistingGraphNode(node)) {
    const id = node.id_binding?.value;
    if (!id) {
      // A SCHEMA endpoint named by its type is one node. Matching it by
      // attributive_label lets a relationship attach without the caller minting
      // or looking up that node's graph id. An INSTANCE still needs an id:
      // matching every record of the type would link the wrong ones.
      if (String(clauseLabel) !== "SCHEMA") return "";
      const typeName = String(node.attributive_label || "").trim();
      if (!typeName) return "";
      const typeParam = exactParameterName(typeName);
      const labelExpr = typeParam ? `$${typeParam}` : formatLiteral(typeName);
      s += ` { attributive_label: ${labelExpr} }`;
      s += ")";
      return s;
    }
    // An exact "$name" id is a run-time parameter (target supplied when the
    // sequence runs): emit a bind parameter instead of a quoted literal.
    // The type goes with that parameter, so an id of a different record matches
    // nothing. A literal graph id is already one record; the builder may have
    // normalized its label after the node was stored, so the id stays the key.
    const paramName = exactParameterName(id);
    if (!paramName) {
      s += ` { id: ${formatLiteral(String(id))} }`;
    } else {
      const parts = [`id: $${paramName}`];
      const typeName = String(node.attributive_label || "").trim();
      const typeParam = exactParameterName(typeName);
      if (typeParam) parts.push(`attributive_label: $${typeParam}`);
      else if (typeName) parts.push(`attributive_label: ${formatLiteral(typeName)}`);
      s += ` { ${parts.join(", ")} }`;
    }
  } else {
    const propOpts = {
      clauseLabel,
      operation: "create",
      graphOnly: true,
      entityKind: "node" as const,
    };
    s += renderPropertyMap(nodePropertiesForCypher(node, propOpts));
  }
  s += ")";
  return s;
}

export function renderNode(node: NodePattern | null | undefined, opts: RenderNodeOpts = {}): string {
  if (!node) return "()";
  const options = opts || {};
  const variable = options.variable || node.variable;
  if (isEntityReference(node)) {
    return variable ? `(${variable})` : "()";
  }
  if (options.operation === "create" && isExistingGraphNode(node)) {
    return variable ? `(${variable})` : "()";
  }
  const label =
    options.label ||
    (node.labels && node.labels.length ? node.labels.filter(Boolean)[0] : "");
  const propOpts = {
    clauseLabel: options.clauseLabel,
    operation: options.operation,
    graphOnly:
      options.operation === "create" &&
      !!options.clauseLabel &&
      GRAPH_PAYLOAD_LABELS.includes(options.clauseLabel as (typeof GRAPH_PAYLOAD_LABELS)[number]),
  };
  let s = "(";
  if (options.variable) s += options.variable;
  if (label) s += `:${label}`;
  s += renderPropertyMap(nodePropertiesForCypher(node, propOpts));
  s += ")";
  return s;
}
