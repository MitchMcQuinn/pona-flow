/**
 * Intent arguments -> QueryObject.
 *
 * A QueryObject is a deeply nested structure (clause -> pattern -> path -> node ->
 * property -> schematic_properties) with interdependent fields. Asking a model to emit
 * one correctly in a single shot is the least reliable part of this whole surface, so
 * tools take small flat arguments instead and this module assembles the nesting. The raw
 * `query` escape hatch stays available for shapes the flat arguments cannot express.
 *
 * Everything here is pure: ids are minted by the caller and passed in, so the same
 * arguments always produce the same QueryObject and the result can be unit-tested
 * without a server.
 */

import { VECTOR_SEARCH_DEFAULT_K, VECTOR_SEARCH_MAX_K } from "@pona-flow/composer";
import { newMatchClause, newQuery, newSchematicProperties } from "./defaults.js";
import { ensureSchemaLabelProperties } from "./schemaRules.js";
import { isLoopType, normalizeLoopConfig } from "./loopRules.js";
import { normalizeAlias, normalizeAttributiveLabel, normalizeSchemaPropertyKey } from "./normalizeField.js";
import { extractExactParameterRef } from "./parameterRefs.js";
import { isUnevaluatedTransitionType, unevaluatedTransitionMessage } from "./transitionGate.js";
import type {
  ConditionType,
  GraphNodeLabel,
  LiteralOrParameter,
  LoopCollectItem,
  LoopComparisonOperator,
  LoopConfig,
  Operation,
  Parameter,
  PropertyBinding,
  QueryObject,
  SchematicProperties,
  ValueType,
  WhereFilter,
} from "./types.js";

export interface SchemaPropertyIntent {
  key: string;
  value_type?: string;
  format?: string;
  is_required?: boolean;
  is_key?: boolean;
  is_label?: boolean;
  is_indexed?: boolean;
  /** Include this property's value in the record's vector-search embedding text. */
  is_embedded?: boolean;
  default_value?: string;
  options?: string[];
}

export interface InstancePropertyIntent {
  key: string;
  value: string;
}

export interface WhereIntent {
  property_key: string;
  operator?: string;
  value?: string;
}

export interface ReturnIntent {
  expression: string;
  alias?: string;
}

export interface UnwindIntent {
  /** Column name each stacked value is bound as. */
  alias: string;
  /** In-scope Cypher expressions to stack, e.g. ["SUBJECT.id", "OBJECT.id"]. At least two. */
  expressions: string[];
}

export interface ParameterIntent {
  name: string;
  value_type?: string;
  value?: string;
  is_required?: boolean;
}

export interface StepHttpIntent {
  endpoint: string;
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: Record<string, unknown>;
  headers?: Record<string, unknown>;
  response_parameters?: Array<{ property_path: string; parameter: string; default_value?: string }>;
  timeout_seconds?: number | string;
  max_attempts?: number;
  backoff_seconds?: number | string;
}

export interface StepWaitIntent {
  mode: "duration" | "until" | "event";
  duration_seconds?: number | string;
  until?: string;
  event_id?: string;
}

export interface StepJoinIntent {
  /** Join STEPs have no fields; incoming POINTS_TO edges are the arms. */
}

export interface StepOperationStatementIntent {
  x: string | number | boolean;
  operator:
    | "="
    | "<>"
    | "<"
    | "<="
    | ">"
    | ">="
    | "CONTAINS"
    | "STARTS WITH"
    | "ENDS WITH"
    | "EXISTS"
    | "IS EMPTY"
    | "REGEX";
  y?: string | number | boolean;
}

export interface StepOperationIntent {
  name: string;
  collision?: "overwrite" | "skip" | "append" | "sequence";
  group_junction?: "AND" | "OR";
  groups: Array<{
    statement_junction?: "AND" | "OR";
    statements: StepOperationStatementIntent[];
  }>;
  assignments?: Array<{
    when: "true" | "false" | "always";
    type: "boolean" | "string" | "number";
    key: string;
    value: string | number | boolean;
    collision?: "overwrite" | "skip" | "append" | "sequence" | "add" | "subtract";
  }>;
}

