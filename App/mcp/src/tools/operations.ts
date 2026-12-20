/**
 * Operation authoring tools.
 *
 * An "operation" is a saved catalog package (one read/create/update/delete against the
 * graph) that the engine wraps in a STEP node so it can be composed into a sequence.
 * Create-STEP is different: the designed STEP is materialized and (by default) published
 * as a one-step sequence that runs that step, not a factory that mints more STEPs.
 * Saving lives in @pona-flow/authoring and is shared with the React builder.
 */

import {
  adoptInstanceSchema,
  assertPreflightClear,
  collectCreateEntityIds,
  collectStepCreateAttributiveLabels,
  isSingleNewStepCreate,
  isStepCreateQuery,
  JOIN_NEEDS_INBOUND_STEPS,
  publishesAsRuntimeSequence,
  publishCreatedStepAsSequence,
  runCreate,
  saveQueryOperation,
  updateQueryOperation,
  type AuthoringContext,
  type BuilderConfig,
  type QueryObject,
} from "@pona-flow/authoring";
import { connector } from "@pona-flow/connector";
import type { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { z } from "zod";
import { resolveSpaceId, type McpConfig } from "../config.js";
import { buildOperationQuery, mintedIdCount, type OperationIntent } from "../intent.js";
import { guard } from "../result.js";

const responseParameterSchema = z.object({
  property_path: z.string().describe("Dot path into the response body, e.g. data.id."),
  parameter: z.string().describe("Parameter name the extracted value is bound to."),
  default_value: z.string().optional(),
});

const callPolicySchema = {
  timeout_seconds: z
    .union([z.number().min(1).max(300), z.string()])
    .optional()
    .describe(
      "Call timeout in seconds, or exactly $name. HTTP default 30. Range 1–300. A timeout is a failed retryable attempt."
    ),
  max_attempts: z
    .number()
    .int()
    .min(1)
    .max(20)
    .optional()
    .describe(
      "Tries including the first. Default 1 (no retry). After the last HTTP failure, ok=false and the walk continues so a POINTS_TO condition on ok can escalate."
    ),
  backoff_seconds: z
    .union([z.number().min(0), z.string()])
    .optional()
    .describe(
      "Pause between retries in seconds, or exactly $name. 0 retries immediately; >0 parks the run (retry_backoff) until the scheduler wakes it. Cap 30 days."
    ),
};

const intentSchema = {
  operation: z
    .enum(["read", "create", "update", "delete"])
    .describe("What the package does to the graph."),
  node_label: z
    .enum(["STEP", "SCHEMA", "INSTANCE"])
    .describe(
        "Primary node label. SCHEMA defines a property contract, INSTANCE is data satisfying " +
        "one, STEP is an executable unit (a custom endpoint, wait, or join)."
    ),
  attributive_label: z
    .string()
    .optional()
    .describe(
      "lowercase name of the primary node. Globally unique across STEP and SCHEMA — call " +
        "describe_space first. For INSTANCE it names the SCHEMA being instantiated."
    ),
  anchor_source: z
    .enum(["new", "existing"])
    .optional()
    .describe(
      "create only. existing matches the anchor instead of minting it. That is how a " +
        "relationship attaches to a type or a record that is already saved. Default new."
    ),
  anchor_id: z
    .string()
    .optional()
    .describe(
      "Graph id of an existing anchor, or exactly $name. Required when anchor_source is " +
        "existing and node_label is INSTANCE. A SCHEMA anchor may omit it and is matched " +
        "by attributive_label. On a read it filters the anchor's id."
    ),
  hops: z
    .array(
      z.object({
        relationship_label: z
          .string()
          .describe("lowercase name of the POINTS_TO edge, for example contains."),
        target_label: z
          .string()
          .describe(
            "Type this hop reaches. The same name as the anchor, on a SCHEMA create, " +
              "is a self-relationship: part contains part."
          ),
        target_source: z
          .enum(["new", "existing"])
          .optional()
          .describe("existing matches a saved node. new mints one. Default existing."),
        target_id: z
          .string()
          .optional()
          .describe(
            "Graph id of an existing target record, or exactly $name. Required for an " +
              "existing INSTANCE target. A SCHEMA target may omit it and is matched by target_label."
          ),
        properties: z
          .array(
            z.object({
              key: z.string(),
              value: z
                .string()
                .optional()
                .describe(
                  "INSTANCE link or read: a literal or exactly $name. SCHEMA create: omit it."
                ),
              value_type: z
                .enum([
                  "string",
                  "number",
                  "integer",
                  "boolean",
                  "array",
                  "UID",
                  "radio",
                  "checkbox",
                  "attributive label",
                ])
                .optional()
                .describe("SCHEMA create: the contract type, such as integer for quantity."),
              is_required: z.boolean().optional(),
            })
          )
          .optional()
          .describe(
            "Properties of the relationship. SCHEMA create stores them as the type's " +
              "contract. An INSTANCE link writes the values onto the edge. A read filters on them."
          ),
        instance_properties: z
          .array(z.object({ key: z.string(), value: z.string() }))
          .optional()
          .describe("Property values on a new INSTANCE target."),
        min_hops: z
          .number()
          .int()
          .min(0)
          .max(15)
          .optional()
          .describe("READ only. Shortest traversal. With max_hops, walks a variable-length path."),
        max_hops: z
          .number()
          .int()
          .min(0)
          .max(15)
          .optional()
          .describe(
            "READ only. Longest traversal, for example 8 to read a part and the parts it " +
              "contains, including nested ones. The anchor is n1 and this hop's target is n2."
          ),
      })
    )
    .optional()
    .describe(
      "Same-kind hops after the anchor: a relationship, then the node it reaches. One hop " +
        "is a direct link. min_hops and max_hops on a read walk a chain."
    ),
  schema_properties: z
    .array(
      z.object({
        key: z.string(),
        value_type: z
          .enum([
            "string",
            "number",
            "integer",
            "boolean",
            "array",
            "UID",
            "radio",
            "checkbox",
            "attributive label",
          ])
          .optional(),
        format: z.string().optional().describe("Named regex format; 'any' when unconstrained."),
        is_required: z.boolean().optional(),
        is_key: z.boolean().optional().describe("Value must be unique across instances."),
        is_label: z
          .boolean()
          .optional()
          .describe(
            "Used as the instance's display name. Exactly one property on a node SCHEMA " +
              "must set this. If none does, a name-like or string property is marked."
          ),
        is_indexed: z.boolean().optional(),
        is_embedded: z
          .boolean()
          .optional()
          .describe(
            "Include this property's text in the record's vector-search embedding. " +
              "Only read when the SCHEMA is is_vectorized."
          ),
        default_value: z.string().optional(),
        options: z.array(z.string()).optional().describe("Choices for radio/checkbox."),
      })
    )
    .optional()
    .describe(
      "Property contract when creating a SCHEMA. Exactly one property is the display " +
        "name (is_label). If you omit it, a name-like or string property is marked."
    ),
  is_vectorized: z
    .boolean()
    .optional()
    .describe(
      "Embed this SCHEMA's INSTANCE records for semantic search. With no property marked " +
        "is_embedded, the display-label property is embedded."
    ),
  vector_search: z
    .object({
      enabled: z.boolean().optional(),
      text: z
        .string()
        .optional()
        .describe(
          "Search text. A literal is overridable per run under vector_query_text; exactly " +
            "$name instead declares a parameter of that name for a sequence to populate."
        ),
      k: z
        .union([z.number().int().min(1).max(100), z.string()])
        .optional()
        .describe(
          "Nearest neighbours to return: 1-100, or exactly $name to take it from a parameter."
        ),
      all_labels: z
        .boolean()
        .optional()
        .describe(
          "Search every vectorized type instead of the selected attributive_label, which is " +
            "then ignored. Defaults to false."
        ),
    })
    .optional()
    .describe(
      "READ INSTANCE semantic search instead of a plain MATCH. Needs a single INSTANCE node " +
        "and no hops; unless all_labels is set it also needs a literal attributive_label whose " +
        "SCHEMA is marked is_vectorized. Results come back as the matched nodes plus a score column."
    ),
  instance_properties: z
    .array(z.object({ key: z.string(), value: z.string() }))
    .optional()
    .describe(
      "Property values for a new INSTANCE. Keys must exist on the SCHEMA named by " +
        "attributive_label; run describe_schema first."
    ),
  http_step: z
    .object({
      endpoint: z.string().describe("Absolute URL the step calls."),
      method: z.enum(["GET", "POST", "PUT", "PATCH", "DELETE"]).optional(),
      body: z.record(z.unknown()).optional(),
      headers: z.record(z.unknown()).optional(),
      response_parameters: z.array(responseParameterSchema).optional(),
      ...callPolicySchema,
    })
    .optional()
    .describe(
      "Creates a custom-endpoint STEP node. Mutually exclusive with wait_step, join_step, operation_step, and chance_step. Publishes ok (boolean) and status (HTTP code) into run state for edge conditions. Use this to call local-llm-server (POST /configs/<id>/generate)."
    ),
  wait_step: z
    .object({
      mode: z
        .enum(["duration", "until", "event"])
        .describe(
          "'duration' parks for N seconds. 'until' parks until an ISO-8601 datetime. " +
            "'event' parks until a catalog Event fires (time or external)."
        ),
      duration_seconds: z
        .union([z.number().min(0), z.string()])
        .optional()
        .describe(
          "duration mode: seconds to wait, or exactly $name to take it from a parameter. Cap 30 days."
        ),
      until: z
        .string()
        .optional()
        .describe("until mode: ISO-8601 datetime, or exactly $name."),
      event_id: z
        .string()
        .optional()
        .describe("event mode: catalog event id (from the Events panel / list via the UI)."),
    })
    .optional()
    .describe(
      "Creates a Wait STEP that parks the run without blocking the request thread. " +
        "Mutually exclusive with http_step, join_step, operation_step, and chance_step."
    ),
  join_step: z
    .object({})
    .optional()
    .describe(
      "Creates a Join STEP: a barrier that continues only after every taken inbound arm " +
        "has finished. Incoming POINTS_TO edges are the arms; the outgoing edge is then. " +
        "Does not run arms in parallel. Mutually exclusive with http_step, wait_step, operation_step, and chance_step."
    ),
  operation_step: z
    .object({
      name: z
        .string()
        .describe("Parameter name the boolean result is written under."),
      collision: z
        .enum(["overwrite", "skip", "append", "sequence"])
        .optional()
        .describe(
          "How the evaluation boolean is written when that name already exists, and the " +
            "default for assignments that omit their own collision. overwrite replaces. " +
            "skip keeps the current value. append concatenates strings, pushes onto a list, " +
            "or wraps other values into a list. sequence writes key_2, key_3, and so on. " +
            "Default overwrite."
        ),
      group_junction: z
        .enum(["AND", "OR"])
        .optional()
        .describe("How groups combine. Default AND."),
      groups: z
        .array(
          z.object({
            statement_junction: z
              .enum(["AND", "OR"])
              .optional()
              .describe("How this group's statements combine. Default AND."),
            statements: z
              .array(
                z.object({
                  x: z.union([z.string(), z.number(), z.boolean()]),
                  operator: z.enum([
                    "=",
                    "<>",
                    "<",
                    "<=",
                    ">",
                    ">=",
                    "CONTAINS",
                    "STARTS WITH",
                    "ENDS WITH",
                    "EXISTS",
                    "IS EMPTY",
                    "REGEX",
                  ]),
                  y: z
                    .union([z.string(), z.number(), z.boolean()])
                    .optional()
                    .describe("Omitted for EXISTS and IS EMPTY."),
                })
              )
              .min(1),
          })
        )
        .min(1)
        .describe(
          "Groups of comparisons. X and Y are literals or $name / $name.field references " +
            "into the current run. $secret is rejected."
        ),
      assignments: z
        .array(
          z.object({
            when: z.enum(["true", "false", "always"]),
            type: z.enum(["boolean", "string", "number"]),
            key: z.string(),
            value: z
              .union([z.string(), z.number(), z.boolean()])
              .describe("A literal. Not a $parameter."),
            collision: z
              .enum(["overwrite", "skip", "append", "sequence", "add", "subtract"])
              .optional()
              .describe(
                "How this row writes when the key already exists. Falls back to the " +
                  "evaluation collision, then overwrite. add and subtract change a number " +
                  "by the assignment value."
              ),
          })
        )
        .optional()
        .describe(
          "Typed literals written when the evaluation matches when. always writes either way. " +
            "collision add or subtract changes a numeric key by the value."
        ),
    })
    .optional()
    .describe(
      "Creates an Operation STEP that evaluates a boolean from the current run's parameters " +
        "and writes that boolean plus matching assignments back into the run. Does not query " +
        "the graph. Mutually exclusive with http_step, wait_step, join_step, and chance_step."
    ),
  chance_step: z
    .object({
      mode: z.enum(["dice", "percent"]).describe("dice writes a total. percent writes true or false."),
      name: z.string().describe("Parameter name the result is written under."),
      collision: z
        .enum(["overwrite", "skip", "append", "sequence"])
        .optional()
        .describe("How the result is written when that name already exists. Default overwrite."),
      count: z
        .union([z.number().int().min(1).max(100), z.string()])
        .optional()
        .describe("dice mode: how many dice, or exactly $name. Default 1."),
      sides: z
        .union([z.number().int().min(2).max(1000), z.string()])
        .optional()
        .describe("dice mode: sides on each die, or exactly $name. Default 20."),
      percent: z
        .union([z.number().int().min(0).max(100), z.string()])
        .optional()
        .describe("percent mode: 0 to 100, or exactly $name. Default 30."),
    })
    .optional()
    .describe(
      "Creates a Chance STEP that rolls dice or draws a percent and writes the result into the run. " +
        "Does not query the graph. Mutually exclusive with http_step, wait_step, join_step, and operation_step."
    ),
  where: z
    .array(
      z.object({
        property_key: z.string(),
        operator: z
          .enum([
            "=",
            "<>",
            ">",
            ">=",
            "<",
            "<=",
            "CONTAINS",
            "STARTS WITH",
            "ENDS WITH",
            "IS NULL",
            "IS NOT NULL",
          ])
          .optional(),
        value: z.string().optional().describe("Literal, or $parameter to bind at run time."),
      })
    )
    .optional()
    .describe("Filters on the matched node. Ignored for create."),
  return_items: z
    .array(z.object({ expression: z.string(), alias: z.string().optional() }))
    .optional()
    .describe(
      "Projection for a read. n1 is the anchor (n1.title). n2 is the first hop's target."
    ),
  unwind: z
    .object({
      alias: z
        .string()
        .describe("Column name each stacked value is bound as, e.g. entityId."),
      expressions: z
        .array(z.string())
        .min(2)
        .describe(
          "In-scope Cypher expressions to stack into rows, e.g. ['SUBJECT.id', 'OBJECT.id']. " +
            "MATCH node aliases stay unique; this is how two different nodes share a result column."
        ),
    })
    .optional()
    .describe(
      "READ: UNWIND [expr, …] AS alias before RETURN. A for_each loop iterates the alias. " +
        "Not combined with vector search."
    ),
  set_expressions: z
    .array(z.string())
    .optional()
    .describe("Assignments for an update, e.g. \"n1.status = $status\"."),
  delete_targets: z
    .array(z.string())
    .optional()
    .describe("Variables to DETACH DELETE; defaults to the matched node."),
  parameters: z
    .array(
      z.object({
        name: z.string(),
        value_type: z.string().optional(),
        value: z.string().optional().describe("Default value."),
        is_required: z
          .boolean()
          .optional()
          .describe("When true, a manual run pauses here until an operator supplies this value."),
      })
    )
    .optional()
    .describe("Run-time inputs, referenced elsewhere as $name."),
  limit: z.number().int().positive().optional(),
};

const rawQueryArg = {
  query: z
    .record(z.unknown())
    .optional()
    .describe(
      "Escape hatch: a complete QueryObject, used verbatim instead of the intent arguments. " +
        "Prefer hops for a relationship, a record link, or a multi-hop read. Use query for " +
        "a shape hops cannot express, such as an incoming or undirected traversal. " +
        "Docs/MCP-AUTHORING.md has worked examples. get_operation's builder_config is a valid one."
    ),
};

/** Ids are minted by the API so they match the format the rest of the catalog uses. */
async function mintIds(count: number): Promise<{ queryId: string; entityIds: string[] }> {
  const [queryId, ...entityIds] = await Promise.all(
    Array.from({ length: count + 1 }, () => connector.generateQueryId())
  );
  return { queryId, entityIds };
}

function asQueryObject(raw: Record<string, unknown>): QueryObject {
  const query = raw as unknown as QueryObject;
  if (!query || typeof query !== "object" || !Array.isArray(query.match)) {
    throw new Error("`query` must be a QueryObject with a `match` array.");
  }
  return query;
}

export function registerOperationTools(server: McpServer, config: McpConfig): void {
  server.registerTool(
    "create_operation",
    {
      title: "Create operation",
      description:
        "Save a catalog query (read/create/update/delete of INSTANCE or SCHEMA) and auto-wrap " +
        "it in a STEP so it can be used in a sequence. A create-SCHEMA package defines a type " +
        "and is not published as a runtime sequence unless add_as_sequence is true. For create " +
        "STEP (HTTP), this materializes the designed STEP in the graph. A single new STEP is " +
        "published as a one-step sequence by default; a chain of STEPs is materialized only — " +
        "use create_sequence to publish it. It does not save a factory that mints more STEPs. " +
        "Describe the package with the intent arguments; the server assembles the QueryObject, " +
        "validates it, and resolves name collisions. hops adds a relationship: a schema link " +
        "(part contains part, with properties such as quantity), a record link (two existing " +
        "INSTANCE ids), or a multi-hop read (min_hops and max_hops). Set execute=true to also " +
        "run a create INSTANCE or SCHEMA package now (create STEP always materializes).",
      inputSchema: {
        name: z
          .string()
          .describe(
            "Workspace title (nav and MCP tool title). For a saved query this is also the " +
              "wrapping STEP attributive_label, with a numeric suffix if taken. For create " +
              "STEP it is the one-step sequence title; the STEP's attributive_label comes from " +
              "attributive_label (defaulting to this name)."
          ),
        description: z.string().optional(),
        group_title: z.string().optional().describe("Navigation group to file this under."),
        runtime_enabled: z
          .boolean()
          .optional()
          .describe("Whether the operation may run inside a sequence. Defaults to true."),
        add_as_sequence: z
          .boolean()
          .optional()
          .describe(
            "Wrap the STEP in a runnable one-step sequence. Defaults to true for a saved " +
              "query and for a single new STEP, and to false for a create-SCHEMA package " +
              "that defines a type. For create STEP this publishes the designed step only " +
              "when the package is one new node with no hops; pass false to materialize a " +
              "STEP-only building block. A multi-step create is never published this way — " +
              "use create_sequence. Pass true on a create-SCHEMA package to publish the type " +
              "definition anyway. For other INSTANCE/read/update/delete packages, pass false " +
              "to save a STEP wrap without a nav sequence."
          ),
        execute: z
          .boolean()
          .optional()
          .describe(
            "Run a create INSTANCE or SCHEMA package after saving it. Ignored for create STEP, " +
              "which always materializes the designed step. Only valid for create packages."
          ),
        space_id: z.string().optional(),
        ...intentSchema,
        ...rawQueryArg,
      },
    },
    async (args) =>
      guard(async () => {
        const spaceId = resolveSpaceId(config, args.space_id);
        const intent = { ...(args as unknown as OperationIntent) };
        if (
          !args.query &&
          intent.node_label === "STEP" &&
          !(intent.attributive_label || "").trim()
        ) {
          intent.attributive_label = args.name;
        }
        const { queryId, entityIds } = await mintIds(
          args.query ? 0 : mintedIdCount(intent)
        );
        const query = args.query
          ? asQueryObject(args.query)
          : buildOperationQuery({ ...intent, name: args.name }, { queryId, entityIds });
        // Flat arguments do not carry schematic_properties. Load the type, including
        // its automatic id key, before validation. A raw query is not rewritten.
        if (!args.query) {
          await adoptInstanceSchema(spaceId, query);
        }

        const ctx: AuthoringContext = {
          spaceId,
          query,
          runtimeEnabled: args.runtime_enabled ?? true,
        };
        await assertPreflightClear(ctx);

        if (isStepCreateQuery(query)) {
          const single = isSingleNewStepCreate(query);
          if (args.add_as_sequence === true && !single) {
            throw new Error(
              "add_as_sequence is only available for a single new STEP. " +
                "Materialize the chain, then call create_sequence naming the entry STEP."
            );
          }
          if (single) {
            const published = await publishCreatedStepAsSequence(ctx, {
              name: args.name,
              groupTitle: args.group_title,
              description: args.description,
              addAsSequence: publishesAsRuntimeSequence(query, args.add_as_sequence),
            });
            return {
              ok: true,
              operation_id: null,
              sequence_id: published.sequenceId ?? null,
              step_attributive_label: published.stepLabel,
              created_entity_ids: collectCreateEntityIds(query),
              executed: true,
              ...(published.joinNeedsInbound
                ? { message: JOIN_NEEDS_INBOUND_STEPS }
                : {}),
            };
          }
          await runCreate(ctx);
          return {
            ok: true,
            operation_id: null,
            sequence_id: null,
            step_attributive_label:
              collectStepCreateAttributiveLabels(query)[0] || args.name,
            created_entity_ids: collectCreateEntityIds(query),
            executed: true,
          };
        }

        const saved = await saveQueryOperation(ctx, {
          name: args.name,
          runtimeEnabled: ctx.runtimeEnabled,
          addAsSequence: publishesAsRuntimeSequence(query, args.add_as_sequence),
          groupTitle: args.group_title,
          description: args.description,
        });

        let executed: Record<string, unknown> | undefined;
        if (args.execute) {
          if (query.operation !== "create") {
            throw new Error(
              `The operation was saved as ${saved.id}, but execute=true only applies to create packages.`
            );
          }
          executed = await runCreate(ctx);
        }

        return {
          ok: true,
          operation_id: saved.id,
          sequence_id: saved.sequenceId ?? null,
          step_attributive_label: args.name,
          created_entity_ids: collectCreateEntityIds(query),
          executed: executed ? true : false,
        };
      })
  );

  server.registerTool(
    "update_operation",
    {
      title: "Update operation",
      description:
        "Recompile and overwrite a saved operation in place. The stored builder_config is the " +
        "starting point, so omitted intent arguments keep their current values only when you " +
        "pass `query`; supplying intent arguments rebuilds the package from scratch while " +
        "preserving the operation id and the graph ids of the entities it creates. " +
        "The catalog name always saves. The wrapping STEP label follows only when the new " +
        "name is free in the graph and no multi-step sequence MATCHES the current wrap label. " +
        "The paired one-step sequence title is the same workspace name and always follows.",
      inputSchema: {
        operation_id: z.string().describe("Catalog id from list_operations."),
        name: z
          .string()
          .optional()
          .describe(
            "Workspace title, shared with the paired one-step sequence. The wrapping STEP " +
              "attributive_label follows only when this name is free and no multi-step " +
              "sequence MATCHES the current wrap."
          ),
        description: z.string().optional(),
        group_title: z.string().optional(),
        runtime_enabled: z.boolean().optional(),
        space_id: z.string().optional(),
        ...intentSchema,
        // A rebuild is all-or-nothing, so these two are what signal one is intended.
        operation: intentSchema.operation.optional(),
        node_label: intentSchema.node_label.optional(),
        ...rawQueryArg,
      },
    },
    async (args) =>
      guard(async () => {
        const spaceId = resolveSpaceId(config, args.space_id);
        const operationId = args.operation_id;
        const pkg = await connector.fetchQueryPackage(operationId, spaceId);
        const stored = pkg.builder_config as unknown as BuilderConfig | undefined;
        const base = stored?.query;

        const rebuilding = Boolean(args.operation && args.node_label);
        if (!args.query && !rebuilding && !base) {
          throw new Error(
            `Operation ${operationId} has no stored builder_config, so there is nothing to edit ` +
              "incrementally. Pass a full `query`, or the operation and node_label intent arguments."
          );
        }

        let query: QueryObject;
        if (args.query) {
          query = asQueryObject(args.query);
        } else if (rebuilding) {
          const intent = args as unknown as OperationIntent;
          query = buildOperationQuery(
            { ...intent, name: args.name ?? base?.name ?? "" },
            {
              queryId: operationId,
              // Reuse the existing graph ids so an edit updates the same nodes.
              entityIds: base ? collectCreateEntityIds(base) : [],
            }
          );
        } else {
          query = { ...(base as QueryObject) };
        }
        query.id = operationId;
        query.name = (args.name ?? pkg.name ?? query.name ?? "").trim();

        const ctx: AuthoringContext = {
          spaceId,
          query,
          runtimeEnabled: args.runtime_enabled ?? stored?.runtimeEnabled ?? true,
          matchPositions: stored?.matchPositions,
        };
        // Uniqueness probes would flag the operation's own entities as collisions on a
        // rebuild, so only the structural rules apply here; the server enforces the rest.
        const result = await updateQueryOperation(ctx);
        if (args.description !== undefined) {
          await connector.updateQueryDescription({
            spaceId,
            queryId: operationId,
            description: args.description,
          });
        }
        return {
          ok: true,
          operation_id: result.id,
          wrap_retargeted: result.wrapRetargeted ?? false,
          wrap_label: result.wrapLabel || "",
        };
      })
  );
}
