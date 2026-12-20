import { useState } from "react";
import type { RunResult } from "../../state/builder/types";
import { formatRunValue, passLabel } from "../../state/runResult";
import { GraphView } from "./GraphView";
import "./results.css";

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function TableView({ result }: { result: RunResult }) {
  const columns = result.columns ?? [];
  const rows = result.rows ?? [];
  if (rows.length === 0) return <p className="resultEmpty">No rows returned.</p>;
  return (
    <div className="resultTableWrap">
      <table className="resultTable">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c}>{formatCell(row[c])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SummaryView({ result }: { result: RunResult }) {
  const summary = result.summary ?? {};
  const counters = (summary.counters as Record<string, unknown>) ?? {};
  const entries = Object.entries(counters);
  const hasChanges = entries.some(([, v]) => Number(v) > 0);

  if (!hasChanges) {
    return (
      <div className="resultSummary">
        <p className="resultEmpty">No results to display.</p>
      </div>
    );
  }

  return (
    <div className="resultSummary">
      <p>Operation completed.</p>
      <table className="resultTable">
        <tbody>
          {entries.map(([k, v]) => (
            <tr key={k}>
              <td>{k}</td>
              <td>{formatCell(v)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function formatResponseBody(result: RunResult): string {
  const body = (result.response ?? "").trim();
  if (body) {
    try {
      return JSON.stringify(JSON.parse(body), null, 2);
    } catch {
      return body;
    }
  }
  if (result.error) return result.error;
  return "No response body returned.";
}

function RunValuesView({ result }: { result: RunResult }) {
  const resolved = result.resolved ?? {};
  const values = Object.entries(resolved);
  const executed = result.executed ?? [];
  const passCount = result.passCount ?? 0;
  const executedCount = result.executedCount ?? executed.length;
  const succeeded = result.ok !== false;

  return (
    <div className="resultRun" data-testid="result-run">
      <div className={`resultResponseStatus ${succeeded ? "ok" : "error"}`}>
        <span className="resultResponseBadge">{succeeded ? "Success" : "Failed"}</span>
        {passCount > 0 ? (
          <span className="resultRunPasses" data-testid="result-pass-count">
            {passCount === 1 ? "1 pass" : `${passCount} passes`}
          </span>
        ) : null}
      </div>

      <div data-testid="result-run-values">
        <h2 className="resultRunHeading">run values</h2>
        {values.length === 0 ? (
          <p className="resultEmpty">No run values.</p>
        ) : (
          <div className="resultTableWrap">
            <table className="resultTable">
              <thead>
                <tr>
                  <th>name</th>
                  <th>value</th>
                </tr>
              </thead>
              <tbody>
                {values.map(([name, value]) => (
                  <tr key={name}>
                    <td>{name}</td>
                    <td>{formatRunValue(value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div data-testid="result-executed-steps">
        <h2 className="resultRunHeading">executed steps</h2>
        {executed.length === 0 ? (
          <p className="resultEmpty">No executed steps.</p>
        ) : (
          <div className="resultTableWrap">
            <table className="resultTable">
              <thead>
                <tr>
                  <th>pass</th>
                  <th>step</th>
                  <th>kind</th>
                </tr>
              </thead>
              <tbody>
                {executed.map((step, index) => (
                  <tr key={`${step.step_id}-${step.iteration ?? "once"}-${index}`}>
                    <td>{passLabel(step.iteration) || "—"}</td>
                    <td>{step.step_id}</td>
                    <td>{step.kind || ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {executedCount > executed.length ? (
          <p className="resultEmpty">
            showing {executed.length} of {executedCount} executed steps
          </p>
        ) : null}
      </div>
    </div>
  );
}

function ResponseView({ result }: { result: RunResult }) {
  const succeeded = result.ok !== false && !result.error;
  const statusLabel =
    typeof result.status === "number" && result.status > 0
      ? `HTTP ${result.status}`
      : result.error
        ? "No response (network error)"
        : "No status";

  return (
    <div className="resultResponse" data-testid="result-response">
      <div className={`resultResponseStatus ${succeeded ? "ok" : "error"}`}>
        <span className="resultResponseBadge">{succeeded ? "Success" : "Failed"}</span>
        <span className="resultResponseStatusText">{statusLabel}</span>
      </div>
      <pre className="resultResponseBody">{formatResponseBody(result)}</pre>
    </div>
  );
}

export function ResultView({
  result,
  onClickNode,
  onClickRelationship,
  affectedNodeIds = null,
  affectedRelationshipIds = null
}: {
  result: RunResult;
  onClickNode?: (nodeId: string) => void;
  /** Click handler for POINTS_TO relationships in the result graph (jump to update-STEP flow). */
  onClickRelationship?: (relId: string) => void;
  /** STEP node ids to paint red (schema drift on the backing operation) + out-of-sync instances. */
  affectedNodeIds?: Set<string> | null;
  /** Relationship ids to paint red (out-of-sync INSTANCE relationships, is_current=false). */
  affectedRelationshipIds?: Set<string> | null;
}) {
  const hasGraph = (result.graph?.nodes.length ?? 0) > 0;
  const hasRows = (result.rows?.length ?? 0) > 0;
  const [mode, setMode] = useState<"graph" | "table">(hasGraph ? "graph" : "table");

  if (result.kind === "summary") {
    return <SummaryView result={result} />;
  }

  if (result.kind === "run") {
    return <RunValuesView result={result} />;
  }

  if (result.kind === "response") {
    return <ResponseView result={result} />;
  }

  return (
    <div className="resultView">
      {hasGraph && hasRows ? (
        <div className="resultToggle">
          <button
            type="button"
            className={mode === "graph" ? "active" : ""}
            data-testid="result-toggle-graph"
            onClick={() => setMode("graph")}
          >
            Graph
          </button>
          <button
            type="button"
            className={mode === "table" ? "active" : ""}
            data-testid="result-toggle-table"
            onClick={() => setMode("table")}
          >
            Table
          </button>
        </div>
      ) : null}

      {hasGraph && (mode === "graph" || !hasRows) ? (
        <GraphView
          graph={result.graph!}
          onClickNode={onClickNode}
          onClickRelationship={onClickRelationship}
          affectedNodeIds={affectedNodeIds}
          affectedRelationshipIds={affectedRelationshipIds}
        />
      ) : (
        <div data-testid="result-table">
          <TableView result={result} />
        </div>
      )}
    </div>
  );
}
