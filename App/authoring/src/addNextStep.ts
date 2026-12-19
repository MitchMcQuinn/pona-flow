/**
 * Add a following STEP onto an existing sequence without publishing that STEP as
 * its own sequence. Create-sequence defaults to walking those following steps.
 */

import { composer } from "@pona-flow/composer";
import { connector, type GraphNodeRow, type QueryPackageRow } from "@pona-flow/connector";
import { DEFAULT_STEP_RELATIONSHIP_LABEL } from "./attributiveLabels.js";
import {
  downstreamSequenceBuilderConfig,
  isHydratableBuilderConfig
} from "./builderConfig.js";
import {
  newNodePattern,
  newQuery,
  newRelationshipPattern
} from "./defaults.js";
import { normalizeLoopConfig } from "./loopRules.js";
import { normalizeForCompose } from "./normalize.js";
import { cypherStatementsForExecution, type QueriesCatalogPayload } from "./packages.js";
import { sequenceStepLabels } from "./sequenceCypher.js";
import type { LoopConfig, QueryObject } from "./types.js";

const OPEN_TRAVERSAL_RE = /-\s*\[[^\]]*\*/;

function statementsOf(cypher: unknown): string[] {
  if (typeof cypher === "string") return cypher.trim() ? [cypher] : [];
  if (!Array.isArray(cypher)) return [];
  return cypher.map((stmt) => String(stmt ?? ""));
}

function queryOf(config: unknown): QueryObject | null {
  if (!isHydratableBuilderConfig(config)) return null;
  return config.query;
}

/** True when the saved sequence already walks the STEPs that follow its entry. */
export function sequenceWalksOpenDownstream(
  pkg: Pick<QueryPackageRow, "cypher" | "builder_config">
): boolean {
  const query = queryOf(pkg.builder_config);
  const mode = String(query?.read_traversal || "").trim();
  if (mode === "downstream" || mode === "network") return true;
  return statementsOf(pkg.cypher).some((stmt) => OPEN_TRAVERSAL_RE.test(stmt));
}

/** Read query that matches one entry STEP and every STEP that follows it. */
export function downstreamSequenceQuery(sequenceId: string, entryLabel: string): QueryObject {
  return downstreamSequenceBuilderConfig(sequenceId, entryLabel).query;
}

export function composeDownstreamSequenceCypher(entryLabel: string): string[] {
  const composed = composer.composeQuery(downstreamSequenceQuery("seq", entryLabel));
  return cypherStatementsForExecution(composed.cypher);
}

function entryLabelOf(pkg: Pick<QueryPackageRow, "cypher" | "builder_config" | "name">): string {
  const query = queryOf(pkg.builder_config);
  const element = query?.match?.[0]?.patterns?.[0]?.path?.[0];
  if (element && element.kind === "node") {
    const label = String(element.node.attributive_label || "").trim();
    if (label) return label;
  }
  return sequenceStepLabels(pkg.cypher)[0] || String(pkg.name || "").trim();
}

function pathHasNamedHop(query: QueryObject | null): boolean {
  if (!query) return false;
  const mode = String(query.read_traversal || "").trim();
  if (mode === "downstream" || mode === "network") return false;
  for (const clause of query.match ?? []) {
    for (const pattern of clause.patterns ?? []) {
      for (const element of pattern.path ?? []) {
        if (element.kind === "relationship") return true;
      }
    }
  }
  return false;
}

function nodeLabel(element: { kind: string; node?: { attributive_label?: string; alias_mode?: string; alias_ref?: string } }): string {
  if (element.kind !== "node" || !element.node) return "";
  return String(element.node.attributive_label || "").trim();
}

/**
 * Append ``fromLabel -NEXT-> newStepLabel`` when ``fromLabel`` is a path tail.
 * Returns null when the from-step is missing or is not a tail (caller opens the walk).
 */
export function appendFollowingStepToPathQuery(
  query: QueryObject,
  fromLabel: string,
  newStepLabel: string
): QueryObject | null {
  const from = fromLabel.trim();
  const next = newStepLabel.trim();
  if (!from || !next) return null;
  let appended = false;
  const match = (query.match ?? []).map((clause) => ({
    ...clause,
    patterns: (clause.patterns ?? []).map((pattern) => {
      const path = pattern.path ?? [];
      const last = path[path.length - 1];
      if (!last || last.kind !== "node" || nodeLabel(last) !== from) return pattern;
      appended = true;
      const rel = newRelationshipPattern();
      rel.attributive_label = DEFAULT_STEP_RELATIONSHIP_LABEL;
      const node = newNodePattern();
      node.attributive_label = next;
      node.node_source = "existing";
      return {
        ...pattern,
        path: [
          ...path,
          { kind: "relationship" as const, relationship: rel },
          { kind: "node" as const, node }
        ]
      };
    })
  }));
  if (!appended) return null;
  return { ...query, match };
}