export interface StepChanceIntent {
  mode: "dice" | "percent";
  name: string;
  collision?: "overwrite" | "skip" | "append" | "sequence";
  count?: number | string;
  sides?: number | string;
  percent?: number | string;
}

function callPolicyFromStep(step: {
  timeout_seconds?: number | string;
  max_attempts?: number;
  backoff_seconds?: number | string;
}): {
  timeout_seconds?: number | string;
  max_attempts?: number;
  backoff_seconds?: number | string;
} {
  const out: {
    timeout_seconds?: number | string;
    max_attempts?: number;
    backoff_seconds?: number | string;
  } = {};
  if (step.timeout_seconds !== undefined) out.timeout_seconds = step.timeout_seconds;
  if (step.max_attempts !== undefined) out.max_attempts = step.max_attempts;
  if (step.backoff_seconds !== undefined) out.backoff_seconds = step.backoff_seconds;
  return out;
}

export interface HopPropertyIntent {
  key: string;
  /**
   * INSTANCE link or read: a literal or exactly ``$name``.
   * SCHEMA create: omit it. ``value_type`` is the contract stored on the type.
   */
  value?: string;
  value_type?: string;
  is_required?: boolean;
  is_key?: boolean;
  is_indexed?: boolean;
}

export interface HopIntent {
  relationship_label: string;
  target_label: string;
  /** existing matches a node already in the graph. new mints one. */
  target_source?: "new" | "existing";
  /**
   * Graph id of an existing target, or exactly ``$name``.
   * Required when the target is an existing INSTANCE. A SCHEMA target may omit it
   * and is matched by ``target_label``.
   */
  target_id?: string;
  instance_properties?: InstancePropertyIntent[];
  /**
   * Properties of the relationship. SCHEMA create: the type's contract (quantity
   * as integer). INSTANCE create: values written onto the edge. Read: filters.
   */
  properties?: HopPropertyIntent[];
  /** READ: shortest traversal of this relationship. With max_hops, a variable-length path. */
  min_hops?: number;
  /** READ: longest traversal of this relationship. */
  max_hops?: number;
}

export interface OperationIntent {
  name: string;
  operation: Operation;
  node_label: GraphNodeLabel;
  attributive_label?: string;
  /**
   * create only. existing matches the anchor instead of minting it, which is how a
   * link attaches a POINTS_TO edge between two schemas that are already saved.
   */
  anchor_source?: "new" | "existing";
  /**
   * Graph id of an existing anchor, or exactly ``$name``.
   * Required when the anchor is an existing INSTANCE. A SCHEMA anchor may omit it
   * and is matched by ``attributive_label``. On a read it filters the anchor's id.
   */
  anchor_id?: string;
  /** Same-kind hops after the anchor: a relationship, then the target node. */
  hops?: HopIntent[];
  schema_properties?: SchemaPropertyIntent[];
  /** SCHEMA-level: embed this type's INSTANCE records for vector search. */
  is_vectorized?: boolean;
  instance_properties?: InstancePropertyIntent[];
  http_step?: StepHttpIntent;
  wait_step?: StepWaitIntent;
  join_step?: StepJoinIntent;
  operation_step?: StepOperationIntent;
  chance_step?: StepChanceIntent;
  where?: WhereIntent[];
  return_items?: ReturnIntent[];
  /**
   * READ: stack several MATCH-scoped expressions into rows under one alias
   * (`UNWIND [a, b] AS alias`). MATCH node aliases stay unique. Feeds for_each.
   */
  unwind?: UnwindIntent;
  set_expressions?: string[];
  delete_targets?: string[];
  parameters?: ParameterIntent[];
  limit?: number;
  /**
   * READ INSTANCE semantic search. Replaces the MATCH with a Neo4j vector-index CALL;
   * the engine embeds the text at run time. Requires the SCHEMA to be is_vectorized.
   * text and k each accept exactly ``$name`` to be populated by a sequence instead.
   */
  vector_search?: {
    enabled?: boolean;
    text?: string;
    k?: number | string;
    all_labels?: boolean;
  };
}

