import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import connector from "../../services/connector";
import {
  composeSequence,
  fetchSpaceRecord,
  previewSequenceParameters,
  type ExecutionAvailableParameters,
  type ExecutionStepParameter
} from "../../services/api";
import regexValidator from "../../services/regexValidator";
import {
  createResponseToRunResult,
  publishCreatedStepAsSequence,
  runCreate,
  saveQueryOperation,
  saveSequencePackage,
  updateQueryOperation,
  updateSequencePackage
} from "../../services/execute";
import { QueryRunActions } from "./QueryRunActions";
import { partitionWarnings } from "./fieldIssues";
import { runButtonLabel } from "./runButtonLabels";
import { regenerateQueryIdAfterOperationSave } from "../../state/builder/afterOperationSave";
import { BuilderProvider, useBuilder } from "../../state/builder/BuilderContext";
import { builderSelectors } from "../../state/builder/selectors";
import {
  DEFAULT_LOOP_CONFIG,
  LOOP_TYPES,
  LOOP_TYPE_LABELS,
  catalogNamesTakenForOperationRename,
  collectStepCreateAttributiveLabels,
  configForVisualEdit,
  createdStepIsJoin,
  isLoopType,
  isSingleNewStepCreate,
  isStepCreateQuery,
  JOIN_NEEDS_INBOUND_STEPS,
  loopConfigWarnings,
  finalizeAttributiveLabelInput,
  sanitizeAttributiveLabelInput,
  parseSequenceParameterValues,
  serializeSequenceParameterValues,
  sequenceEntryPointWarnings,
  buildAddNextStepQuery,
  includeFollowingStepsInSequence,
  stepCreateHasRelationships
} from "@pona-flow/authoring";
import type { LoopCollectItem, LoopComparisonOperator, LoopConfig, LoopType, QueryObject } from "@pona-flow/authoring";
import type { BuilderSeed, RunResult } from "../../state/builder/types";
import {
  loadStepNodeIntoQuery,
  loadStepRelationshipIntoQuery
} from "../../state/builder/stepEntityLoad";
import { setReadTraversal } from "../../state/builder/queryHelpers";
import { AdvancedOptions } from "./AdvancedOptions";
import { LivePreview } from "./LivePreview";
import {
  CREATE_NEW_GROUP,
  CreateOperationModal,
  type CreateOperationFormValues
} from "./modals/CreateOperationModal";
import { FieldLabel, FieldTip } from "./FieldTip";
import { Picker } from "./Picker";
import { QueryCard } from "./QueryCard";
import { SequenceLoopFields } from "./fields/SequenceLoopFields";
import {
  bindableStepParameters,
  bindingToInputString,
  SequenceParameterValues
} from "./fields/SequenceParameterValues";
import { useToast } from "../Toast";
import "./builder.css";

function loadSavedQueries(
  spaceId: string | null,
  dispatch: ReturnType<typeof useBuilder>["dispatch"]
) {
  if (!spaceId) return;
  connector
    .fetchSavedQueries(spaceId)
    .then((rows) => {
      dispatch({
        type: "SET_SAVED_QUERIES",
        rows: rows.map((r) => ({
          id: r.id,
          name: r.name,
          operation: r.operation,
          kind: r.kind,
          runtimeEnabled: Boolean(r.runtime_enabled),
          suspended: Boolean(r.suspended),
          cypher: r.cypher
        }))
      });
    })
    .catch(() => undefined);
}

/**
 * Rehydrate a saved sequence's `loop_config` column into the editor's shape.
 *
 * The column is untyped JSON (and is `{}` for every sequence saved before loops), so an
 * unrecognized type falls back to a plain DAG rather than leaving the selector blank.
 */
function readLoopConfig(raw: unknown): LoopConfig {
  if (!raw || typeof raw !== "object") return DEFAULT_LOOP_CONFIG;
  const stored = raw as Record<string, unknown>;
  if (!isLoopType(stored.type)) return DEFAULT_LOOP_CONFIG;
  const loop: LoopConfig = { type: stored.type };
  if (typeof stored.count === "number") loop.count = stored.count;
  if (typeof stored.source === "string") loop.source = stored.source;
  if (typeof stored.max_iterations === "number") loop.max_iterations = stored.max_iterations;
  if (typeof stored.delay_seconds === "number") loop.delay_seconds = stored.delay_seconds;
  if (Array.isArray(stored.collect)) {
    loop.collect = stored.collect
      .filter((row): row is Record<string, unknown> => Boolean(row) && typeof row === "object")
      .map((row) => {
        const item: LoopCollectItem = {
          from: String(row.from ?? ""),
          as: String(row.as ?? "")
        };
        if (row.reduce === "count" || row.reduce === "list") item.reduce = row.reduce;
        return item;
      });
  }
  if (stored.condition && typeof stored.condition === "object") {
    const condition = stored.condition as Record<string, unknown>;
    loop.condition = {
      parameter: String(condition.parameter ?? ""),
      operator: (condition.operator ?? "=") as LoopComparisonOperator,
      value: String(condition.value ?? "")
    };
  }
  return loop;
}

function refreshSpaceLabels(
  spaceId: string,
  dispatch: ReturnType<typeof useBuilder>["dispatch"]
) {
  connector
    .fetchSpaceLabels(spaceId)
    .then((labels) => dispatch({ type: "SET_SPACE_LABELS", labels }))
    .catch(() => undefined);
}