/**
 * Create-STEP query that matches an existing STEP and writes one new following STEP.
 * The new node is left unnamed so the builder can collect its label and step type.
 */
export function buildAddNextStepQuery(opts: {
  from: Pick<GraphNodeRow, "id" | "attributive_label" | "sequencial_properties">;
  relationshipId: string;
}): QueryObject {
  const query = newQuery("create");
  const clause = query.match[0];
  if (clause) clause.label = "STEP";
  const start = clause?.patterns[0]?.path[0];
  if (start && start.kind === "node") {
    start.node = {
      ...start.node,
      attributive_label: opts.from.attributive_label.trim(),
      node_source: "existing",
      id_binding: { key: "id", value: opts.from.id },
      variable: opts.from.id,
      alias_locked: true,
      sequencial_properties: opts.from.sequencial_properties ?? {},
      properties: []
    };
  }
  const rel = newRelationshipPattern();
  const relationshipId = opts.relationshipId.trim();
  rel.attributive_label = DEFAULT_STEP_RELATIONSHIP_LABEL;
  rel.node_source = "new";
  if (relationshipId) {
    rel.id_binding = { key: "id", value: relationshipId };
    rel.variable = relationshipId;
  }
  const created = newNodePattern();
  created.sequencial_properties = { body: {} };
  if (clause?.patterns[0]) {
    clause.patterns[0].path = [
      clause.patterns[0].path[0],
      { kind: "relationship", relationship: rel },
      { kind: "node", node: created }
    ];
  }
  return query;
}

function loopConfigOf(raw: unknown): LoopConfig | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  return normalizeLoopConfig(raw as LoopConfig);
}

async function saveRewrittenSequence(
  spaceId: string,
  pkg: QueryPackageRow,
  query: QueryObject
): Promise<void> {
  const composed = composer.composeQuery(normalizeForCompose(query));
  const payload: QueriesCatalogPayload = {
    id: pkg.id,
    name: pkg.name,
    kind: "sequence",
    operation: "read",
    runtime_enabled: true,
    author_selectable: true,
    triggerable: true,
    group_title: pkg.group_title?.trim() || undefined,
    space_id: spaceId,
    cypher: cypherStatementsForExecution(composed.cypher),
    sqlite: [],
    parameters: Array.isArray(pkg.parameters) ? pkg.parameters : [],
    description: pkg.description?.trim() || undefined,
    builder_config: {
      version: 1,
      query,
      runtimeEnabled: true,
      matchPositions: {}
    },
    loop_config: loopConfigOf(pkg.loop_config)
  };
  await connector.upsertQuery(payload);
}

/**
 * After a following STEP is linked, make sure the parent sequence's saved walk
 * includes it. An open downstream walk already does. A one-step wrap is rewritten
 * to that walk. A named path is extended when the from-step is a tail; otherwise
 * the sequence is opened so the new branch is included.
 */
export async function includeFollowingStepsInSequence(
  spaceId: string,
  sequenceId: string,
  opts: { fromLabel?: string; newStepLabel?: string } = {}
): Promise<void> {
  const sid = spaceId.trim();
  const qid = sequenceId.trim();
  if (!sid || !qid) {
    throw new Error("Select a space and a sequence before adding a following step.");
  }
  const pkg = await connector.fetchQueryPackage(qid, sid);
  if (sequenceWalksOpenDownstream(pkg)) return;

  const query = queryOf(pkg.builder_config);
  const fromLabel = (opts.fromLabel || "").trim();
  const newStepLabel = (opts.newStepLabel || "").trim();
  if (pathHasNamedHop(query) && query && fromLabel && newStepLabel) {
    const extended = appendFollowingStepToPathQuery(query, fromLabel, newStepLabel);
    if (extended) {
      await saveRewrittenSequence(sid, pkg, extended);
      return;
    }
  }

  const entry = entryLabelOf(pkg);
  if (!entry) {
    throw new Error("This sequence has no entry STEP, so the following step cannot be included.");
  }
  await saveRewrittenSequence(sid, pkg, downstreamSequenceQuery(qid, entry));
}