/** Ids minted server-side and injected so this module stays pure. */
export interface MintedIds {
  queryId: string;
  /** Graph ids for each created entity, consumed in path order. */
  entityIds: string[];
}

const VALUE_TYPES = new Set([
  "string",
  "number",
  "integer",
  "boolean",
  "array",
  "UID",
  "radio",
  "checkbox",
  "attributive label",
]);

function valueType(raw: string | undefined, fallback: ValueType = "string"): ValueType {
  const v = (raw || "").trim();
  return (VALUE_TYPES.has(v) ? v : fallback) as ValueType;
}

/**
 * The flat tools have one node and no place to name it. Models write that node as `n`,
 * and the tool schema's example writes it as `n1` (`n1.name`). The MATCH variable comes
 * from the schema label (`area`, `entity`), so either default has to be rewritten onto
 * that variable or the run fails with "Variable `n1` not defined".
 *
 * A hop's target is `n2`, then `n3`, and so on. Those names are rewritten onto the
 * target variables only when the package actually has that hop. A flat read has no
 * hops, so `n2` stays `n2`.
 *
 * Higher numbers are replaced before `n1`, and `n1` before `n`, so the digit stays
 * attached and is not read as a shorter name. A longer identifier (`n12`,
 * `toInteger`, `coalesce`) is an explicit name and stays put.
 */
export function rewriteDefaultNodeAlias(
  expression: string,
  variable: string,
  hopVariables: string[] = []
): string {
  if (!expression || !variable) return expression;
  let rewritten = expression;
  for (let index = hopVariables.length - 1; index >= 0; index -= 1) {
    rewritten = replaceWholeIdentifier(rewritten, `n${index + 2}`, hopVariables[index]);
  }
  rewritten = replaceWholeIdentifier(rewritten, "n1", variable);
  return replaceWholeIdentifier(rewritten, "n", variable);
}

function replaceWholeIdentifier(expression: string, name: string, variable: string): string {
  if (name === variable) return expression;
  return expression.replace(
    new RegExp(`(?<![A-Za-z0-9_])${name}(?![A-Za-z0-9_])`, "g"),
    () => variable
  );
}

/** Column titles become Cypher aliases: "Living Boobas" → Living_Boobas. Collisions gain a suffix. */
export function returnItemAliases(
  items: Array<{ expression: string; alias?: string }>
): Array<{ expression: string; alias?: string }> {
  const used = new Set<string>();
  return items.map((item) => {
    let alias = normalizeAlias(item.alias || "")
      .replace(/_+/g, "_")
      .replace(/^_+|_+$/g, "");
    if (!alias) return { expression: item.expression };
    if (used.has(alias)) {
      let suffix = 2;
      while (used.has(`${alias}_${suffix}`)) suffix += 1;
      alias = `${alias}_${suffix}`;
    }
    used.add(alias);
    return { expression: item.expression, alias };
  });
}

/** Cypher-safe variable derived from an attributive_label (mirrors the builder default). */
export function aliasFor(attributiveLabel: string, fallback: string): string {
  const cleaned = (attributiveLabel || "").trim().replace(/[^A-Za-z0-9_]/g, "_");
  if (!cleaned) return fallback;
  return /^[A-Za-z_]/.test(cleaned) ? cleaned : `n${cleaned}`;
}

function schematicFrom(prop: SchemaPropertyIntent): SchematicProperties {
  return {
    ...newSchematicProperties(),
    value_type: valueType(prop.value_type),
    format: prop.format || "any",
    is_required: Boolean(prop.is_required),
    is_key: Boolean(prop.is_key),
    is_label: Boolean(prop.is_label),
    is_indexed: Boolean(prop.is_indexed),
    is_embedded: Boolean(prop.is_embedded),
    ...(prop.options?.length ? { options: prop.options } : {}),
  };
}