// Bottom actions while editing a saved operation (loaded from a query-backed STEP): a single
// "Save operation" button that recompiles the edited query and updates the catalog row in place.
function EditOperationActions({
  onNavRefresh,
  nameValid,
  nameTaken
}: {
  onNavRefresh?: () => void;
  nameValid: boolean;
  nameTaken: boolean;
}) {
  const { state, dispatch } = useBuilder();
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const canSave = builderSelectors.canSaveOperation(state);

  async function onSave() {
    setBusy(true);
    dispatch({ type: "SET_STATUS", message: "saving step…", kind: "info" });
    try {
      const result = await updateQueryOperation(state);
      loadSavedQueries(state.spaceId, dispatch);
      dispatch({ type: "DATA_CHANGED" });
      // Re-saving an INSTANCE operation against the current SCHEMA can lift the suspension on it
      // (and on any sequence whose steps reference it). Refresh the nav so the red highlighting
      // clears immediately, without requiring a manual reload.
      onNavRefresh?.();
      dispatch({ type: "SET_STATUS", message: "step saved", kind: "ok" });
      const title = state.query.name.trim();
      if (
        result.wrapLabel &&
        result.wrapLabel !== title &&
        result.wrapRetargeted === false
      ) {
        showToast(
          `title saved. graph label remains ${result.wrapLabel} because the new name is already used or a multi-step sequence still matches it.`,
          "info"
        );
      } else {
        showToast("step updated.");
      }
    } catch (error) {
      dispatch({
        type: "SET_STATUS",
        message: error instanceof Error ? error.message : "save failed",
        kind: "error"
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="builderRunActions">
      <div className="builderRunActionsRow">
        <button
          type="button"
          className="btnPrimary"
          data-testid="builder-save-operation-btn"
          disabled={!canSave || busy || !nameValid || nameTaken}
          onClick={onSave}
        >
          {busy ? "saving…" : "save step"}
        </button>
      </div>
      {state.status.kind === "error" ? (
        <p className="builderRunStatus error">{state.status.message}</p>
      ) : null}
    </div>
  );
}

function MutationRunActions({
  onResult,
  onSequenceCreated,
  addNextStepSequenceId,
  addNextStepFromLabel,
  onAddNextStepDone
}: {
  onResult?: (result: RunResult) => void;
  onSequenceCreated?: (sequenceId: string) => void;
  addNextStepSequenceId?: string | null;
  addNextStepFromLabel?: string | null;
  onAddNextStepDone?: () => void;
}) {
  const { state, dispatch } = useBuilder();
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const [savingOp, setSavingOp] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const op = state.query.operation;
  const clauseLabel = state.query.match[0]?.label;
  const addingNextStep = Boolean(
    addNextStepSequenceId &&
      isStepCreateQuery(state.query) &&
      stepCreateHasRelationships(state.query)
  );
  const showRunButton = builderSelectors.showRunButton(state);
  const canRun = builderSelectors.canCreate(state);
  const canSaveOp = builderSelectors.canSaveOperation(state);
  // Create STEP Save as sequence is only a single node minted via "+ ADD NEW NODE".
  // Hops belong on Create STEP (the run button); an existing STEP already has a
  // one-step sequence. The run button itself is hidden until the match has a hop.
  const showSaveAsSequence =
    !addingNextStep && (!isStepCreateQuery(state.query) || isSingleNewStepCreate(state.query));

  if (op !== "create") return null;

  async function onRun() {
    setBusy(true);
    dispatch({
      type: "SET_STATUS",
      message: addingNextStep ? "adding step to sequence…" : `running ${op}…`,
      kind: "info"
    });
    try {
      if (op === "create") {
        const newStepLabel = collectStepCreateAttributiveLabels(state.query)[0] || "";
        const result = await runCreate(state);
        const graphResult = createResponseToRunResult(result);
        if (graphResult) onResult?.(graphResult);
        loadSavedQueries(state.spaceId, dispatch);
        if (
          state.spaceId &&
          (state.query.match[0]?.label === "STEP" || state.query.match[0]?.label === "SCHEMA")
        ) {
          const nested = result.result as { space_labels?: { labels?: string[] } } | undefined;
          const labels = nested?.space_labels?.labels;
          if (labels?.length) {
            dispatch({ type: "SET_SPACE_LABELS", labels });
          } else {
            refreshSpaceLabels(state.spaceId, dispatch);
          }
        }
        if (addingNextStep && addNextStepSequenceId && state.spaceId) {
          await includeFollowingStepsInSequence(state.spaceId, addNextStepSequenceId, {
            fromLabel: addNextStepFromLabel || "",
            newStepLabel
          });
          dispatch({ type: "DATA_CHANGED" });
          onSequenceCreated?.(addNextStepSequenceId);
          onAddNextStepDone?.();
          showToast("step added to the sequence.");
          dispatch({ type: "RESET_BUILDER" });
          return;
        }
      }
      // Reset the builder for the next edit; success surfaces as a toast.
      showToast(`${op} completed successfully.`);
      // Refresh dropdowns so any newly created graph nodes are immediately selectable.
      dispatch({ type: "DATA_CHANGED" });
      dispatch({ type: "RESET_BUILDER" });
    } catch (error) {
      dispatch({
        type: "SET_STATUS",
        message: error instanceof Error ? error.message : `${op} failed`,
        kind: "error"
      });
    } finally {
      setBusy(false);
    }
  }

  async function onCreateOperationSave(values: CreateOperationFormValues) {
    setSavingOp(true);
    const publishingStep = isSingleNewStepCreate(state.query);
    dispatch({
      type: "SET_STATUS",
      message: publishingStep ? "publishing step…" : "saving as sequence…",
      kind: "info"
    });
    try {
      if (publishingStep) {
        const result = await publishCreatedStepAsSequence(state, {
          name: values.name,
          groupTitle: values.groupTitle,
          description: values.description,
          addAsSequence: true
        });
        loadSavedQueries(state.spaceId, dispatch);
        if (state.spaceId) {
          refreshSpaceLabels(state.spaceId, dispatch);
        }
        dispatch({ type: "DATA_CHANGED" });
        if (result.joinNeedsInbound) {
          setShowCreateModal(false);
          showToast(JOIN_NEEDS_INBOUND_STEPS, "error");
          dispatch({ type: "RESET_BUILDER" });
          dispatch({
            type: "SET_STATUS",
            message: JOIN_NEEDS_INBOUND_STEPS,
            kind: "error"
          });
          return;
        }
        if (result.sequenceId) {
          onSequenceCreated?.(result.sequenceId);
        }
        setShowCreateModal(false);
        showToast("step published as a one-step sequence.");
        dispatch({ type: "RESET_BUILDER" });
        return;
      }
      const result = await saveQueryOperation(state, {
        name: values.name,
        groupTitle: values.groupTitle,
        description: values.description,
        runtimeEnabled: true,
        addAsSequence: true
      });
      loadSavedQueries(state.spaceId, dispatch);
      if (state.spaceId) {
        refreshSpaceLabels(state.spaceId, dispatch);
      }
      dispatch({ type: "DATA_CHANGED" });
      regenerateQueryIdAfterOperationSave(dispatch);
      if (result.sequenceId) {
        onSequenceCreated?.(result.sequenceId);
      }
      setShowCreateModal(false);
      showToast("saved as a one-step sequence.");
    } catch (error) {
      dispatch({
        type: "SET_STATUS",
        message: error instanceof Error ? error.message : "save failed",
        kind: "error"
      });
    } finally {
      setSavingOp(false);
    }
  }

  const disabled = busy || savingOp;

  return (
    <>
      <div className="builderRunActions">
        <div className="builderRunActionsRow">
          {showRunButton ? (
            <button
              type="button"
              className="btnPrimary"
              data-testid="builder-run-btn"
              disabled={!canRun || disabled}
              onClick={onRun}
            >
              {addingNextStep
                ? busy
                  ? "adding…"
                  : "add to sequence"
                : runButtonLabel(op, clauseLabel, { busy })}
            </button>
          ) : null}
          {showSaveAsSequence ? (
            <button
              type="button"
              className="btnSecondary"
              data-testid="builder-create-operation-btn"
              disabled={!canSaveOp || disabled}
              onClick={() => setShowCreateModal(true)}
            >
              save as sequence
            </button>
          ) : null}
        </div>
        {state.status.kind === "error" ? (
          <p className="builderRunStatus error">{state.status.message}</p>
        ) : null}
      </div>

      {showSaveAsSequence && showCreateModal ? (
        <CreateOperationModal
          saving={savingOp}
          variant={
            isStepCreateQuery(state.query)
              ? "step"
              : clauseLabel === "SCHEMA"
                ? "schema"
                : "query"
          }
          joinStep={createdStepIsJoin(state.query)}
          initialName={
            isStepCreateQuery(state.query)
              ? collectStepCreateAttributiveLabels(state.query)[0] || state.query.name
              : state.query.name
          }
          existingGroups={state.spaceGroups}
          takenSequenceNames={state.savedQueries
            .filter((q) => q.kind === "sequence" && q.id !== state.query.id)
            .map((q) => q.name.trim().toLowerCase())
            .filter(Boolean)}
          onCancel={() => !savingOp && setShowCreateModal(false)}
          onSave={onCreateOperationSave}
        />
      ) : null}
    </>
  );
}

function CreateSequenceFields({
  name,
  onName,
  description,
  onDescription,
  onGroupTitle,
  onGroupValid,
  existingGroups,
  disabled,
  nameValid,
  nameTaken,
  groupValid,
  initialGroup = "",
  editing = false,
  loopType,
  onLoopType
}: {
  name: string;
  onName: (value: string) => void;
  description: string;
  onDescription: (value: string) => void;
  onGroupTitle: (value: string) => void;
  onGroupValid: (valid: boolean) => void;
  existingGroups: string[];
  disabled: boolean;
  nameValid: boolean;
  nameTaken: boolean;
  groupValid: boolean;
  /** Pre-selected group when editing an existing sequence. */
  initialGroup?: string;
  /** When editing, the name is a workspace title; the graph wrap follows only if free. */
  editing?: boolean;
  loopType: LoopType;
  onLoopType: (type: LoopType) => void;
}) {
  const [groupChoice, setGroupChoice] = useState<string>(() => initialGroup);
  const [newGroupTitle, setNewGroupTitle] = useState("");
  const isNewGroup = groupChoice === CREATE_NEW_GROUP;

  // An empty choice is a real ungrouped sequence. A blank "new group" title is not.
  useEffect(() => {
    if (isNewGroup) {
      onGroupTitle(newGroupTitle);
      onGroupValid(newGroupTitle.trim().length > 0);
      return;
    }
    onGroupTitle(groupChoice);
    onGroupValid(true);
  }, [isNewGroup, newGroupTitle, groupChoice, onGroupTitle, onGroupValid]);

  return (
    <section className="builderBlock createSequenceFields">
      <div
        className={
          !nameValid || nameTaken
            ? "builderField builderFieldMissing builderPropertyName"
            : "builderField builderPropertyName"
        }
        data-pin-target="name"
      >
        <div className="createSequenceNameRow">
          <input
            className="builderPropertyNameInput"
            aria-label="query name"
            value={name}
            placeholder="enter a sequence name"
            data-testid="builder-sequence-name"
            disabled={disabled}
            onChange={(e) => onName(e.target.value)}
          />
          {editing ? (
            <FieldTip text="workspace title. the graph label updates only when this name is not already used by another STEP or SCHEMA." />
          ) : null}
        </div>
        {nameTaken ? (
          <span className="builderCheckMsg duplicate">already used by another sequence</span>
        ) : null}
      </div>
      <div className="builderField" data-pin-target="description">
        <FieldLabel tip="what this sequence does. shown to MCP agents as the tool description.">
          description
        </FieldLabel>
        <textarea
          value={description}
          rows={2}
          placeholder="optional"
          disabled={disabled}
          onChange={(e) => onDescription(e.target.value)}
        />
      </div>
      <div className="createSequenceInlineRow">
        <div className={`builderField${!groupValid ? " builderFieldMissing" : ""}`}>
          <FieldLabel>group</FieldLabel>
          {isNewGroup ? (
            <div className="createSequenceNewGroup">
              <input
                autoFocus
                value={newGroupTitle}
                placeholder="new group title"
                disabled={disabled}
                onChange={(e) => setNewGroupTitle(e.target.value)}
              />
              <button
                type="button"
                className="createSequenceClearBtn"
                aria-label="back to group list"
                disabled={disabled}
                onClick={() => {
                  setGroupChoice("");
                  setNewGroupTitle("");
                }}
              >
                ×
              </button>
            </div>
          ) : (
            <Picker
              value={groupChoice}
              placeholder="no group"
              disabled={disabled}
              options={[
                { value: "", label: "no group" },
                ...existingGroups.map((group) => ({ value: group, label: group }))
              ]}
              createLabel="+ new group title"
              onCreate={() => setGroupChoice(CREATE_NEW_GROUP)}
              onSelect={(value) => setGroupChoice(value)}
            />
          )}
        </div>
        <div className="builderField">
          <FieldLabel
            tip={
              loopType === "dag"
                ? "each step runs once, so a transition back to an earlier step ends the run."
                : "draw the cycle as a transition from a later step back to an earlier one. this sets when it stops."
            }
          >
            type
          </FieldLabel>
          <Picker
            value={loopType}
            placeholder="DAG (no looping)"
            disabled={disabled}
            options={LOOP_TYPES.map((value) => ({
              value,
              label: LOOP_TYPE_LABELS[value]
            }))}
            onSelect={(value) => onLoopType(value as LoopType)}
          />
        </div>
      </div>
    </section>
  );
}

function sequenceEntryLabel(query: QueryObject): string {
  const element = query.match?.[0]?.patterns?.[0]?.path?.[0];
  if (element && element.kind === "node") {
    return (element.node.attributive_label || "").trim();
  }
  return "";
}

function sequencePreviewTraversal(query: QueryObject): "single" | "downstream" {
  if (query.read_traversal === "downstream" || query.read_traversal === "network") {
    return "downstream";
  }
  const path = query.match?.[0]?.patterns?.[0]?.path ?? [];
  if (path.some((element) => element.kind === "relationship")) return "downstream";
  return "single";
}

function CreateSequenceActions({
  name,
  groupTitle,
  description,
  loop,
  parameterValues,
  canCreate,
  parametersLoading,
  onSequenceCreated
}: {
  name: string;
  groupTitle: string;
  description: string;
  loop: LoopConfig;
  parameterValues: ReturnType<typeof serializeSequenceParameterValues>;
  canCreate: boolean;
  parametersLoading: boolean;
  onSequenceCreated?: (sequenceId: string) => void;
}) {
  const { state } = useBuilder();
  const { showToast } = useToast();
  const editing = Boolean(state.editSequence);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onCommit() {
    if (!canCreate || parametersLoading) return;
    setBusy(true);
    setError(null);
    try {
      const fields = {
        name: name.trim(),
        groupTitle: groupTitle.trim(),
        description: description.trim(),
        loop,
        parameterValues
      };
      const result =
        editing && state.editSequence
          ? await updateSequencePackage(state, { id: state.editSequence.queryId, ...fields })
          : await saveSequencePackage(state, { id: await connector.generateQueryId(), ...fields });
      if (
        editing &&
        result.wrapLabel &&
        result.wrapLabel !== fields.name &&
        result.wrapRetargeted === false
      ) {
        showToast(
          `title saved. graph label remains ${result.wrapLabel} because the new name is already used.`,
          "info"
        );
      }
      // Refresh the nav and open the sequence in place — no full-page reload, so the
      // active space, panel sizes, and builder context all stay put (no white flash).
      onSequenceCreated?.(result.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : editing ? "save sequence failed" : "create sequence failed");
      setBusy(false);
    }
  }

  const label = editing
    ? busy
      ? "saving…"
      : "save sequence"
    : busy
      ? "creating…"
      : "create sequence";

  return (
    <div className="builderRunActions">
      <div className="builderRunActionsRow">
        <button
          type="button"
          className="btnPrimary"
          data-testid="builder-create-sequence-btn"
          disabled={!canCreate || busy || parametersLoading}
          onClick={onCommit}
        >
          {label}
        </button>
      </div>
      {error ? <p className="builderRunStatus error">{error}</p> : null}
    </div>
  );
}

function BuilderBody({
  onResult,
  onSequenceCreated,
  onNavRefresh,
  seed,
  onSeedConsumed,
  onEditOperationActiveChange,
  exitEditOperationRequest,
  preview
}: {
  onResult?: (result: RunResult) => void;
  onSequenceCreated?: (sequenceId: string) => void;
  onNavRefresh?: () => void;
  seed?: BuilderSeed | null;
  onSeedConsumed?: () => void;
  onEditOperationActiveChange?: (active: boolean) => void;
  exitEditOperationRequest?: number;
  preview?: { query: QueryObject; name?: string; description?: string } | null;
}) {
  const { state, dispatch, createSequenceMode, patchQuery } = useBuilder();
  const { showToast } = useToast();
  const prevCreateSequenceMode = useRef(createSequenceMode);
  const baseWarnings = useMemo(() => builderSelectors.warnings(state), [state]);
  // Captured once on mount: an editSequence seed opens the create-sequence builder pre-loaded
  // from a saved sequence (BuilderPanel is remounted per sequence session, so this is stable).
  const editSeed = seed && seed.kind === "editSequence" ? seed : null;
  const editSessionRef = useRef(Boolean(editSeed));
  const editingSequence = Boolean(state.editSequence);
  const editingSequenceId = state.editSequence?.queryId ?? null;
  const editingOperation = Boolean(state.editOperation);
  const editingOperationId = state.editOperation?.queryId ?? null;
  const [sequenceIdCopied, setSequenceIdCopied] = useState(false);
  const [addNextStep, setAddNextStep] = useState<{ sequenceId: string; fromLabel: string } | null>(
    null
  );

  const copySequenceId = useCallback(async () => {
    if (!editingSequenceId) return;
    try {
      await navigator.clipboard.writeText(editingSequenceId);
      setSequenceIdCopied(true);
      window.setTimeout(() => setSequenceIdCopied(false), 1500);
    } catch {
      setSequenceIdCopied(false);
      showToast("couldn't copy the sequence ID.", "error");
    }
  }, [editingSequenceId, showToast]);

  useEffect(() => {
    onEditOperationActiveChange?.(Boolean(state.editOperation));
  }, [state.editOperation, onEditOperationActiveChange]);

  useEffect(() => {
    if (!exitEditOperationRequest) return;
    dispatch({ type: "EXIT_EDIT_OPERATION" });
  }, [exitEditOperationRequest, dispatch]);

  // Sequences must be a single connected pattern (single entry point for the executor).
  const sequenceWarnings = useMemo(
    () => (createSequenceMode ? sequenceEntryPointWarnings(state.query) : []),
    [createSequenceMode, state.query]
  );
  const [sequenceName, setSequenceName] = useState(() => editSeed?.name ?? "");
  const [sequenceDescription, setSequenceDescription] = useState(() => editSeed?.description ?? "");
  const [sequenceGroupTitle, setSequenceGroupTitle] = useState(() => editSeed?.groupTitle ?? "");
  const [sequenceLoop, setSequenceLoop] = useState<LoopConfig>(DEFAULT_LOOP_CONFIG);
  // The loop pickers offer names the sequence's *steps* publish, which the builder's own
  // QueryObject can't know: a sequence read query is one node plus `-[*]->`, so the chain
  // it traverses only becomes visible once the server composes it.
  const [loopAliases, setLoopAliases] = useState<ExecutionAvailableParameters[]>([]);
  // Cycle count, unknown aliases, and the nesting ban are all graph-level facts only
  // compose can check, so its error is surfaced as a builder warning.
  const [loopComposeError, setLoopComposeError] = useState<string | null>(null);
  const [bindableParameters, setBindableParameters] = useState<ExecutionStepParameter[]>([]);
  const [bindableParametersLoading, setBindableParametersLoading] = useState(false);
  const [sequenceParameterValues, setSequenceParameterValues] = useState<Record<string, string>>(
    {}
  );

  const warnings = useMemo(
    () => [
      ...baseWarnings,
      ...sequenceWarnings,
      ...(loopComposeError ? [loopComposeError] : [])
    ],
    [baseWarnings, sequenceWarnings, loopComposeError]
  );
  const { issueClasses, unmatched: unmatchedWarnings } = useMemo(
    () => partitionWarnings(warnings),
    [warnings]
  );

  // Display names stay unique among sequences (nav / MCP title). The server enforces this
  // across spaces sharing the graph; this is the proactive UI guard. A name that collides
  // with a STEP wrap is still allowed — the title saves and the wrap stays put.
  const takenSequenceNames = useMemo(
    () =>
      new Set(
        state.savedQueries
          .filter(
            (q) =>
              q.kind === "sequence" &&
              q.id !== state.query.id &&
              q.id !== editingSequenceId
          )
          .map((q) => q.name.trim().toLowerCase())
          .filter(Boolean)
      ),
    [state.savedQueries, state.query.id, editingSequenceId]
  );

  const sequenceNameValid = sequenceName.trim().length > 0;
  // Display names stay unique among sequences (nav / MCP title). The sequence's own
  // current title is excluded via takenSequenceNames. A name that collides with a STEP
  // wrap is still allowed — the title saves and the wrap stays put.
  const sequenceNameTaken =
    sequenceNameValid && takenSequenceNames.has(sequenceName.trim().toLowerCase());
  const [sequenceGroupValid, setSequenceGroupValid] = useState(true);

  const takenCatalogNames = useMemo(
    () =>
      catalogNamesTakenForOperationRename({
        rows: state.savedQueries,
        operationId: editingOperationId ?? "",
        wrapLabel: state.editOperation?.wrapLabel ?? "",
        originalName: state.editOperation?.originalName ?? ""
      }),
    [state.savedQueries, editingOperationId, state.editOperation]
  );
  const operationNameValid = state.query.name.trim().length > 0;
  const operationNameTaken =
    editingOperation &&
    operationNameValid &&
    takenCatalogNames.has(state.query.name.trim().toLowerCase());
  const loopWarnings = useMemo(
    () => (createSequenceMode ? loopConfigWarnings(sequenceLoop) : []),
    [createSequenceMode, sequenceLoop]
  );
  const canCreateSequence =
    sequenceNameValid &&
    !sequenceNameTaken &&
    sequenceGroupValid &&
    sequenceWarnings.length === 0 &&
    loopWarnings.length === 0;
  const serializedParameterValues = useMemo(() => {
    // While discovery is in flight (or compose failed on edit), keep whatever the
    // catalog already stored rather than writing `[]` and wiping bindings.
    if (bindableParametersLoading || (editingSequence && loopComposeError)) {
      return serializeSequenceParameterValues(
        Object.entries(sequenceParameterValues).map(([name, value]) => ({ name, value }))
      );
    }
    return serializeSequenceParameterValues(
      bindableParameters.map((parameter) => ({
        name: parameter.name,
        value: sequenceParameterValues[parameter.name] ?? ""
      }))
    );
  }, [
    bindableParameters,
    bindableParametersLoading,
    editingSequence,
    loopComposeError,
    sequenceParameterValues
  ]);

  // Entering create-sequence mode starts a fresh read/STEP query. Skipped for an edit session,
  // where the saved sequence's builder_config is hydrated instead (see the edit effect below).
  useEffect(() => {
    if (!createSequenceMode || editSessionRef.current) return;
    dispatch({ type: "SET_OPERATION", operation: "read" });
    dispatch({ type: "SET_LABEL", label: "STEP" });
    // A sequence is the entry STEP plus the steps that follow it. The read builder
    // leaves this off so an ad-hoc read stays on the matched node.
    patchQuery(setReadTraversal("downstream"));
    setSequenceName("");
    setSequenceDescription("");
    setSequenceGroupTitle("");
    setSequenceLoop(DEFAULT_LOOP_CONFIG);
    setLoopAliases([]);
    setLoopComposeError(null);
    setBindableParameters([]);
    setSequenceParameterValues({});
  }, [createSequenceMode, dispatch, patchQuery]);

  // Edit session: hydrate the builder from the saved sequence's builder_config, or rebuild that
  // snapshot from its Cypher when the row was saved without one. The name/group/description
  // fields are seeded synchronously from the nav summary (above).
  const editSeedNonce = editSeed?.nonce;
  useEffect(() => {
    if (!editSeed) return;
    let cancelled = false;
    connector
      .fetchQueryPackage(editSeed.sequenceId, state.spaceId!)
      .then((pkg) => {
        if (cancelled) return;
        setSequenceLoop(readLoopConfig(pkg.loop_config));
        const bindings = parseSequenceParameterValues(pkg.parameters);
        const next: Record<string, string> = {};
        for (const binding of bindings) {
          next[binding.name] = bindingToInputString(binding.value);
        }
        setSequenceParameterValues(next);
        const config = configForVisualEdit({
          id: pkg.id,
          name: pkg.name,
          operation: pkg.operation,
          cypher: pkg.cypher,
          parameters: pkg.parameters,
          builder_config: pkg.builder_config
        });
        if (config) {
          dispatch({
            type: "ENTER_EDIT_SEQUENCE",
            queryId: editSeed.sequenceId,
            query: config.query,
            runtimeEnabled: config.runtimeEnabled ?? true,
            matchPositions: config.matchPositions
          });
        } else {
          showToast(
            "this sequence's saved cypher can't be opened in the visual builder.",
            "error"
          );
        }
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) onSeedConsumed?.();
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editSeedNonce]);

  // Compose the saved sequence to learn what its steps publish, which is the only source
  // for the loop pickers. Compose also reports the graph-level loop checks (exactly one
  // cycle, known aliases, no nesting) — but against the *saved* config, so editing the
  // type here can't be pre-validated; saving reopens the sequence, which re-runs this.
  useEffect(() => {
    const sequenceId = editSeed?.sequenceId;
    const spaceId = state.spaceId;
    if (!sequenceId || !spaceId) return;
    let cancelled = false;
    setBindableParametersLoading(true);
    composeSequence(sequenceId, spaceId)
      .then((composed) => {
        if (cancelled) return;
        setLoopAliases(composed.package.available_parameters ?? []);
        setBindableParameters(bindableStepParameters(composed.package));
        setLoopComposeError(null);
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setLoopAliases([]);
        setBindableParameters([]);
        setLoopComposeError(
          error instanceof Error ? error.message : "failed to compose this sequence."
        );
      })
      .finally(() => {
        if (!cancelled) setBindableParametersLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [editSeed?.sequenceId, state.spaceId]);

  const entryLabel = sequenceEntryLabel(state.query);
  const previewTraversal = sequencePreviewTraversal(state.query);

  useEffect(() => {
    if (!createSequenceMode || editingSequence || !state.spaceId) return;
    if (!entryLabel) {
      setBindableParameters([]);
      setBindableParametersLoading(false);
      return;
    }
    let cancelled = false;
    setBindableParametersLoading(true);
    previewSequenceParameters({
      spaceId: state.spaceId,
      entryStep: entryLabel,
      traversal: previewTraversal
    })
      .then((data) => {
        if (cancelled) return;
        setBindableParameters((data.parameters ?? []) as ExecutionStepParameter[]);
      })
      .catch(() => {
        if (cancelled) return;
        setBindableParameters([]);
      })
      .finally(() => {
        if (!cancelled) setBindableParametersLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [createSequenceMode, editingSequence, state.spaceId, entryLabel, previewTraversal]);

  useEffect(() => {
    if (prevCreateSequenceMode.current && !createSequenceMode) {
      dispatch({ type: "RESET_BUILDER" });
    }
    prevCreateSequenceMode.current = createSequenceMode;
  }, [createSequenceMode, dispatch]);

  const addNextSeedNonce = seed && seed.kind === "addNextStep" ? seed.nonce : undefined;
  useEffect(() => {
    if (!seed || seed.kind !== "addNextStep") return;
    const spaceId = state.spaceId;
    if (!spaceId) {
      onSeedConsumed?.();
      return;
    }
    let cancelled = false;
    setAddNextStep({ sequenceId: seed.sequenceId, fromLabel: seed.fromLabel });
    dispatch({ type: "EXIT_EDIT_OPERATION" });
    dispatch({ type: "SET_OPERATION", operation: "create" });
    dispatch({ type: "SET_LABEL", label: "STEP" });
    Promise.all([
      connector.fetchGraphNodesByLabel({ spaceId, nodeLabel: "STEP" }),
      connector.generateQueryId()
    ])
      .then(([rows, relationshipId]) => {
        if (cancelled) return;
        const matches = rows.filter((row) => row.attributive_label === seed.fromLabel);
        const row =
          matches.find((item) => (item.sequencial_properties?.query_id || "").trim()) ?? matches[0];
        if (!row) {
          showToast("this sequence's step is missing, so a following step can't be added.", "error");
          setAddNextStep(null);
          return;
        }
        const query = buildAddNextStepQuery({ from: row, relationshipId });
        dispatch({ type: "UPDATE_QUERY", updater: () => query });
        const created = query.match[0]?.patterns[0]?.path[2];
        if (created && created.kind === "node") {
          dispatch({
            type: "SELECT_MATCH_ELEMENT",
            element: { kind: "node", variable: created.node.variable }
          });
        }
      })
      .catch(() => {
        if (!cancelled) {
          showToast("couldn't open the following-step form.", "error");
          setAddNextStep(null);
        }
      })
      .finally(() => {
        if (!cancelled) onSeedConsumed?.();
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [addNextSeedNonce]);

  // A STEP node clicked in the sequence visualizer asks the builder to load it. A custom-endpoint
  // STEP opens the update STEP flow with that node as the match clause's initial node; an
  // operation-backed STEP (sequencial_properties carry a query_id) opens the locked edit-operation
  // view, hydrated from the saved query's builder_config or, when that snapshot is missing, from
  // its Cypher. `nonce` keys the effect so the same target can be re-applied.
  const seedNonce = seed?.nonce;
  useEffect(() => {
    if (!seed || seed.kind !== "stepNode") return;
    const spaceId = state.spaceId;
    if (!spaceId) {
      onSeedConsumed?.();
      return;
    }
    let cancelled = false;
    connector
      .fetchGraphNodesByLabel({ spaceId, nodeLabel: "STEP" })
      .then(async (rows) => {
        if (cancelled) return;
        // Prefer an operation-backed node when duplicates share a label (legacy non-idempotent
        // wraps could leave an orphan endpoint node alongside the real one).
        const matches = rows.filter((r) => r.attributive_label === seed.attributiveLabel);
        const row =
          matches.find((r) => (r.sequencial_properties?.query_id || "").trim()) ?? matches[0];
        if (!row) return;
        const queryId = (row.sequencial_properties?.query_id || "").trim();
        if (queryId) {
          // Operation-backed STEP: reload the saved operation into the locked edit view.
          const pkg = await connector.fetchQueryPackage(queryId, state.spaceId!);
          if (cancelled) return;
          const config = configForVisualEdit({
            id: queryId,
            name: pkg.name,
            operation: pkg.operation,
            cypher: pkg.cypher,
            parameters: pkg.parameters,
            builder_config: pkg.builder_config
          });
          if (config) {
            dispatch({
              type: "ENTER_EDIT_OPERATION",
              queryId,
              query: { ...config.query, id: queryId, name: pkg.name || config.query.name },
              runtimeEnabled: config.runtimeEnabled ?? true,
              matchPositions: config.matchPositions,
              originalName: (pkg.name || config.query.name || "").trim(),
              wrapLabel: seed.attributiveLabel
            });
          } else {
            showToast(
              "this operation's saved cypher can't be opened in the visual builder.",
              "error"
            );
          }
        } else {
          // Custom-endpoint STEP: load it into a fresh update STEP flow.
          dispatch({ type: "EXIT_EDIT_OPERATION" });
          dispatch({ type: "SET_OPERATION", operation: "update" });
          dispatch({ type: "SET_LABEL", label: "STEP" });
          patchQuery(
            loadStepNodeIntoQuery(row, { clauseIndex: 0, patternIndex: 0, pathIndex: 0 })
          );
        }
      })
      .catch(() => undefined)
      .finally(() => {
        // Mark the seed consumed so it is not re-applied if the builder later remounts.
        if (!cancelled) onSeedConsumed?.();
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seedNonce]);

  // A POINTS_TO relationship clicked in the sequence visualizer asks the builder to load it. The
  // builder can't show a relationship on its own, so we open the update-STEP flow with the full
  // `(start)-[rel]->(end)` path: resolve the start node + the outgoing edge (which pins the end
  // node and carries the relationship's stored guard condition), then load all three. `nonce`
  // keys the effect so the same target can be re-applied.
  const relSeedNonce = seed && seed.kind === "stepRelationship" ? seed.nonce : undefined;
  useEffect(() => {
    if (!seed || seed.kind !== "stepRelationship") return;
    const spaceId = state.spaceId;
    if (!spaceId) {
      onSeedConsumed?.();
      return;
    }
    let cancelled = false;
    Promise.all([
      connector.fetchGraphNodesByLabel({ spaceId, nodeLabel: "STEP" }),
      connector.fetchGraphStepOutgoing({
        spaceId,
        attributiveLabel: seed.startAttributiveLabel
      })
    ])
      .then(([rows, edges]) => {
        if (cancelled) return;
        const startRow = rows.find((r) => r.attributive_label === seed.startAttributiveLabel);
        const edge = edges.find((e) => e.rel_id === seed.relationshipId);
        if (!startRow || !edge) {
          showToast("couldn't resolve this relationship for editing.", "error");
          return;
        }
        const targetRow = rows.find((r) => r.attributive_label === edge.target_attributive_label);
        dispatch({ type: "ENTER_EDIT_STEP_RELATIONSHIP" });
        patchQuery(
          loadStepRelationshipIntoQuery(startRow, edge, targetRow, {
            clauseIndex: 0,
            patternIndex: 0
          })
        );
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) onSeedConsumed?.();
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [relSeedNonce]);

  // Load reference data once on mount.
  useEffect(() => {
    loadSavedQueries(state.spaceId, dispatch);

    // Regex patterns power string-format validation in property editors. Served by
    // the authenticated /api/regex route (not the instance-admin-only /api/db editor).
    fetch("/api/regex")
      .then((res) => (res.ok ? res.json() : { patterns: [] }))
      .then((data: { patterns?: Array<{ name?: string; regex?: string | null }> }) => {
        const rows = (data.patterns || []).map((r) => ({
          name: String(r.name || ""),
          regex: r.regex ?? null
        }));
        regexValidator.setPatterns(rows);
        dispatch({ type: "SET_REGEX_PATTERNS", patterns: rows });
      })
      .catch(() => undefined);
  }, [dispatch]);

  useEffect(() => {
    if (!state.spaceId) {
      dispatch({ type: "SET_SPACE_LABELS", labels: [] });
      dispatch({ type: "SET_SPACE_GROUPS", groups: [] });
      dispatch({ type: "SET_SPACE_DEV_MODE", value: false });
      return;
    }
    let cancelled = false;
    connector
      .fetchSpaceLabels(state.spaceId)
      .then((labels) => {
        if (!cancelled) dispatch({ type: "SET_SPACE_LABELS", labels });
      })
      .catch(() => undefined);
    connector
      .fetchSpaceGroups(state.spaceId)
      .then((groups) => {
        if (!cancelled) dispatch({ type: "SET_SPACE_GROUPS", groups });
      })
      .catch(() => undefined);
    fetchSpaceRecord(state.spaceId)
      .then((record) => {
        if (!cancelled) dispatch({ type: "SET_SPACE_DEV_MODE", value: Boolean(record.dev_mode) });
      })
      .catch(() => {
        if (!cancelled) dispatch({ type: "SET_SPACE_DEV_MODE", value: false });
      });
    return () => {
      cancelled = true;
    };
  }, [state.spaceId, dispatch]);

  // Space table endpoint column → default for STEP custom-endpoint fields (legacy form parity).
  useEffect(() => {
    if (!state.spaceId) {
      dispatch({ type: "SET_SPACE_DEFAULT_ENDPOINT", endpoint: "" });
      return;
    }
    let cancelled = false;
    connector
      .fetchSpaceConnections(state.spaceId)
      .then((conn) => {
        if (!cancelled) {
          dispatch({
            type: "SET_SPACE_DEFAULT_ENDPOINT",
            endpoint: (conn.endpoint ?? "").trim()
          });
        }
      })
      .catch(() => {
        if (!cancelled) dispatch({ type: "SET_SPACE_DEFAULT_ENDPOINT", endpoint: "" });
      });
    return () => {
      cancelled = true;
    };
  }, [state.spaceId, dispatch]);

  // Re-entering edit clears field checks. A parent re-render hands this panel a new
  // object with the same query, which restarted the attributive_label probe and left
  // "checking…" above that field. Apply a preview only when its content changes.
  const previewSignature = preview
    ? JSON.stringify({
        sequence: createSequenceMode,
        name: preview.name ?? "",
        description: preview.description ?? "",
        query: preview.query
      })
    : "";
  const appliedPreview = useRef("");
  const previewRef = useRef(preview);
  previewRef.current = preview;
  useEffect(() => {
    if (!previewSignature) {
      appliedPreview.current = "";
      return;
    }
    if (appliedPreview.current === previewSignature) return;
    appliedPreview.current = previewSignature;
    const current = previewRef.current;
    if (!current) return;
    if (current.name) setSequenceName(current.name);
    if (current.description) setSequenceDescription(current.description);
    if (createSequenceMode) {
      dispatch({
        type: "ENTER_EDIT_SEQUENCE",
        queryId: "preview",
        query: current.query,
        runtimeEnabled: true
      });
      return;
    }
    dispatch({
      type: "ENTER_EDIT_OPERATION",
      queryId: "preview",
      query: current.query,
      runtimeEnabled: true,
      originalName: current.name
    });
  }, [previewSignature, createSequenceMode, dispatch]);

  return (
    <div className={["builderRoot", preview ? "previewLocked" : "", ...issueClasses].filter(Boolean).join(" ")}>
      <fieldset className="builderFormFieldset">
        {createSequenceMode || editingOperation ? (
          <div className="builderHeadRow">
            <h1 className="builderPanelTitle">
              {createSequenceMode ? (editingSequence ? "edit sequence" : "create a sequence") : "edit step"}
            </h1>
            {editingSequence && editingSequenceId ? (
              <button
                type="button"
                className="builderTinyBtn"
                onClick={() => void copySequenceId()}
              >
                {sequenceIdCopied ? "copied" : "copy sequence ID"}
              </button>
            ) : null}
          </div>
        ) : null}

        {createSequenceMode ? (
          <CreateSequenceFields
            name={sequenceName}
            onName={setSequenceName}
            description={sequenceDescription}
            onDescription={setSequenceDescription}
            onGroupTitle={setSequenceGroupTitle}
            onGroupValid={setSequenceGroupValid}
            existingGroups={state.spaceGroups}
            disabled={false}
            nameValid={sequenceNameValid}
            nameTaken={sequenceNameTaken}
            groupValid={sequenceGroupValid}
            initialGroup={editSeed?.groupTitle ?? ""}
            editing={editingSequence}
            loopType={sequenceLoop.type}
            onLoopType={(type) => setSequenceLoop((current) => ({ ...current, type }))}
          />
        ) : null}

        {editingOperation ? (
          <div className="builderField" data-pin-target="name">
            <div className="createSequenceLabelRow">
              <label>step name</label>
              {!operationNameValid ? (
                <span className="createSequenceRequired">required</span>
              ) : operationNameTaken ? (
                <span className="createSequenceRequired">already used</span>
              ) : null}
            </div>
            <input
              value={state.query.name}
              placeholder="step name"
              data-testid="builder-operation-name"
              data-pin-target={state.query.name}
              onChange={(e) =>
                dispatch({ type: "SET_NAME", name: sanitizeAttributiveLabelInput(e.target.value) })
              }
              onBlur={(e) =>
                dispatch({ type: "SET_NAME", name: finalizeAttributiveLabelInput(e.target.value) })
              }
            />
            <span className="createSequenceHint">
              workspace title shared with the one-step sequence in the nav. the graph label
              updates only when this name is not already used by another STEP or SCHEMA, and no
              multi-step sequence still matches the current wrap.
            </span>
          </div>
        ) : null}

        {createSequenceMode ? (
          <SequenceLoopFields
            loop={sequenceLoop}
            onLoop={setSequenceLoop}
            disabled={false}
            availableParameters={loopAliases}
            unsaved={!editingSequence}
            warnings={loopWarnings}
          />
        ) : null}

        {createSequenceMode ? (
          <SequenceParameterValues
            parameters={bindableParameters}
            values={sequenceParameterValues}
            onChange={(name, raw) =>
              setSequenceParameterValues((current) => ({ ...current, [name]: raw }))
            }
            loading={bindableParametersLoading}
            waitingForEntry={!entryLabel}
          />
        ) : null}

        <QueryCard />

        {createSequenceMode ? null : <AdvancedOptions />}

        {unmatchedWarnings.length > 0 ? (
          <div className="builderWarnings">
            <strong>warnings</strong>
            <ul>
              {unmatchedWarnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {warnings.length === 0 && state.spaceDevMode ? (
          <LivePreview
            createSequenceMode={createSequenceMode}
            sequenceName={sequenceName}
            sequenceGroupTitle={sequenceGroupTitle}
            sequenceParameterValues={serializedParameterValues}
          />
        ) : null}
      </fieldset>

      {preview ? null : createSequenceMode ? (
        <CreateSequenceActions
          name={sequenceName}
          groupTitle={sequenceGroupTitle}
          description={sequenceDescription}
          loop={sequenceLoop}
          parameterValues={serializedParameterValues}
          canCreate={canCreateSequence}
          parametersLoading={bindableParametersLoading}
          onSequenceCreated={onSequenceCreated}
        />
      ) : state.editOperation ? (
        <EditOperationActions
          onNavRefresh={onNavRefresh}
          nameValid={operationNameValid}
          nameTaken={Boolean(operationNameTaken)}
        />
      ) : (
        <>
          <MutationRunActions
            onResult={onResult}
            onSequenceCreated={onSequenceCreated}
            addNextStepSequenceId={addNextStep?.sequenceId ?? null}
            addNextStepFromLabel={addNextStep?.fromLabel ?? null}
            onAddNextStepDone={() => setAddNextStep(null)}
          />
          <QueryRunActions
            onResult={onResult}
            onQueriesReload={() => loadSavedQueries(state.spaceId, dispatch)}
            onSequenceCreated={onSequenceCreated}
            onNavRefresh={onNavRefresh}
          />
        </>
      )}
    </div>
  );
}

export function BuilderPanel({
  spaceId,
  onResult,
  createSequenceMode = false,
  onSequenceCreated,
  onNavRefresh,
  seed,
  onSeedConsumed,
  onEditOperationActiveChange,
  exitEditOperationRequest,
  flows = null,
  preview = null
}: {
  spaceId: string | null;
  onResult?: (result: RunResult) => void;
  createSequenceMode?: boolean;
  onSequenceCreated?: (sequenceId: string) => void;
  onNavRefresh?: () => void;
  seed?: BuilderSeed | null;
  onSeedConsumed?: () => void;
  onEditOperationActiveChange?: (active: boolean) => void;
  exitEditOperationRequest?: number;
  flows?: string[] | null;
  preview?: { query: QueryObject; name?: string; description?: string } | null;
}) {
  return (
    <BuilderProvider
      key={spaceId ?? "no-space"}
      spaceId={spaceId}
      createSequenceMode={createSequenceMode}
      flows={flows}
    >
      <BuilderBody
        onResult={onResult}
        onSequenceCreated={onSequenceCreated}
        onNavRefresh={onNavRefresh}
        seed={seed}
        onSeedConsumed={onSeedConsumed}
        onEditOperationActiveChange={onEditOperationActiveChange}
        exitEditOperationRequest={exitEditOperationRequest}
        preview={preview}
      />
    </BuilderProvider>
  );
}
