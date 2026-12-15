/**
 * Dev-server API client for the React QUERY builder and the MCP authoring server.
 *
 * Browser callers get their Clerk token from the UI's global fetch wrapper; Node callers
 * register a fetch implementation, API base, and agent-key headers via `configure()`.
 * Run: python Engine/dev_server.py — then open /App/ui/dist/index.html
 */

import { joinApiPath } from "./api-path.js";
import {
  executeOperationDeletion,
  executeSchemaDeletion,
  executeStepDeletion,
  previewOperationDeletion,
  previewSchemaDeletion,
  previewStepDeletion,
} from "./deletes.js";
import { executeCreatePackage, executeQueryPackage } from "./execute.js";
import {
  checkAttributiveLabelExists,
  checkGraphIdExists,
  checkInstancePropertyExists,
  fetchGraphNodesByLabel,
  fetchGraphPropertyKeys,
  fetchGraphPropertyValues,
  fetchGraphRelationshipsByLabel,
  fetchGraphSchemaRelationships,
  fetchGraphStepOutgoing,
  fetchGraphStepRelationships,
  fetchStepWrapEntityId,
} from "./graph.js";
import { configure, configuredApiBase, resetConfig } from "./http.js";
import {
  deleteSequenceDefinition,
  fetchQueryPackage,
  fetchSavedQueries,
  generateQueryId,
  previewSequenceParameters,
  updateQueryDescription,
  upsertQuery,
} from "./queries.js";
import {
  fetchSchemaAffectedOperations,
  fetchSchemaDefinition,
  fetchSchemaOutgoing,
  previewSchemaUpdate,
  updateSchemaDefinition,
} from "./schema.js";
import {
  fetchSpaceConnections,
  fetchSpaceGroups,
  fetchSpaceLabels,
  fetchSpaces,
} from "./spaces.js";
import type {
  ExecuteCreateBody,
  ExecuteQueryBody,
  ExecuteQueryResponse,
  QueriesUpsertPayload,
  SavedQueryRow,
  SchemaDeletePreview,
  SchemaDeleteResult,
  SpaceConnections,
  SpaceRow,
  StepDeletePreview,
  StepDeleteResult,
} from "./types.js";

// Single implementations shared with the UI's services/api.ts (adapter-level dedupe).
export { fetchGeneratedId } from "./queries.js";
export { fetchSpaceGroups } from "./spaces.js";
export { configure, configuredApiBase, resetConfig } from "./http.js";
export type { ConnectorConfig } from "./http.js";

export type {
  AffectedSequence,
  CypherStatementResult,
  DeleteWarning,
  ExecuteCreateBody,
  ExecuteQueryBody,
  ExecuteQueryResponse,
  GraphNodeRow,
  GraphRelationshipRow,
  OperationDeletePreview,
  OperationDeleteResult,
  QueriesUpsertPayload,
  QueryPackageRow,
  SavedQueryRow,
  SchemaAffectedOperation,
  SchemaDefinition,
  SchemaDeletePreview,
  SchemaDeleteResult,
  SchemaOutgoingEdge,
  SchemaPropertyConstraint,
  SchemaUpdatePreview,
  SchemaUpdateResult,
  SpaceConnections,
  StepDeletePreview,
  StepDeleteResult,
  StepOutgoingEdge,
  SuspensionChange,
} from "./types.js";