function schemaProperties(intent: OperationIntent): PropertyBinding[] {
  return ensureSchemaLabelProperties(
    (intent.schema_properties || []).map((prop) => ({
      key: normalizeSchemaPropertyKey(prop.key),
      value: prop.default_value ?? "",
      schematic_properties: schematicFrom(prop),
    }))
  );
}

function instanceProperties(intent: OperationIntent): PropertyBinding[] {
  return (intent.instance_properties || []).map((prop) => ({
    key: normalizeSchemaPropertyKey(prop.key),
    value: prop.value ?? "",
  }));
}

function parameters(intent: OperationIntent): Parameter[] {
  return (intent.parameters || []).map((param) => ({
    name: param.name.trim(),
    data_type: "string",
    value: param.value ?? "",
    is_required: Boolean(param.is_required),
    schematic_properties: {
      ...newSchematicProperties(),
      value_type: valueType(param.value_type),
      is_required: Boolean(param.is_required),
    },
  }));
}

function whereGroup(intent: OperationIntent): { operator: "AND"; items: WhereFilter[] } | undefined {
  const filters = (intent.where || [])
    .filter((f) => (f.property_key || "").trim())
    .map(
      (f): WhereFilter => ({
        property_key: f.property_key.trim(),
        operator: (f.operator || "=") as WhereFilter["operator"],
        value: f.value ?? "",
      })
    );
  const anchorId = (intent.anchor_id || "").trim();
  if (anchorId && intent.operation !== "create" && !filters.some((filter) => filter.property_key === "id")) {
    filters.unshift({ property_key: "id", operator: "=", value: anchorId });
  }
  return filters.length ? { operator: "AND", items: filters } : undefined;
}

/** A SCHEMA hop back onto the anchor's own type is one node with a self-loop, not a second type. */
function isSchemaSelfHop(intent: OperationIntent, hop: HopIntent): boolean {
  if (intent.node_label !== "SCHEMA") return false;
  const anchor = normalizeAttributiveLabel(intent.attributive_label || "");
  const target = normalizeAttributiveLabel(hop.target_label);
  return Boolean(anchor) && anchor === target;
}

function hopProperties(hop: HopIntent, kind: "schema" | "value"): PropertyBinding[] {
  return (hop.properties || [])
    .filter((prop) => (prop.key || "").trim())
    .map((prop) => {
      const key = normalizeSchemaPropertyKey(prop.key);
      if (kind === "schema") {
        return {
          key,
          value: prop.value ?? "",
          schematic_properties: schematicFrom(prop),
        };
      }
      return {
        key,
        value: prop.value ?? "",
        ...(prop.value_type
          ? {
              schematic_properties: {
                ...newSchematicProperties(),
                value_type: valueType(prop.value_type),
                is_required: Boolean(prop.is_required),
              },
            }
          : {}),
      };
    });
}

function hopLength(hop: HopIntent): { min?: number; max?: number } | undefined {
  if (hop.min_hops == null && hop.max_hops == null) return undefined;
  if (
    hop.min_hops != null &&
    hop.max_hops != null &&
    hop.min_hops > hop.max_hops
  ) {
    throw new Error("min_hops cannot be greater than max_hops.");
  }
  return {
    ...(hop.min_hops != null ? { min: hop.min_hops } : {}),
    ...(hop.max_hops != null ? { max: hop.max_hops } : {}),
  };
}

/** Vector-search k: a count clamped into range, or a $name a sequence supplies. */
function vectorSearchK(raw: number | string | undefined): LiteralOrParameter {
  if (typeof raw === "string") {
    const name = extractExactParameterRef(raw);
    if (name) return { parameter: name };
  }
  const n = Math.floor(Number(raw));
  if (!Number.isFinite(n) || n <= 0) return { value: VECTOR_SEARCH_DEFAULT_K };
  return { value: Math.min(n, VECTOR_SEARCH_MAX_K) };
}

