import { useEffect, useState } from "react";
import {
  callStepWarnings,
  defaultOperationEvaluation,
  formatStepBodyJson,
  HTTP_DEFAULT_TIMEOUT_SECONDS,
  operationStepWarnings,
  chanceStepWarnings,
  defaultChanceStep,
  validateStepBodyJson,
  waitStepWarnings,
  type OperationEvaluation,
  type WaitMode
} from "@pona-flow/authoring";
import { useBuilder } from "../../../state/builder/BuilderContext";
import { stepCreateReferencesExistingNode } from "../../../state/builder/cardReset";
import type {
  HttpMethod,
  NodePattern,
  SequencialProperties,
  StepResponseParameter,
  StepType
} from "../../../state/builder/types";
import { fetchEvents } from "../../../services/api";
import type { EventSummary } from "../../../state/types";
import { FieldLabel } from "../FieldTip";
import { SegmentToggle } from "../SegmentToggle";
import { DurationField } from "./DurationField";
import { StepBodyEditor } from "./StepBodyEditor";
import { StepResponseParametersSection } from "./StepResponseParametersSection";
import { OperationStepConfig } from "./OperationStepConfig";
import { ChanceStepConfig } from "./ChanceStepConfig";

const HTTP_METHODS: HttpMethod[] = ["GET", "POST", "PUT", "PATCH", "DELETE"];

function formatHeadersJson(headers: Record<string, unknown> | undefined): string {
  if (!headers || Object.keys(headers).length === 0) return "";
  try {
    return JSON.stringify(headers, null, 2);
  } catch {
    return "";
  }
}

/** Prefer an explicit endpoint; otherwise use the space table default (if any). */
function resolveStepEndpoint(current: string | undefined, spaceDefault: string): string {
  const trimmed = (current ?? "").trim();
  if (trimmed) return trimmed;
  return (spaceDefault ?? "").trim();
}

function mergeSequencialProperties(
  sp: SequencialProperties,
  spaceDefaultEndpoint: string,
  patch: Partial<SequencialProperties>
): SequencialProperties {
  return {
    ...sp,
    ...patch,
    endpoint: resolveStepEndpoint(
      patch.endpoint !== undefined ? patch.endpoint : sp.endpoint,
      spaceDefaultEndpoint
    )
  };
}

interface CallRetryFieldsProps {
  sp: SequencialProperties;
  timeoutDefault: number;
  warnings: string[];
  onCommit: (patch: Partial<SequencialProperties>) => void;
}

function CallRetryFields({ sp, timeoutDefault, warnings, onCommit }: CallRetryFieldsProps) {
  return (
    <>
      <div className="builderInlineRow">
        <DurationField
          label="timeout"
          allowParameter
          testId="builder-call-timeout"
          value={sp.timeout_seconds ?? timeoutDefault}
          hint="how long this call may run before it fails. failure publishes ok=false (HTTP also publishes status) for edge conditions, and retries if attempts remain."
          onChange={(next) => onCommit({ timeout_seconds: next })}
        />
        <DurationField
          label="retry backoff"
          allowParameter
          testId="builder-call-backoff"
          value={sp.backoff_seconds ?? 0}
          hint="wait between retries. 0 retries immediately; longer values park the run until the scheduler wakes it."
          onChange={(next) => onCommit({ backoff_seconds: next })}
        />
        <div className="builderField">
          <FieldLabel tip="includes the first try. after the last failure the walk continues with ok=false so an edge can escalate.">
            max attempts
          </FieldLabel>
          <input
            type="number"
            min={1}
            max={20}
            data-testid="builder-call-max-attempts"
            value={sp.max_attempts ?? 1}
            onChange={(e) => {
              const n = Number(e.target.value);
              if (!Number.isFinite(n)) return;
              onCommit({ max_attempts: Math.trunc(n) });
            }}
          />
        </div>
      </div>
      {warnings.length > 0 ? (
        <span className="builderCheckMsg error">{warnings[0]}</span>
      ) : null}
    </>
  );
}