export interface ConnectorApi {
  joinApiPath(path: string, apiBase?: string): string;
  fetchSpaces(apiBase?: string): Promise<{ catalogSqliteEnvKey: string; spaces: SpaceRow[] }>;
  fetchSpaceConnections(spaceId: string, apiBase?: string): Promise<SpaceConnections>;
  fetchSpaceLabels(spaceId: string, apiBase?: string): Promise<string[]>;
  fetchSpaceGroups(spaceId: string, apiBase?: string): Promise<string[]>;
  fetchSchemaDefinition(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<import("./types.js").SchemaDefinition>;
  fetchSchemaOutgoing(
    opts: { spaceId: string; attributiveLabel: string; includeIncoming?: boolean },
    apiBase?: string
  ): Promise<import("./types.js").SchemaOutgoingEdge[]>;
  updateSchemaDefinition(
    opts: {
      spaceId: string;
      schemaId: string;
      attributiveLabel: string;
      schemata: import("./types.js").SchemaPropertyConstraint[];
      isVectorized?: boolean;
    },
    apiBase?: string
  ): Promise<import("./types.js").SchemaUpdateResult>;
  previewSchemaUpdate(
    opts: {
      spaceId: string;
      schemaId: string;
      attributiveLabel: string;
      schemata: import("./types.js").SchemaPropertyConstraint[];
      isVectorized?: boolean;
    },
    apiBase?: string
  ): Promise<import("./types.js").SchemaUpdatePreview>;
  fetchSchemaAffectedOperations(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<import("./types.js").SchemaAffectedOperation[]>;
  checkInstancePropertyExists(
    opts: {
      spaceId: string;
      attributiveLabel: string;
      propertyKey: string;
      value: string;
      excludeId?: string;
    },
    apiBase?: string
  ): Promise<boolean>;
  fetchSavedQueries(spaceId: string, apiBase?: string): Promise<SavedQueryRow[]>;
  fetchQueryPackage(id: string, spaceId: string, apiBase?: string): Promise<import("./types.js").QueryPackageRow>;
  previewSequenceParameters(
    opts: {
      spaceId: string;
      sequenceId?: string;
      entryStep?: string;
      traversal?: "single" | "downstream";
    },
    apiBase?: string
  ): Promise<import("./queries.js").SequenceParameterPreview>;
  generateQueryId(apiBase?: string): Promise<string>;
  upsertQuery(payload: QueriesUpsertPayload, apiBase?: string): Promise<{ id: string }>;
  updateQueryDescription(
    opts: { spaceId: string; queryId: string; description: string },
    apiBase?: string
  ): Promise<Record<string, unknown>>;
  deleteSequenceDefinition(
    opts: { spaceId: string; sequenceId: string },
    apiBase?: string
  ): Promise<Record<string, unknown>>;
  checkAttributiveLabelExists(
    opts: { spaceId: string; attributiveLabel: string; nodeLabel?: string; excludeId?: string },
    apiBase?: string
  ): Promise<boolean>;
  checkGraphIdExists(opts: { spaceId: string; id: string }, apiBase?: string): Promise<boolean>;
  fetchGraphNodesByLabel(
    opts: { spaceId: string; nodeLabel: string; attributiveLabel?: string },
    apiBase?: string
  ): Promise<import("./types.js").GraphNodeRow[]>;
  fetchGraphRelationshipsByLabel(
    opts: { spaceId: string },
    apiBase?: string
  ): Promise<import("./types.js").GraphRelationshipRow[]>;
  fetchGraphStepRelationships(
    opts: { spaceId: string },
    apiBase?: string
  ): Promise<import("./types.js").GraphRelationshipRow[]>;
  fetchGraphSchemaRelationships(
    opts: { spaceId: string },
    apiBase?: string
  ): Promise<import("./types.js").GraphRelationshipRow[]>;
  fetchGraphStepOutgoing(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<import("./types.js").StepOutgoingEdge[]>;
  fetchStepWrapEntityId(
    opts: { spaceId: string; operationId: string },
    apiBase?: string
  ): Promise<string>;
  fetchGraphPropertyKeys(
    opts: {
      spaceId: string;
      entityLabel: string;
      attributiveLabel: string;
      entityRole?: "node" | "relationship";
    },
    apiBase?: string
  ): Promise<string[]>;
  fetchGraphPropertyValues(
    opts: {
      spaceId: string;
      entityLabel: string;
      attributiveLabel: string;
      propertyKey: string;
      entityRole?: "node" | "relationship";
    },
    apiBase?: string
  ): Promise<string[]>;
  executeCreatePackage(body: ExecuteCreateBody, apiBase?: string): Promise<Record<string, unknown>>;
  executeQueryPackage(body: ExecuteQueryBody, apiBase?: string): Promise<ExecuteQueryResponse>;
  previewSchemaDeletion(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<SchemaDeletePreview>;
  executeSchemaDeletion(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<SchemaDeleteResult>;
  previewStepDeletion(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<StepDeletePreview>;
  executeStepDeletion(
    opts: { spaceId: string; attributiveLabel: string },
    apiBase?: string
  ): Promise<StepDeleteResult>;
  previewOperationDeletion(
    opts: { spaceId: string; operationId?: string; sequenceId?: string },
    apiBase?: string
  ): Promise<import("./types.js").OperationDeletePreview>;
  executeOperationDeletion(
    opts: { spaceId: string; operationId?: string; sequenceId?: string },
    apiBase?: string
  ): Promise<import("./types.js").OperationDeleteResult>;
  configure(cfg: import("./http.js").ConnectorConfig): void;
  configuredApiBase(): string;
  resetConfig(): void;
}

export const connector: ConnectorApi = {
  joinApiPath,
  fetchSpaces,
  fetchSpaceConnections,
  fetchSpaceLabels,
  fetchSpaceGroups,
  fetchSchemaDefinition,
  fetchSchemaOutgoing,
  updateSchemaDefinition,
  previewSchemaUpdate,
  fetchSchemaAffectedOperations,
  checkInstancePropertyExists,
  fetchSavedQueries,
  fetchQueryPackage,
  previewSequenceParameters,
  generateQueryId,
  upsertQuery,
  updateQueryDescription,
  deleteSequenceDefinition,
  checkAttributiveLabelExists,
  checkGraphIdExists,
  fetchGraphNodesByLabel,
  fetchGraphRelationshipsByLabel,
  fetchGraphSchemaRelationships,
  fetchGraphStepRelationships,
  fetchGraphStepOutgoing,
  fetchStepWrapEntityId,
  fetchGraphPropertyKeys,
  fetchGraphPropertyValues,
  executeCreatePackage,
  executeQueryPackage,
  previewSchemaDeletion,
  executeSchemaDeletion,
  previewStepDeletion,
  executeStepDeletion,
  previewOperationDeletion,
  executeOperationDeletion,
  configure,
  configuredApiBase,
  resetConfig,
};

export default connector;