/**
 * Assemble the QueryObject an operation tool describes.
 *
 * A create query mints a graph id for its primary node; read/update/delete match an
 * existing node by attributive_label instead. STEP and SCHEMA carry their configuration
 * in the per-space entities mirror, which is why their create path needs a concrete id.
 */
export function buildOperationQuery(intent: OperationIntent, ids: MintedIds): QueryObject {
  const query = newQuery(intent.operation);
  query.id = ids.queryId;
  query.name = intent.name.trim();
  query.parameters = parameters(intent);

  const clause = newMatchClause(intent.node_label);
  // Labels and property keys are lowercase. Normalizing rather than rejecting mirrors the
  // builder, which rewrites these fields as the author types, and spares the agent a
  // round-trip over a naming convention it has no way to know in advance.
  const attributiveLabel = normalizeAttributiveLabel(intent.attributive_label || "");
  const variable = aliasFor(attributiveLabel, "n1");
  const element = clause.patterns[0].path[0];
  if (element.kind !== "node") throw new Error("unreachable: new pattern starts with a node");

  element.node = {
    ...element.node,
    variable,
    attributive_label: attributiveLabel,
    properties: [],
  };

  let nextEntity = 0;
  const takeId = (): string => {
    const id = ids.entityIds[nextEntity] ?? "";
    nextEntity += 1;
    return id;
  };

  if (intent.operation === "create") {
    const stepKinds = [
      intent.http_step ? "http_step" : "",
      intent.wait_step ? "wait_step" : "",
      intent.join_step ? "join_step" : "",
      intent.operation_step ? "operation_step" : "",
      intent.chance_step ? "chance_step" : "",
    ].filter(Boolean);
    if (stepKinds.length > 1) {
      throw new Error(`${stepKinds.join(", ")} are mutually exclusive.`);
    }
    const anchorExisting = intent.anchor_source === "existing";
    const anchorId = (intent.anchor_id || "").trim();
    element.node.node_source = anchorExisting ? "existing" : "new";
    if (!anchorExisting) {
      element.node.id_binding = { key: "id", value: takeId() };
    } else if (anchorId) {
      element.node.id_binding = { key: "id", value: anchorId };
    }
    if (anchorExisting) {
      // The anchor is already saved. Hops below create the edge.
    } else if (intent.node_label === "SCHEMA") {
      element.node.properties = schemaProperties(intent);
      if (intent.is_vectorized) element.node.is_vectorized = true;
    } else if (intent.node_label === "INSTANCE") {
      element.node.properties = instanceProperties(intent);
    } else if (intent.http_step) {
      element.node.sequencial_properties = {
        step_type: "http",
        endpoint: intent.http_step.endpoint,
        method: intent.http_step.method ?? "POST",
        headers: intent.http_step.headers ?? {},
        body: intent.http_step.body ?? {},
        response_parameters: intent.http_step.response_parameters ?? [],
        ...callPolicyFromStep(intent.http_step),
      };
    } else if (intent.wait_step) {
      const mode = intent.wait_step.mode;
      element.node.sequencial_properties = {
        step_type: "wait",
        wait_mode: mode,
        ...(mode === "until"
          ? { wait_until: intent.wait_step.until ?? "" }
          : mode === "event"
            ? { wait_event_id: intent.wait_step.event_id ?? "" }
            : { wait_duration_seconds: intent.wait_step.duration_seconds ?? 0 }),
      };
    } else if (intent.join_step) {
      element.node.sequencial_properties = { step_type: "join" };
    } else if (intent.operation_step) {
      const spec = intent.operation_step;
      element.node.sequencial_properties = {
        step_type: "operation",
        operation_evaluation: {
          name: spec.name.trim(),
          collision: spec.collision ?? "overwrite",
          group_junction: spec.group_junction ?? "AND",
          groups: spec.groups.map((group) => ({
            statement_junction: group.statement_junction ?? "AND",
            statements: group.statements.map((statement) => ({
              x: statement.x,
              operator: statement.operator,
              ...(statement.operator === "EXISTS" || statement.operator === "IS EMPTY"
                ? {}
                : { y: statement.y ?? "" }),
            })),
          })),
        },
        operation_assignments: spec.assignments ?? [],
      };
    } else if (intent.chance_step) {
      const spec = intent.chance_step;
      const mode = spec.mode === "dice" ? "dice" : "percent";
      element.node.sequencial_properties = {
        step_type: "chance",
        chance_mode: mode,
        chance_name: spec.name.trim(),
        chance_collision: spec.collision ?? "overwrite",
        ...(mode === "dice"
          ? { chance_count: spec.count ?? 1, chance_sides: spec.sides ?? 20 }
          : { chance_percent: spec.percent ?? 30 }),
      };
    }
  } else {
    const where = whereGroup(intent);
    if (where) {
      element.node.where = where;
      element.node.where_enabled = true;
    }
  }

  if ((intent.hops || []).length && intent.vector_search?.enabled === true) {
    throw new Error(
      "hops are not combined with vector search. Search names a record, then a later step walks."
    );
  }

  const path = clause.patterns[0].path;
  const hopVariables: string[] = [];
  (intent.hops || []).forEach((hop, index) => {
    const relLabel = normalizeAttributiveLabel(hop.relationship_label);
    const targetLabel = normalizeAttributiveLabel(hop.target_label);
    const targetSource = hop.target_source === "new" ? "new" : "existing";
    const creating = intent.operation === "create";
    const length = hopLength(hop);
    if (length && intent.operation !== "read") {
      throw new Error("min_hops and max_hops are only for a read.");
    }
    const self = creating && isSchemaSelfHop(intent, hop);
    const targetId = (hop.target_id || "").trim();
    path.push({
      kind: "relationship",
      relationship: {
        variable: aliasFor(relLabel, `r${index + 1}`),
        alias_mode: "define",
        type: "POINTS_TO",
        attributive_label: relLabel,
        condition_type: "null",
        properties: hopProperties(hop, creating && intent.node_label === "SCHEMA" ? "schema" : "value"),
        ...(length ? { length } : {}),
        ...(creating
          ? { id_binding: { key: "id", value: takeId() }, node_source: "new" as const }
          : { node_source: "existing" as const }),
      },
    });
    if (self) {
      path.push({
        kind: "node",
        node: {
          variable,
          alias_mode: "reference",
          alias_ref: variable,
          attributive_label: targetLabel,
          properties: [],
        },
      });
      return;
    }
    const targetVariable = aliasFor(`${targetLabel}_${index + 2}`, `n${index + 2}`);
    hopVariables.push(targetVariable);
    path.push({
      kind: "node",
      node: {
        variable: targetVariable,
        alias_mode: "define",
        node_source: creating ? targetSource : "existing",
        attributive_label: targetLabel,
        properties:
          creating && targetSource === "new" && intent.node_label === "INSTANCE"
            ? instanceProperties({ ...intent, instance_properties: hop.instance_properties })
            : [],
        ...(creating && targetSource === "new"
          ? { id_binding: { key: "id", value: takeId() } }
          : {}),
        ...(creating && targetSource !== "new" && targetId
          ? { id_binding: { key: "id", value: targetId } }
          : {}),
        ...(!creating && targetId
          ? {
              where_enabled: true,
              where: {
                operator: "AND" as const,
                items: [{ property_key: "id", operator: "=" as const, value: targetId }],
              },
            }
          : {}),
      },
    });
  });

  query.match = [clause];

  if (intent.operation === "read") {
    query.return = {
      distinct: false,
      items: returnItemAliases(intent.return_items || []).map((item) => ({
        expression: rewriteDefaultNodeAlias(item.expression, variable, hopVariables),
        ...(item.alias ? { alias: item.alias } : {}),
      })),
    };
    if (typeof intent.limit === "number") query.limit = { value: intent.limit };
    const unwindExpressions = (intent.unwind?.expressions || [])
      .map((expression) => rewriteDefaultNodeAlias(String(expression || "").trim(), variable, hopVariables))
      .filter(Boolean);
    const unwindAlias = normalizeAlias(intent.unwind?.alias || "");
    if (unwindAlias && unwindExpressions.length >= 2) {
      query.unwind = {
        alias: unwindAlias,
        items: unwindExpressions.map((expression) => ({ expression })),
      };
    }
    // Vector search owns ordering and k, so it is not combined with limit/return items.
    if (intent.vector_search?.enabled) {
      query.vector_search = {
        enabled: true,
        text: intent.vector_search.text ?? "",
        k: vectorSearchK(intent.vector_search.k),
        all_labels: intent.vector_search.all_labels === true,
      };
    }
  }
  if (intent.operation === "update") {
    query.set = (intent.set_expressions || []).map((expression) => ({
      expression: rewriteDefaultNodeAlias(expression, variable, hopVariables),
    }));
  }
  if (intent.operation === "delete") {
    query.delete = {
      detach: true,
      targets: (intent.delete_targets?.length ? intent.delete_targets : [variable]).map((target) =>
        rewriteDefaultNodeAlias(target.trim(), variable, hopVariables)
      ),
    };
  }

  return query;
}