interface StepSequencialConfigProps {
  node: NodePattern;
  onPatch: (patch: Partial<NodePattern>) => void;
  bodyCheckKey?: string;
}

export function StepSequencialConfig({
  node,
  onPatch,
  bodyCheckKey
}: StepSequencialConfigProps) {
  const { state, dispatch } = useBuilder();
  const highlightParameters = !stepCreateReferencesExistingNode(state.query);
  const sp: SequencialProperties = node.sequencial_properties ?? {};
  const stepType: StepType =
    sp.step_type === "code"
      ? "code"
      : sp.step_type === "wait"
        ? "wait"
        : sp.step_type === "join"
          ? "join"
          : sp.step_type === "operation"
            ? "operation"
            : sp.step_type === "chance"
              ? "chance"
              : "http";
  const waitMode: WaitMode =
    sp.wait_mode === "until" || sp.wait_mode === "event" ? sp.wait_mode : "duration";

  const [bodyRaw, setBodyRaw] = useState(() => formatStepBodyJson(sp.body));
  const [headersRaw, setHeadersRaw] = useState(() => formatHeadersJson(sp.headers));
  const [headersError, setHeadersError] = useState<string | null>(null);
  const [events, setEvents] = useState<EventSummary[]>([]);
  const [eventsLoadError, setEventsLoadError] = useState<string | null>(null);

  function reportCheck(result: { valid: boolean; message: string }) {
    if (!bodyCheckKey) return;
    dispatch({
      type: "SET_CHECK",
      key: bodyCheckKey,
      check: result.valid
        ? { status: "ok", message: result.message }
        : { status: "error", message: result.message }
    });
  }

  function reportBodyCheck(raw: string) {
    const result = validateStepBodyJson(raw);
    reportCheck(result);
    return result;
  }

  function commitSequencial(patch: Partial<SequencialProperties>) {
    onPatch({
      sequencial_properties: mergeSequencialProperties(sp, state.spaceDefaultEndpoint, patch)
    });
  }

  function commitBodyRaw(raw: string) {
    const result = reportBodyCheck(raw);
    if (result.valid) {
      commitSequencial({ body: result.value ?? {} });
    }
  }

  function commitHeadersRaw(raw: string) {
    const trimmed = raw.trim();
    if (!trimmed) {
      setHeadersError(null);
      commitSequencial({ headers: {} });
      return;
    }
    try {
      const parsed = JSON.parse(trimmed);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
        setHeadersError("headers must be a JSON object.");
        return;
      }
      setHeadersError(null);
      commitSequencial({ headers: parsed as Record<string, unknown> });
    } catch {
      setHeadersError("invalid JSON.");
    }
  }

  function setResponseParameters(response_parameters: StepResponseParameter[]) {
    // Keep the editing buffer intact (including in-progress empty rows) so the
    // "+ ADD RESPONSE PARAMETER" button can grow the list and users can type
    // freely. Trimming/dropping empty rows happens at serialize time
    // (composer `normalizeStepResponseParameters`), not on every keystroke.
    commitSequencial({
      response_parameters: response_parameters.length > 0 ? response_parameters : undefined
    });
  }

  const endpointValue = resolveStepEndpoint(sp.endpoint, state.spaceDefaultEndpoint);

  // Apply the space default endpoint when the field is still empty (HTTP steps only).
  useEffect(() => {
    if (stepType !== "http") return;
    const spaceEp = (state.spaceDefaultEndpoint ?? "").trim();
    if (!spaceEp || (sp.endpoint ?? "").trim()) return;
    commitSequencial({ endpoint: spaceEp, body: sp.body ?? {} });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.spaceDefaultEndpoint, stepType]);

  useEffect(() => {
    if (stepType !== "http") return;
    const formatted = formatStepBodyJson(sp.body);
    setBodyRaw(formatted);
    reportBodyCheck(formatted);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sp.body, stepType]);

  useEffect(() => {
    setHeadersRaw(formatHeadersJson(sp.headers));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sp.headers]);

  useEffect(() => {
    if (stepType !== "code") return;
    reportCheck({
      valid: false,
      message: "code-execution STEPs are no longer supported."
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stepType]);

  useEffect(() => {
    if (stepType !== "wait") return;
    const warnings = waitStepWarnings({ ...sp, step_type: "wait" });
    reportCheck({
      valid: warnings.length === 0,
      message: warnings[0] ?? "valid"
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    stepType,
    waitMode,
    sp.wait_duration_seconds,
    sp.wait_until,
    sp.wait_event_id
  ]);

  useEffect(() => {
    if (stepType !== "operation") return;
    const warnings = operationStepWarnings({
      ...sp,
      step_type: "operation",
      operation_evaluation: sp.operation_evaluation?.groups
        ? sp.operation_evaluation
        : defaultOperationEvaluation()
    });
    reportCheck({
      valid: warnings.length === 0,
      message: warnings[0] ?? "valid"
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stepType, sp.operation_evaluation, sp.operation_assignments]);

  useEffect(() => {
    if (stepType !== "chance") return;
    const warnings = chanceStepWarnings({
      ...sp,
      step_type: "chance",
      ...defaultChanceStep(),
      ...sp
    });
    reportCheck({
      valid: warnings.length === 0,
      message: warnings[0] ?? "valid"
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    stepType,
    sp.chance_mode,
    sp.chance_name,
    sp.chance_collision,
    sp.chance_count,
    sp.chance_sides,
    sp.chance_percent
  ]);

  useEffect(() => {
    if (stepType !== "wait" || !state.spaceId) return;
    let cancelled = false;
    setEventsLoadError(null);
    fetchEvents(state.spaceId)
      .then((list) => {
        if (cancelled) return;
        setEvents(list);
      })
      .catch((err) => {
        if (cancelled) return;
        setEventsLoadError(err instanceof Error ? err.message : "could not load events.");
        setEvents([]);
      });
    return () => {
      cancelled = true;
    };
  }, [stepType, state.spaceId]);

  function switchStepType(next: StepType) {
    if (next === stepType) return;
    if (next === "wait") {
      commitSequencial({ step_type: "wait", wait_mode: waitMode || "duration" });
      return;
    }
    if (next === "join") {
      commitSequencial({ step_type: "join" });
      return;
    }
    if (next === "operation") {
      commitSequencial({
        step_type: "operation",
        operation_evaluation: sp.operation_evaluation ?? defaultOperationEvaluation(),
        operation_assignments: sp.operation_assignments ?? []
      });
      return;
    }
    if (next === "chance") {
      commitSequencial({
        step_type: "chance",
        ...defaultChanceStep(),
        chance_mode: sp.chance_mode ?? "percent",
        chance_name: sp.chance_name ?? "chance",
        chance_collision: sp.chance_collision ?? "overwrite",
        chance_count: sp.chance_count ?? 1,
        chance_sides: sp.chance_sides ?? 20,
        chance_percent: sp.chance_percent ?? 30
      });
      return;
    }
    commitSequencial({ step_type: next });
  }

  const bodyCheck = bodyCheckKey ? state.checks[bodyCheckKey] : undefined;
  const waitWarnings = stepType === "wait" ? waitStepWarnings({ ...sp, step_type: "wait" }) : [];
  const operationEvaluation: OperationEvaluation = sp.operation_evaluation?.groups
    ? sp.operation_evaluation
    : defaultOperationEvaluation();
  const callWarnings = stepType === "http" ? callStepWarnings({ ...sp, step_type: stepType }) : [];
  const selectedWaitEvent = events.find((event) => event.id === (sp.wait_event_id ?? "").trim());
  const waitEventAlsoTargetsThis =
    Boolean(state.query.id) &&
    Boolean(selectedWaitEvent?.sequences?.includes(state.query.id));

  function isoToDatetimeLocal(iso: string): string {
    const trimmed = iso.trim();
    if (!trimmed || trimmed.startsWith("$")) return trimmed;
    const date = new Date(trimmed);
    if (Number.isNaN(date.getTime())) return trimmed;
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function datetimeLocalToIso(raw: string): string {
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("$")) return trimmed;
    const date = new Date(trimmed);
    if (Number.isNaN(date.getTime())) return trimmed;
    return date.toISOString();
  }

  return (
    <div className="builderBlock">
      {stepType === "code" ? (
        <div className="builderField">
          <p className="muted">
            this STEP was a code-execution step, which is no longer supported. convert it to an HTTP request, or delete it.
          </p>
          <button type="button" onClick={() => switchStepType("http")}>
            convert to HTTP request
          </button>
        </div>
      ) : (
        <>
          <div className="builderField builderSegmentField">
            <label id="builder-step-type-label">step type</label>
            <SegmentToggle
              labelledBy="builder-step-type-label"
              value={stepType}
              testId="builder-step-type"
              options={[
                { value: "http", label: "request" },
                { value: "wait", label: "wait" },
                { value: "join", label: "join" },
                { value: "operation", label: "operation" },
                { value: "chance", label: "chance" }
              ]}
              onChange={switchStepType}
            />
          </div>
          {stepType === "wait" ? (
            <>
              <div className="builderField builderSegmentField">
                <label id="builder-wait-mode-label">wait for</label>
                {waitWarnings.length > 0 ? (
                  <span className="builderCheckMsg error">{waitWarnings[0]}</span>
                ) : null}
                <SegmentToggle
                  labelledBy="builder-wait-mode-label"
                  value={waitMode}
                  testId="builder-wait-mode"
                  options={[
                    { value: "duration", label: "duration" },
                    { value: "until", label: "until" },
                    { value: "event", label: "event" }
                  ]}
                  onChange={(mode) => commitSequencial({ wait_mode: mode })}
                />
              </div>
              {waitMode === "duration" ? (
                <DurationField
                  label="duration"
                  allowParameter
                  testId="builder-wait-duration"
                  value={sp.wait_duration_seconds ?? 0}
                  hint="the run parks and resumes after this delay. $parameter values are seconds."
                  onChange={(next) => commitSequencial({ wait_duration_seconds: next })}
                />
              ) : null}
              {waitMode === "until" ? (
                <div className="builderField">
                  <label>until</label>
                  <input
                    type="datetime-local"
                    data-testid="builder-wait-until"
                    value={isoToDatetimeLocal(String(sp.wait_until ?? ""))}
                    onChange={(e) =>
                      commitSequencial({ wait_until: datetimeLocalToIso(e.target.value) })
                    }
                  />
                  <span className="createSequenceHint">
                    iso datetime. a $parameter is also allowed below.
                  </span>
                  <input
                    className="builderMono"
                    placeholder="$wake_at"
                    value={
                      String(sp.wait_until ?? "").trim().startsWith("$")
                        ? String(sp.wait_until)
                        : ""
                    }
                    onChange={(e) => commitSequencial({ wait_until: e.target.value })}
                  />
                </div>
              ) : null}
              {waitMode === "event" ? (
                <div className="builderField">
                  <label>
                    event
                    {eventsLoadError ? (
                      <span className="builderCheckMsg error">{eventsLoadError}</span>
                    ) : null}
                  </label>
                  <select
                    data-testid="builder-wait-event"
                    value={sp.wait_event_id ?? ""}
                    onChange={(e) => commitSequencial({ wait_event_id: e.target.value })}
                  >
                    <option value="" disabled>
                      select an event
                    </option>
                    {events.map((event) => (
                      <option key={event.id} value={event.id}>
                        {event.name} ({event.type})
                      </option>
                    ))}
                  </select>
                  <span className="createSequenceHint">
                    the run parks until this event fires. time and external events both work.
                  </span>
                  {waitEventAlsoTargetsThis ? (
                    <span className="builderCheckMsg error">
                      this sequence is also a target of that event, so a fire would start a new
                      run and resume this waiter.
                    </span>
                  ) : null}
                </div>
              ) : null}
            </>
          ) : stepType === "join" ? (
            <p className="createSequenceHint">
              a join continues only after every inbound arm that actually ran has finished.
              draw the arms into this step; the outgoing edge is what happens next. unused
              conditional branches do not block it. arms still run one at a time — this is a
              meeting point, not parallel execution.
            </p>
          ) : stepType === "operation" ? (
            <OperationStepConfig
              evaluation={operationEvaluation}
              assignments={sp.operation_assignments ?? []}
              onChange={commitSequencial}
            />
          ) : stepType === "chance" ? (
            <ChanceStepConfig sp={sp} onChange={commitSequencial} />
          ) : (
            <>
              <div className="builderField" data-issue="step-endpoint">
                <FieldLabel tip="URL this step calls. $parameter tokens are allowed.">endpoint</FieldLabel>
                <input
                  className="builderMono"
                  placeholder={state.spaceDefaultEndpoint.trim() || "https://api.example.com/webhook"}
                  value={endpointValue}
                  onChange={(e) => commitSequencial({ endpoint: e.target.value, body: sp.body ?? {} })}
                />
              </div>
              <div className="builderField">
                <FieldLabel>method</FieldLabel>
                <select
                  value={sp.method ?? "POST"}
                  onChange={(e) => commitSequencial({ method: e.target.value as HttpMethod })}
                >
                  {HTTP_METHODS.map((method) => (
                    <option key={method} value={method}>
                      {method}
                    </option>
                  ))}
                </select>
              </div>
              <div className="builderField">
                <FieldLabel tip="JSON object. $parameter and $secret.NAME tokens are resolved when the request runs.">
                  headers
                </FieldLabel>
                {headersError ? <span className="builderCheckMsg error">{headersError}</span> : null}
                <input
                  className="builderMono"
                  placeholder='{"Authorization": "Bearer $token"}'
                  value={headersRaw}
                  onChange={(e) => {
                    setHeadersRaw(e.target.value);
                    commitHeadersRaw(e.target.value);
                  }}
                />
              </div>
              <div className="builderField" data-issue="step-body">
                <FieldLabel tip="JSON body sent with the request. $parameter tokens become run values.">
                  body
                </FieldLabel>
                {bodyCheck &&
                (bodyCheck.status === "error" ||
                  bodyCheck.status === "duplicate" ||
                  bodyCheck.status === "checking") ? (
                  <span className={`builderCheckMsg ${bodyCheck.status}`}>{bodyCheck.message}</span>
                ) : null}
                <StepBodyEditor
                  value={bodyRaw}
                  readOnly={false}
                  highlightParameters={highlightParameters}
                  parameters={state.query.parameters}
                  placeholder='{"key": "$paramName"}'
                  onChange={(raw) => {
                    setBodyRaw(raw);
                    commitBodyRaw(raw);
                  }}
                  onBlur={() => {
                    const result = reportBodyCheck(bodyRaw);
                    if (result.valid) {
                      setBodyRaw(formatStepBodyJson(result.value));
                    }
                  }}
                />
              </div>
              <CallRetryFields
                sp={sp}
                timeoutDefault={HTTP_DEFAULT_TIMEOUT_SECONDS}
                warnings={callWarnings}
                onCommit={commitSequencial}
              />
            </>
          )}
        </>
      )}

      {stepType === "wait" || stepType === "join" || stepType === "operation" || stepType === "chance" ? null : (
        <StepResponseParametersSection
          items={sp.response_parameters ?? []}
          onChange={setResponseParameters}
        />
      )}
    </div>
  );
}