/** Number of graph ids `buildOperationQuery` will consume for these arguments. */
export function mintedIdCount(intent: OperationIntent): number {
  if (intent.operation !== "create") return 0;
  let count = intent.anchor_source === "existing" ? 0 : 1;
  for (const hop of intent.hops || []) {
    count += 1;
    if (hop.target_source === "new" && !isSchemaSelfHop(intent, hop)) count += 1;
  }
  return count;
}

export interface StepTransitionIntent {
  from: { id: string; attributive_label: string };
  to: { id: string; attributive_label: string };
  relationship_label: string;
  condition?: string;
  condition_type?: ConditionType;
  condition_expected?: boolean;
}

/**
 * A `(from:STEP)-[:POINTS_TO]->(to:STEP)` edge between two STEP nodes that already exist.
 *
 * Marking the endpoints `node_source: "existing"` makes the composer emit a MATCH on each
 * one by graph id before the MERGE, so the edge attaches to the real nodes instead of
 * creating empty duplicates.
 */
export function buildStepTransitionQuery(
  intent: StepTransitionIntent,
  ids: MintedIds
): QueryObject {
  if (isUnevaluatedTransitionType(intent.condition_type)) {
    throw new Error(unevaluatedTransitionMessage(String(intent.condition_type)));
  }
  const query = newQuery("create");
  query.id = ids.queryId;
  query.name = `${intent.from.attributive_label} -> ${intent.to.attributive_label}`;
  query.parameters = [];

  const fromVar = aliasFor(intent.from.attributive_label, "a1");
  const toVar = aliasFor(intent.to.attributive_label, "b1");
  const relLabel = normalizeAttributiveLabel(intent.relationship_label);

  query.match = [
    {
      label: "STEP",
      optional: false,
      patterns: [
        {
          path: [
            {
              kind: "node",
              node: {
                variable: fromVar,
                alias_mode: "define",
                node_source: "existing",
                attributive_label: intent.from.attributive_label,
                id_binding: { key: "id", value: intent.from.id },
                properties: [],
              },
            },
            {
              kind: "relationship",
              relationship: {
                variable: aliasFor(relLabel, "rel1"),
                alias_mode: "define",
                type: "POINTS_TO",
                attributive_label: relLabel,
                id_binding: { key: "id", value: ids.entityIds[0] ?? "" },
                condition: intent.condition,
                condition_type: intent.condition_type ?? "null",
                ...(intent.condition_expected !== undefined
                  ? { condition_expected: intent.condition_expected }
                  : {}),
                properties: [],
              },
            },
            {
              kind: "node",
              node: {
                variable: toVar,
                alias_mode: "define",
                node_source: "existing",
                attributive_label: intent.to.attributive_label,
                id_binding: { key: "id", value: intent.to.id },
                properties: [],
              },
            },
          ],
        },
      ],
    },
  ];

  return query;
}

export interface SequenceIntent {
  id: string;
  entry_step: string;
  /**
   * Whether the sequence runs only its entry STEP or the whole POINTS_TO chain below it.
   *
   * The executor decides this by looking for a relationship pattern in the saved Cypher:
   * `MATCH (s:STEP { attributive_label: 'X' }) RETURN *` scopes the run to one step, while
   * `MATCH path = (:STEP { attributive_label: 'X' })-[*]->(downstream)` pulls in everything
   * downstream. STEP nodes are shared between sequences, so this is not cosmetic — a
   * single-step sequence must not inherit a longer sequence's chain.
   */
  traversal?: "single" | "downstream";
}

/** Flat loop arguments as an MCP tool receives them (see {@link buildLoopConfig}). */
export interface LoopIntent {
  type?: string;
  count?: number;
  condition?: { parameter?: string; operator?: string; value?: string };
  source?: string;
  max_iterations?: number;
  delay_seconds?: number;
  collect?: Array<{ from?: string; as?: string; reduce?: string }>;
}

/**
 * Loop arguments -> LoopConfig.
 *
 * Kept separate from {@link buildSequenceQuery} because a loop is not part of the read
 * query: the cycle lives in POINTS_TO edges, and the rule that ends it is saved on the
 * catalog row (`loop_config`). So this feeds `SequenceInput`, not the QueryObject.
 *
 * Returns undefined for a plain DAG, which is what leaves the row's column empty and the
 * executor on its single-pass walk.
 */
export function buildLoopConfig(intent: LoopIntent | undefined): LoopConfig | undefined {
  const type = (intent?.type || "dag").trim();
  if (!isLoopType(type) || type === "dag") return undefined;
  const loop: LoopConfig = { type };
  if (typeof intent?.max_iterations === "number") loop.max_iterations = intent.max_iterations;
  if (typeof intent?.delay_seconds === "number") loop.delay_seconds = intent.delay_seconds;
  if (type === "for") {
    loop.count = typeof intent?.count === "number" ? intent.count : 0;
  } else if (type === "for_while") {
    loop.condition = {
      parameter: (intent?.condition?.parameter || "").trim(),
      operator: (intent?.condition?.operator || "=") as LoopComparisonOperator,
      value: intent?.condition?.value ?? ""
    };
  } else if (type === "for_each") {
    loop.source = (intent?.source || "").trim();
  }
  if (Array.isArray(intent?.collect) && intent.collect.length > 0) {
    loop.collect = intent.collect.map((row) => {
      const item: LoopCollectItem = {
        from: (row.from || "").trim(),
        as: (row.as || "").trim(),
      };
      if (row.reduce === "count" || row.reduce === "list") item.reduce = row.reduce;
      return item;
    });
  }
  return normalizeLoopConfig(loop);
}

/**
 * The read query behind a sequence: match the entry STEP node by attributive_label and
 * return the subgraph the executor walks.
 */
export function buildSequenceQuery(intent: SequenceIntent): QueryObject {
  const entryStepLabel = intent.entry_step.trim();
  const query = newQuery("read");
  query.id = intent.id;
  query.name = entryStepLabel;
  query.parameters = [];

  const clause = newMatchClause("STEP");
  const element = clause.patterns[0].path[0];
  if (element.kind !== "node") throw new Error("unreachable: new pattern starts with a node");
  element.node = {
    ...element.node,
    variable: aliasFor(entryStepLabel, "s1"),
    attributive_label: entryStepLabel,
    properties: [],
  };
  query.match = [clause];
  query.return = { distinct: false, items: [] };
  if (intent.traversal !== "single") query.read_traversal = "downstream";
  return query;
}
