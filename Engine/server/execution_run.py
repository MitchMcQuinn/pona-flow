"""
EXECUTION package executor.

Runs a stored EXECUTION package (built by ``execution_compose``) as a resumable
state machine:
  1. Walk steps in chain order starting from the first step.
  2. Before a step runs, gate on its required parameters. A parameter blocks
     execution only when it is required, not yet resolved, and not provided by
     any response_parameter mapping (i.e. it can only come from a human). In
     that case the run pauses as "pending" and returns *all* of the step's fields
     to prompt (optional included), so the operator can review/override them.
  3. Execute the step (wait, join, operation, query against Neo4j, or HTTP endpoint),
     then bind values for downstream steps: HTTP/wait/join/operation publish ``ok``
     (and HTTP ``status``) into resolved; a successful query sets ``ok=True``; a query
     step's scalar RETURN columns fill in names not already resolved; response_parameter
     mappings apply afterwards; an operation step then writes its evaluation boolean
     and matching assignments (those writes are not cleared at a loop boundary).
     HTTP may retry (``max_attempts``) with
     an optional parked ``backoff_seconds`` before the step is marked visited.
  4. Follow outgoing transitions whose condition_parameter is empty. When a
     condition_parameter is set, gate on it: with a condition_expected boolean,
     follow only when the parameter's strict boolean value matches it (so two
     sibling edges branch on one parameter); otherwise fall back to truthy gating.
     A cypher, implicit, or query gate is omitted at compose time, because those
     types are not evaluated and must not be treated as unconditional.

A step runs at most once, so a transition pointing back to an earlier step simply
terminates — unless the package carries a ``loop`` descriptor. Then the enclosed
steps leave ``visited`` at each iteration boundary and the sequence's termination
rule (for / for_while / for_each) decides between the back-edge and the exit edges.
See ``execution_loop`` for the rules and the "looping sequences" section below for
the routing.

Resume progress (remaining queue + resolved values + visited steps, plus loop
iteration state and the audit row id) is stored on the state row so a pending run
continues from where it paused. The audit row's parameter map is updated as the
run publishes values, and again when the run finishes.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit

from . import catalog
from . import config
from . import credentials
from . import cypher_utils
from . import embeddings
from . import execution_call
from . import execution_contract
from . import execution_join
from . import execution_operation
from . import execution_chance
from . import execution_wait
from . import execution_loop
from . import graph
from . import schema_currency

# Credential reference token ``$secret.<NAME>`` (see cypher_utils.SECRET_REF_RE).
_SECRET_REF_RE = cypher_utils.SECRET_REF_RE

# Explicit User-Agent for outbound endpoint calls (see _execute_endpoint_step).
_OUTBOUND_USER_AGENT = "pona-flow/1.0 (+https://github.com/pona-flow)"

# RETURN column aliases eligible for auto-binding (see _bind_query_return_columns).
# An unaliased projection comes back keyed by its raw expression text
# ("r.id IS NOT NULL"), which no downstream step could reference as ``$name``.
_RETURN_COLUMN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truthy(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "null", "none")
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) > 0
    return bool(value)


def _coerce_bool(value: Any) -> bool:
    """Strict boolean coercion for a transition's expected-result branch.

    Returns True only for the boolean True, the number 1, or the strings "true"
    (case-insensitive) and "1". Everything else — including "false", "0", an
    unresolved (None) parameter, or any unrelated value — coerces to False.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().lower() in ("true", "1")


def _extract_path(obj: Any, path: str) -> Any:
    """Navigate a dotted/indexed JSON path (``$.data.id`` or ``items[0].name``)."""
    p = (path or "").strip()
    if p.startswith("$"):
        p = p[1:]
    p = p.lstrip(".")
    if not p:
        return obj
    p = re.sub(r"\[(\d+)\]", r".\1", p)
    cur = obj
    for token in p.split("."):
        if token == "":
            continue
        if isinstance(cur, list):
            try:
                idx = int(token)
            except ValueError:
                return None
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
        elif isinstance(cur, dict):
            if token in cur:
                cur = cur[token]
            else:
                return None
        else:
            return None
    return cur


def _substitute(obj: Any, resolved: dict[str, Any]) -> Any:
    """Replace ``$name`` string placeholders with resolved values (recursively)."""
    if isinstance(obj, dict):
        return {k: _substitute(v, resolved) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute(v, resolved) for v in obj]
    if isinstance(obj, str):
        s = obj.strip()
        if s.startswith("$"):
            name = s[1:]
            if name in resolved:
                return resolved[name]
    return obj


def _resolve_secrets(obj: Any, space_id: str, cache: dict[str, str | None]) -> Any:
    """Resolve ``$secret.<NAME>`` references from the per-space credential store.

    Works on whole-string tokens and tokens embedded in a larger string (e.g.
    ``"Bearer $secret.API_KEY"``). Unknown references are left untouched. Resolved values
    are returned for immediate use only — they are NEVER merged into ``resolved`` or
    persisted into run state, so secrets stay out of the EXECUTION package and audit log.
    """
    if isinstance(obj, dict):
        return {k: _resolve_secrets(v, space_id, cache) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_secrets(v, space_id, cache) for v in obj]
    if isinstance(obj, str) and "$secret." in obj:
        def _sub(match: "re.Match[str]") -> str:
            name = match.group(1)
            if name not in cache:
                cache[name] = credentials.resolve(space_id, name)
            value = cache[name]
            return value if value is not None else match.group(0)

        return _SECRET_REF_RE.sub(_sub, obj)
    return obj


def _coerce_declared_boolean_params(
    parameters: list[Any] | None, resolved: dict[str, Any]
) -> dict[str, Any]:
    """Convert boolean-declared parameter values to real booleans before Cypher binding.

    Run-panel forms (and webhook callers) submit every value as a string, so a
    parameter declared ``value_type: "boolean"`` would otherwise be stored in the
    graph as the string ``'true'``/``'false'`` — which never equals a Cypher boolean
    literal in a WHERE filter. Unrecognized values pass through untouched.
    """
    out = dict(resolved)
    for p in parameters or []:
        if not isinstance(p, dict):
            continue
        if str(p.get("value_type") or "").strip() != "boolean":
            continue
        name = str(p.get("name") or "").strip()
        if not name or name not in out or isinstance(out[name], bool):
            continue
        text = str(out[name]).strip().lower()
        if text in ("true", "1"):
            out[name] = True
        elif text in ("false", "0"):
            out[name] = False
    return out


_CYPHER_MATCH = re.compile(r"\bMATCH\b", re.IGNORECASE)
_CYPHER_RETURN = re.compile(r"\bRETURN\b", re.IGNORECASE)
_CYPHER_MERGE_OR_CREATE = re.compile(r"\b(?:MERGE|CREATE)\b", re.IGNORECASE)

WRITE_MATCHED_NOTHING = "No record matched, so nothing was written."


def update_match_probe(statement: str) -> str | None:
    """An update with no RETURN cannot tell a hit from a miss.

    Append a count the executor reads and then discards. A statement that
    already returns rows is left alone; emptiness of those rows is the signal.
    """
    text = (statement or "").strip()
    if not text or not _CYPHER_MATCH.search(text) or _CYPHER_RETURN.search(text):
        return None
    return text.rstrip(";") + "\nRETURN count(*) AS _write_matches"


def write_matched_nothing(operation: str, statement: str, records: list[Any]) -> bool:
    """True when a write that must find an existing record returned no row.

    An update that returns rows matched. A link is a create that MATCHes the
    endpoints and then MERGE/CREATEs the edge; an empty RETURN means an
    endpoint was not there, so nothing was written. A bare MERGE/CREATE makes
    its own record and is not a miss. Older updates with no RETURN are probed
    separately (``update_match_probe``).
    """
    text = statement or ""
    op = (operation or "").strip().lower()
    if op == "update":
        expects = bool(_CYPHER_MATCH.search(text))
    elif op == "create":
        expects = bool(
            _CYPHER_MATCH.search(text) and _CYPHER_MERGE_OR_CREATE.search(text)
        )
    else:
        return False
    if not expects or not _CYPHER_RETURN.search(text):
        return False
    return not records


def _probe_match_count(records: list[Any]) -> int:
    if not records or not isinstance(records[0], dict):
        return 0
    try:
        return int(records[0].get("_write_matches"))
    except (TypeError, ValueError):
        return 0


def _refuse_unmatched_write(resolved: dict[str, Any]) -> None:
    resolved["ok"] = False
    raise ValueError(WRITE_MATCHED_NOTHING)


def run_catalog_read(space_id: str, query_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one stored read and return the same final-result shape a sequence uses."""
    response = _execute_query_step(space_id, query_id, dict(params or {}))
    if not response:
        raise PermissionError(f"Referenced query {query_id!r} could not be run.")
    return _classify_final_response({"query_id": query_id}, response)


def _execute_query_step(
    space_id: str, query_id: str, resolved: dict[str, Any]
) -> dict[str, Any]:
    """Run a referenced query's stored cypher with resolved params; return its response."""
    referenced = catalog.fetch_query_for_compose(query_id, space_id)
    if not referenced:
        return {}
    # Runtime policy is enforced at compose time for the top-level sequence only;
    # check it here too so a disabled query cannot run via a step's query_id reference.
    if not int(referenced.get("runtime_enabled", 1)):
        raise PermissionError(
            f"Referenced query {query_id!r} is not runtime-enabled and cannot be run."
        )
    # A suspended operation no longer matches its SCHEMA pattern (a SCHEMA was changed) and
    # must not run until re-saved — including when invoked as a step within a sequence.
    if int(referenced.get("suspended", 0)):
        raise PermissionError(
            f"Referenced query {query_id!r} is suspended: a SCHEMA change invalidated it. "
            "Re-save it to match the new SCHEMA pattern."
        )
    cypher = referenced.get("cypher") or []
    if isinstance(cypher, str):
        cypher = [cypher]
    operation = str(referenced.get("operation") or "read").strip().lower()
    # Property coercions belong on the run. Boolean coercion stays on the copy
    # this step binds, which is how a form's "true" reaches Neo4j.
    run_resolved = resolved
    resolved = _coerce_declared_boolean_params(referenced.get("parameters"), resolved)

    def contracts_for(label: str) -> dict[str, Any]:
        try:
            return graph.schema_property_contracts(space_id, label)
        except Exception:
            return {}
    # Vector-search operations store CALL db.index.vector.queryNodes; embed the query
    # text here so sequences re-run the stored Cypher without a separate search step.
    # The declared rows say which parameter holds that text when the author named it.
    resolved = embeddings.resolve_search_params(
        space_id, cypher, resolved, referenced.get("parameters")
    )
    records: list[Any] = []
    last_graph: Any = None
    nodes_deleted = 0
    relationships_deleted = 0
    # Collect the INSTANCE labels touched by an update step so we can release stale currency
    # markers from any instance that now conforms (mirrors the /api/execute-query "Run" path).
    instance_labels: set[str] = set()
    for stmt in cypher:
        stmt_text = str(stmt or "").strip()
        if not stmt_text:
            continue
        stmt_text, neo_params, updates = execution_contract.prepare_statement(
            stmt_text, resolved, contracts_for, operation
        )
        if updates:
            resolved.update(updates)
            run_resolved.update(updates)
        graph.refuse_duplicate_instance_keys(space_id, stmt_text, neo_params)
        # An update stores no RETURN, so a hit and a miss both come back empty.
        # Count the matches, then drop that row so a hit still looks like the
        # update the caller saved.
        probe = update_match_probe(stmt_text) if operation == "update" else None
        ran = probe or stmt_text
        result = graph.run_cypher_for_space(space_id, ran, neo_params)
        stmt_records = list(result.get("records") or [])
        if probe is not None:
            if _probe_match_count(stmt_records) <= 0:
                # ``resolved`` may be a coercion copy. The run keeps ``run_resolved``.
                _refuse_unmatched_write(run_resolved)
        elif write_matched_nothing(operation, stmt_text, stmt_records):
            _refuse_unmatched_write(run_resolved)
        else:
            records.extend(stmt_records)
        last_graph = result.get("graph")
        counters = (result.get("summary") or {}).get("counters") or {}
        nodes_deleted += int(counters.get("nodes_deleted") or 0)
        relationships_deleted += int(counters.get("relationships_deleted") or 0)
        if operation == "update" and ":INSTANCE" in ran:
            for m in cypher_utils.ATTR_LABEL_RE.finditer(stmt_text):
                label = m.group(1).strip()
                if label:
                    instance_labels.add(label)
    schema_currency.reconcile_labels(
        space_id, instance_labels, log_context=f"step {query_id}"
    )
    embeddings.mark_labels_stale(
        space_id, instance_labels, log_context=f"step {query_id}"
    )
    response: dict[str, Any] = {"records": records}
    # Surface delete counters so a DELETE that matched nothing (0 deleted) is visibly
    # different from a successful delete instead of both reporting an empty response.
    if operation == "delete":
        response["nodes_deleted"] = nodes_deleted
        response["relationships_deleted"] = relationships_deleted
    if records and isinstance(records[0], dict):
        for key, val in records[0].items():
            response.setdefault(key, val)
    if last_graph is not None:
        response["_graph"] = last_graph
    return response


def _outbound_allowlist() -> list[str]:
    """Optional comma-separated host allowlist from PONA_FLOW_OUTBOUND_ALLOWLIST."""
    raw = (os.environ.get("PONA_FLOW_OUTBOUND_ALLOWLIST") or "").strip()
    if not raw:
        return []
    return [h.strip().lower() for h in raw.split(",") if h.strip()]


def _validate_outbound_url(endpoint: str) -> None:
    """SSRF guard: only http(s), no private/loopback/link-local targets, optional allowlist.

    Raises ValueError when the endpoint is not allowed. See Docs/DEPLOYMENT.md §6.
    Disable host-range checks for trusted self-hosted targets only via
    PONA_FLOW_ALLOW_PRIVATE_OUTBOUND=1.
    """
    parts = urlsplit(endpoint)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"Endpoint scheme {parts.scheme!r} is not allowed (use http/https).")
    host = (parts.hostname or "").strip()
    if not host:
        raise ValueError("Endpoint host is missing.")

    allowlist = _outbound_allowlist()
    if allowlist and host.lower() not in allowlist:
        raise ValueError(f"Endpoint host {host!r} is not in the outbound allowlist.")

    if os.environ.get("PONA_FLOW_ALLOW_PRIVATE_OUTBOUND", "").strip() in ("1", "true", "TRUE"):
        return

    # An allowlisted host may be private/loopback (e.g. a self-hosted local-llm-server
    # on 127.0.0.1). Empty allowlist keeps the public-only default.
    if allowlist and host.lower() in allowlist:
        return

    # Resolve and reject private / loopback / link-local / reserved addresses.
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror as e:
        raise ValueError(f"Could not resolve endpoint host {host!r}: {e}")
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(
                f"Endpoint host {host!r} resolves to a blocked address ({addr})."
            )


def _execute_endpoint_step(
    space_id: str, step: dict[str, Any], resolved: dict[str, Any]
) -> dict[str, Any]:
    """Invoke a custom endpoint with the configured method/headers/body.

    ``$secret.<NAME>`` references in the headers and body are resolved from the space's
    credential store immediately before the request and are never persisted or logged.
    """
    endpoint = str(step.get("endpoint") or "").strip()
    if not endpoint:
        return {}
    _validate_outbound_url(endpoint)
    method = str(step.get("method") or "POST").upper()
    secret_cache: dict[str, str | None] = {}
    headers = step.get("headers")
    req_headers = {
        str(k): str(v) for k, v in headers.items() if isinstance(headers, dict)
    } if isinstance(headers, dict) else {}
    req_headers = _resolve_secrets(req_headers, space_id, secret_cache)
    body = step.get("body")
    body = _substitute(body if isinstance(body, dict) else {}, resolved)
    body = _resolve_secrets(body, space_id, secret_cache)

    data = None
    if method not in ("GET", "DELETE"):
        data = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    # Some hosts (notably Discord behind Cloudflare) reject urllib's default
    # User-Agent with HTTP 403 "error code: 1010", so always send an explicit one
    # unless the step already defines its own.
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = _OUTBOUND_USER_AGENT

    try:
        timeout = execution_call.timeout_seconds(
            step, resolved, execution_call.HTTP_DEFAULT_TIMEOUT_SECONDS
        )
    except ValueError as e:
        return {"_ok": False, "_status": 0, "_error": str(e)}

    request = urllib.request.Request(
        endpoint, data=data, method=method, headers=req_headers
    )
    raw = ""
    status = 0
    error: str | None = None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 0) or 0)
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        status = int(getattr(e, "code", 0) or 0)
        try:
            raw = e.read().decode("utf-8")
        except Exception:
            raw = ""
    except TimeoutError:
        error = f"HTTP request timed out after {timeout}s"
    except Exception as e:
        error = str(e)

    # Meta keys (``_``-prefixed) carry transport outcome for the visualizer; they are
    # filtered out of any response-parameter binding and the visible response body.
    ok = error is None and 200 <= status < 300
    meta: dict[str, Any] = {"_status": status, "_ok": ok}
    if error is not None:
        meta["_error"] = error
        return meta

    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        # Non-JSON payloads (raw text / XML) are surfaced verbatim.
        return {**meta, "_raw_text": raw}
    if isinstance(parsed, list):
        return {**meta, "records": parsed, "_raw_text": raw}
    if isinstance(parsed, dict):
        out = dict(parsed)
        out.update(meta)
        out["_raw_text"] = raw
        return out
    return {**meta, "value": parsed, "_raw_text": raw}


# ---------------------------------------------------------------------------
# Legacy code-execution STEPs (archived; see Docs/code-execution/)
# ---------------------------------------------------------------------------
#
# Existing graph nodes may still carry payload kind "code". Do not fall through
# to the HTTP runner (empty endpoint). The sandbox client lives in the archive.


def _execute_code_step(
    _space_id: str, _step: dict[str, Any], _resolved: dict[str, Any]
) -> dict[str, Any]:
    """Refuse leftover code-execution STEPs; the sandbox runner is not shipped."""
    return {
        "_ok": False,
        "_error": "Code-execution STEPs are not supported.",
    }


def _execute_step(
    space_id: str, step: dict[str, Any], resolved: dict[str, Any]
) -> dict[str, Any]:
    query_id = str(step.get("query_id") or "").strip()
    if query_id:
        return _execute_query_step(space_id, query_id, resolved)
    kind = str(step.get("kind") or "").strip()
    if kind == "code":
        return _execute_code_step(space_id, step, resolved)
    if kind == "wait":
        return {"_ok": True}
    if kind == "join":
        return {"_ok": True}
    if kind == "operation":
        return {"_ok": True}
    if kind == "chance":
        return {"_ok": True}
    if str(step.get("endpoint") or "").strip():
        return _execute_endpoint_step(space_id, step, resolved)
    return {}


def _bind_response_parameters(
    response: dict[str, Any],
    response_parameters: list[dict[str, Any]],
    resolved: dict[str, Any],
) -> None:
    for rp in response_parameters:
        param = str(rp.get("parameter") or "").strip()
        if not param:
            continue
        value = _extract_path(response, rp.get("property_path") or "")
        if value is not None:
            resolved[param] = value
        elif param not in resolved and rp.get("default_value") is not None:
            resolved[param] = rp.get("default_value")


def _bind_transport_outcome(
    step: dict[str, Any],
    response: dict[str, Any],
    resolved: dict[str, Any],
) -> None:
    """Publish this step's transport outcome into ``resolved`` for POINTS_TO / loops.

    Overwrites a previous step's ``ok`` / ``status`` so a later condition always sees
    the latest call. HTTP ``status`` is 0 on a network error; leftover code and
    wait do not invent ``status``. A successful query sets ``ok=True`` and leaves
    ``status`` alone. Explicit ``response_parameters`` mappings run afterwards and
    may override.
    """
    resp = response if isinstance(response, dict) else {}
    query_id = str(step.get("query_id") or "").strip()
    kind = str(step.get("kind") or "").strip()
    if query_id:
        resolved["ok"] = True
        return
    if kind == "wait" or kind == "join" or kind == "operation" or kind == "chance":
        resolved["ok"] = True
        return
    if kind == "code":
        resolved["ok"] = bool(resp.get("_ok"))
        return
    if str(step.get("endpoint") or "").strip() or "_ok" in resp or "_status" in resp:
        resolved["ok"] = bool(resp.get("_ok"))
        status = resp.get("_status")
        try:
            resolved["status"] = int(status) if status is not None else 0
        except (TypeError, ValueError):
            resolved["status"] = 0


def _bind_query_return_columns(
    step: dict[str, Any],
    response: dict[str, Any],
    resolved: dict[str, Any],
    overwrite: bool = False,
) -> set[str]:
    """Publish a query step's scalar RETURN columns as parameters for later steps.

    A parameter-gated transition is evaluated against ``resolved``, so a boolean a
    read step computed (``... AS hasExistingConnection``) has to land there before
    the branch can see it. Binding is deliberately narrow:

      - query steps only, since endpoint/LLM steps return a caller-shaped body
        whose keys are not authored as parameter names;
      - the first record only, matching the columns already surfaced on the response;
      - scalars only, so the implicit ``RETURN *`` on a create step still feeds the
        visualizer its node/relationship maps without pushing them into run state;
      - nulls are skipped, so an OPTIONAL MATCH that missed cannot erase an input a
        later step binds under the same name;
      - names already resolved win, so caller input and earlier steps are never
        overwritten by a column that happens to share their name.

    ``response_parameters`` stays the way to *overwrite* a name on purpose, and runs
    after this so an explicit mapping always takes precedence.

    ``overwrite`` lifts only that last rule, and the executor sets it for steps inside a
    loop body. Across iterations the body's own output is the freshest fact, so deferring
    would be wrong in the one case that matters most: a ``for_while`` condition seeded by
    the caller (the usual way to make the first pre-test pass) would keep the seed
    forever, and the loop could never terminate.

    Returns the names bound, so a looping run can drop them at the iteration boundary and
    let the next pass re-bind (see ``_clear_iteration_state``).
    """
    bound: set[str] = set()
    if not str(step.get("query_id") or "").strip():
        return bound
    records = response.get("records") or []
    if not records or not isinstance(records[0], dict):
        return bound
    for key, value in records[0].items():
        name = str(key).strip()
        if not _RETURN_COLUMN_NAME_RE.match(name):
            continue
        if name in resolved and not overwrite:
            continue
        # bool covers the branch case; None and collections fall through untouched.
        if value is None or not isinstance(value, (bool, int, float, str)):
            continue
        resolved[name] = value
        bound.add(name)
    return bound


def _record_columns(records: list[Any]) -> list[str]:
    columns: list[str] = []
    seen: set[str] = set()
    for record in records:
        if isinstance(record, dict):
            for key in record.keys():
                if key not in seen:
                    seen.add(key)
                    columns.append(key)
    return columns


def _node_like_record_value(value: Any) -> dict[str, Any] | None:
    """A property map that came from returning a graph node (``record.data()``).

    Vector-index ``YIELD node AS x`` is a live Node when the driver hydrates it, but
    some CALL shapes only leave the flattened property map in ``records``. The
    visualizer still needs an ``element_id`` + labels to draw a node.
    """
    if not isinstance(value, dict):
        return None
    nid = str(value.get("id") or "").strip()
    if not nid:
        return None
    al = str(value.get("attributive_label") or "").strip()
    labels = ["INSTANCE"] if al else ["NODE"]
    return {"element_id": nid, "labels": labels, "properties": value}


def _graph_from_records(records: list[Any]) -> dict[str, Any]:
    """Rebuild a graph payload from flattened node maps when ``_graph`` is empty."""
    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        for val in rec.values():
            node = _node_like_record_value(val)
            if not node or node["element_id"] in seen:
                continue
            seen.add(node["element_id"])
            nodes.append(node)
    return {"nodes": nodes, "relationships": []}


def _classify_final_response(
    step: dict[str, Any], response: dict[str, Any]
) -> dict[str, Any]:
    """
    Normalize the final step's response for the visualizer:
      - query steps with graph data -> ``{"kind": "graph", graph, columns, rows}``
      - query steps with tabular records -> ``{"kind": "table", columns, rows}``
      - everything else (JSON / raw text / XML) -> ``{"kind": "response", response}``
    """
    if not isinstance(response, dict):
        return {"kind": "response", "response": json.dumps(response)}

    if str(step.get("query_id") or "").strip():
        graph = response.get("_graph") or {}
        nodes = graph.get("nodes") or [] if isinstance(graph, dict) else []
        rels = graph.get("relationships") or [] if isinstance(graph, dict) else []
        records = response.get("records") or []
        columns = _record_columns(records)
        if not nodes and not rels and records:
            synthesized = _graph_from_records(records)
            nodes = synthesized.get("nodes") or []
            rels = synthesized.get("relationships") or []
        if nodes or rels:
            return {
                "kind": "graph",
                "graph": {"nodes": nodes, "relationships": rels},
                "columns": columns,
                "rows": records,
            }
        # An empty hit list is still a query result — the UI shows "No rows returned"
        # instead of falling back to the sequence design graph.
        return {"kind": "table", "columns": columns, "rows": records}

    # Custom endpoint: surface the raw JSON / text / XML body plus the transport
    # outcome (HTTP status / network error) so a blocked or failed call is visible
    # rather than silently reported as a success.
    status = response.get("_status")
    ok = response.get("_ok")
    out: dict[str, Any] = {"kind": "response"}
    if isinstance(status, int) and status:
        out["status"] = status
    if isinstance(ok, bool):
        out["ok"] = ok
    network_error = response.get("_error")
    if isinstance(network_error, str) and network_error.strip():
        out["response"] = ""
        out["error"] = network_error
        out["ok"] = False
        return out

    raw_text = response.get("_raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        out["response"] = raw_text
        return out
    visible = {k: v for k, v in response.items() if not str(k).startswith("_")}
    # An empty body (e.g. Discord's HTTP 204 success) has nothing to render; leave
    # the response blank so the UI shows its "no body" hint instead of "{}".
    out["response"] = json.dumps(visible) if visible else ""
    return out


# ---------------------------------------------------------------------------
# run_execution phases
# ---------------------------------------------------------------------------
#
# The loop below used to be one 234-line function; each phase is now a named
# helper with identical control flow.


def _merge_sequence_bindings(resolved: dict[str, Any], parameter_values: Any) -> None:
    """Fill missing keys from sequence-level bindings; never overwrite existing state."""
    if not isinstance(parameter_values, dict):
        return
    for key, val in parameter_values.items():
        name = str(key or "").strip()
        if not name or name in resolved:
            continue
        if val is None or val == "":
            continue
        if isinstance(val, (list, tuple)) and len(val) == 0:
            continue
        resolved[name] = val


def _collect_step_defaults(step: dict[str, Any]) -> dict[str, Any]:
    """A parameter's author-supplied default, keyed by name (non-empty only)."""
    step_defaults: dict[str, Any] = {}
    for p in step.get("parameters") or []:
        if not isinstance(p, dict):
            continue
        pname = str(p.get("name") or "").strip()
        if pname and "default_value" in p:
            step_defaults[pname] = p.get("default_value")
    return step_defaults


def _unresolved_required_params(
    step: dict[str, Any],
    resolved: dict[str, Any],
    response_param_names: set[str],
    step_defaults: dict[str, Any],
    interactive: bool,
) -> list[dict[str, Any]]:
    """Required inputs with no resolved value pause for human entry.

    Interactive (manual) runs always pause so the operator can review/edit the
    pre-filled default; non-interactive runs (scheduler) have no operator, so a
    default satisfies the requirement instead of stalling the run forever.
    """
    unresolved = []
    for p in step.get("parameters") or []:
        # auto_generate parameters are minted by the executor and must never
        # pause the run for human input.
        if not isinstance(p, dict) or not p.get("is_required") or p.get("auto_generate"):
            continue
        pname = str(p.get("name") or "").strip()
        if not pname or pname in resolved or pname in response_param_names:
            continue
        if interactive or pname not in step_defaults:
            unresolved.append(p)
    return unresolved


def _pending_step_parameters(
    step: dict[str, Any],
    response_param_names: set[str],
    resolved: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """All of a paused step's human-facing fields (optional included).

    A required-but-empty parameter triggers the pause, but the operator is shown
    every field for review/override. Response-bound parameters stay excluded since
    those are populated from upstream steps, not human input. Names already in
    ``resolved`` (sequence bindings or caller values) are hidden — they are baked
    in, unlike STEP defaults which still appear for review.
    """
    already = resolved or {}
    pending_parameters = []
    for p in step.get("parameters") or []:
        if not isinstance(p, dict) or p.get("auto_generate"):
            continue
        pname = str(p.get("name") or "").strip()
        if not pname or pname in response_param_names or pname in already:
            continue
        pending_parameters.append(p)
    return pending_parameters


def _apply_step_defaults(step_defaults: dict[str, Any], resolved: dict[str, Any]) -> None:
    """No caller value supplied for a parameter -> fall back to its default so
    ``$name`` placeholders substitute to the default instead of the literal token.
    Existing resolved values (caller input, response params) win."""
    for pname, default_value in step_defaults.items():
        if pname not in resolved:
            resolved[pname] = default_value


def _mint_auto_ids(step: dict[str, Any], resolved: dict[str, Any]) -> set[str]:
    """Mint create-INSTANCE graph ids (auto_generate parameters) once per run.

    Returns the names minted (empty when nothing was) — the caller must persist
    progress *before* the step executes so a crash/retry re-runs the step with the
    same ids (MERGE stays idempotent) instead of minting duplicates. Within one run
    the minted value stays in ``resolved``, so later steps binding the same parameter
    address the same entity.

    Inside a loop body the names are dropped at the iteration boundary, so each pass
    mints fresh ids and creates a distinct entity rather than MERGE-ing repeatedly
    onto the first one.
    """
    minted: set[str] = set()
    for p in step.get("parameters") or []:
        if not isinstance(p, dict) or not p.get("auto_generate"):
            continue
        pname = str(p.get("name") or "").strip()
        if pname and pname not in resolved:
            resolved[pname] = config.generate_entity_id()
            minted.add(pname)
    return minted


def _passing_targets(step: dict[str, Any], resolved: dict[str, Any]) -> list[str]:
    """The executed step's outgoing transition targets whose condition holds."""
    targets: list[str] = []
    for transition in step.get("next") or []:
        if not isinstance(transition, dict):
            continue
        target = str(transition.get("id") or "").strip()
        if not target:
            continue
        condition_parameter = str(transition.get("condition_parameter") or "").strip().lstrip("$").strip()
        if not condition_parameter:
            targets.append(target)
            continue
        value = resolved.get(condition_parameter)
        expected = transition.get("condition_expected")
        if isinstance(expected, bool):
            # Branch on the parameter's strict boolean value: this transition
            # fires only when it matches the expected result, letting a sibling
            # relationship take the opposite branch.
            if _coerce_bool(value) == expected:
                targets.append(target)
        elif _truthy(value):
            # Legacy gating (no expected result configured): follow when truthy.
            targets.append(target)
    return targets


def _enqueue_transitions(
    step: dict[str, Any],
    resolved: dict[str, Any],
    queue: list[str],
    steps_by_id: dict[str, dict[str, Any]],
    visited: set[str],
    join_arrivals: dict[str, list[str]],
) -> None:
    """Advance the executed step's outgoing transitions onto the queue."""
    execution_join.enqueue_from(
        step,
        _passing_targets(step, resolved),
        queue,
        steps_by_id,
        visited,
        join_arrivals,
    )


# --- looping sequences ---------------------------------------------------------------
# The package's ``loop`` descriptor (built by execution_loop.analyze_loop) names the
# one back-edge in the step graph plus the steps it encloses. Everything below routes
# that back-edge against the sequence's termination rule; a package without a
# descriptor never touches this path and keeps the historical single-pass walk.


def _new_loop_state() -> dict[str, Any]:
    """Fresh iteration bookkeeping for a looping run.

    ``items`` stays None until a for-each source column is seen, which is what lets
    an empty result set skip the body entirely (see _should_enter_loop_body).
    ``inherited`` is the run state as it stood when the loop began, which bounds what
    clearing is allowed to touch (see _clear_iteration_state).
    """
    return {
        "iteration": 0,
        "entered": False,
        "items": None,
        "item_index": 0,
        "derived": [],
        "inherited": [],
        "accumulators": [],
    }


def _capture_loop_items(
    loop: dict[str, Any],
    state: dict[str, Any],
    step_id: str,
    response: dict[str, Any],
) -> None:
    """Latch the row set a for-each loop iterates, from the step compose identified.

    Latching an empty list matters as much as a full one: it is what tells the entry
    guard the body has nothing to do. Only the first execution counts — if the source
    sits inside the cycle, re-latching each pass would restart iteration forever.
    """
    if loop.get("type") != "for_each" or state.get("items") is not None:
        return
    if step_id != str(loop.get("source_step") or "").strip():
        return
    records = response.get("records") or []
    state["items"] = [record for record in records if isinstance(record, dict)]


def _bind_loop_item(
    loop: dict[str, Any], state: dict[str, Any], resolved: dict[str, Any]
) -> None:
    """Bind the current for-each row's scalar columns under their aliases.

    Overwrites on purpose: these are the iteration's values, and they are recorded as
    derived so the next pass replaces them rather than inheriting them.
    """
    if loop.get("type") != "for_each":
        return
    items = state.get("items") or []
    index = int(state.get("item_index") or 0)
    if index >= len(items):
        return
    row = items[index]
    if not isinstance(row, dict):
        return
    derived = state.setdefault("derived", [])
    for key, value in row.items():
        name = str(key).strip()
        if not _RETURN_COLUMN_NAME_RE.match(name):
            continue
        if value is None or not isinstance(value, (bool, int, float, str)):
            continue
        resolved[name] = value
        if name not in derived:
            derived.append(name)


def _should_enter_loop_body(
    loop: dict[str, Any], state: dict[str, Any], resolved: dict[str, Any]
) -> bool:
    """Pre-test guard for the *first* pass through the body.

    A for loop of zero, a condition that is already false, and an empty for-each row
    set all skip the body without running it. Two cases cannot be decided up front.
    A for-each whose source step sits inside the cycle has no rows until it runs.
    A for/while whose tested name is returned by a step in the body has no value
    until that step runs, so the first pass goes ahead.
    """
    loop_type = loop.get("type")
    if loop_type == "for":
        return int(loop.get("count") or 0) > 0
    if loop_type == "for_while":
        spec = loop.get("condition") if isinstance(loop.get("condition"), dict) else {}
        parameter = str(spec.get("parameter") or "").strip()
        source = str(loop.get("condition_source") or "").strip()
        body = {str(step_id) for step_id in (loop.get("body") or [])}
        if parameter and (
            parameter not in resolved
            or execution_contract.value_is_blank(resolved.get(parameter))
        ):
            if source and source in body:
                return True
            raise ValueError(f"{parameter} has no value yet.")
        return execution_loop.condition_holds(loop.get("condition"), resolved)
    if loop_type == "for_each":
        items = state.get("items")
        return items is None or len(items) > 0
    return True


def _should_continue_loop(
    loop: dict[str, Any], state: dict[str, Any], resolved: dict[str, Any]
) -> bool:
    """Whether to traverse the back-edge for another pass."""
    loop_type = loop.get("type")
    if loop_type == "for":
        return int(state.get("iteration") or 0) + 1 < int(loop.get("count") or 0)
    if loop_type == "for_while":
        return execution_loop.condition_holds(loop.get("condition"), resolved)
    if loop_type == "for_each":
        items = state.get("items") or []
        return int(state.get("item_index") or 0) + 1 < len(items)
    return False


def _clear_iteration_state(
    loop: dict[str, Any],
    state: dict[str, Any],
    resolved: dict[str, Any],
    visited: set[str],
) -> None:
    """Reset per-pass state so the next iteration starts clean.

    Derived names (a step's RETURN columns, minted ids, the current for-each row) are
    dropped so they re-bind; caller input and anything accumulated outside the body
    survives. A name the loop *inherited* is never dropped even when a body step also
    binds it: the body overwrites it in place each pass, so clearing would only risk
    leaving it unset for a step that runs before the one that re-binds it.

    Body steps leave ``visited`` so they can run again, while steps outside stay
    visited — that is what keeps a fan-in *before* or *after* the loop running exactly
    once. Collect ``as`` names (``accumulators``) are never dropped: they hold every
    pass, not just the last.
    """
    protected = set(state.get("accumulators") or [])
    for name in state.get("derived") or []:
        if name in protected:
            continue
        resolved.pop(name, None)
    state["derived"] = []
    for step_id in loop.get("body") or []:
        visited.discard(str(step_id))


def _collect_items(loop: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in (loop.get("collect") or []) if isinstance(row, dict)]


def _seed_loop_collect(
    loop: dict[str, Any],
    state: dict[str, Any],
    resolved: dict[str, Any],
) -> None:
    """Publish empty collect names so skip-body and the first pass have them.

    Seeding here (before the inherited snapshot) also marks them inherited, so a
    body step that happens to bind the same name cannot drop the accumulator.
    """
    accumulators = state.setdefault("accumulators", [])
    for item in _collect_items(loop):
        published = str(item.get("as") or "").strip()
        if not published:
            continue
        if published not in accumulators:
            accumulators.append(published)
        reduce = str(item.get("reduce") or "list").strip().lower()
        if published in resolved:
            continue
        resolved[published] = 0 if reduce == "count" else []


def _collect_loop_values(
    loop: dict[str, Any],
    state: dict[str, Any],
    resolved: dict[str, Any],
) -> None:
    """Append or count this pass's values into collect names.

    Called at the tail on every pass (continue and exit) after binds and before
    ``_clear_iteration_state``. Scalars only; ``None`` is skipped. List length is
    capped at ``max_iterations``.
    """
    items = _collect_items(loop)
    if not items:
        return
    accumulators = state.setdefault("accumulators", [])
    cap = int(loop.get("max_iterations") or execution_loop.DEFAULT_MAX_ITERATIONS)
    for item in items:
        source = str(item.get("from") or "").strip()
        published = str(item.get("as") or "").strip()
        if not source or not published:
            continue
        if published not in accumulators:
            accumulators.append(published)
        reduce = str(item.get("reduce") or "list").strip().lower()
        if reduce == "count":
            current = resolved.get(published)
            if isinstance(current, bool) or not isinstance(current, int):
                current = 0
            if _truthy(resolved.get(source)):
                current += 1
            resolved[published] = current
            continue
        current = resolved.get(published)
        if not isinstance(current, list):
            current = []
        if source in resolved:
            value = resolved[source]
            if value is not None and isinstance(value, (bool, int, float, str)):
                if len(current) < cap:
                    current.append(value)
        resolved[published] = current


def _sync_audit_parameter_map(audit_id: str | None, resolved: dict[str, Any] | None) -> None:
    """Write the current parameter map onto the run's audit row.

    Failures are logged and swallowed: a sequence run must not fail because the
    audit log could not be updated.
    """
    if not audit_id or not isinstance(resolved, dict):
        return
    try:
        catalog.update_audit_parameter_map(audit_id, resolved)
    except Exception as audit_err:
        sys.stderr.write(f"audit-log parameter map error: {audit_err}\n")


def _progress_snapshot(
    queue: list[str],
    resolved: dict[str, Any],
    visited: set[str],
    loop_state: dict[str, Any] | None = None,
    wait_state: dict[str, Any] | None = None,
    join_arrivals: dict[str, list[str]] | None = None,
    cancel_requested: bool = False,
    audit_id: str | None = None,
) -> dict[str, Any]:
    """The resume payload stored on the state row.

    ``loop`` is omitted for a non-looping run, so those progress rows keep exactly
    the shape they have always had. ``wait`` is the parked timer/event; it is
    omitted when the run is not waiting. ``joins`` is arrival bookkeeping for
    join STEPs; omitted when no join has been offered an arm yet. ``audit_id``
    points at the row opened for this run so a resume can refresh its parameter map.
    """
    snapshot: dict[str, Any] = {
        "queue": queue,
        "resolved": resolved,
        "visited": list(visited),
        # Lifecycle generation used by catalog.claim_state_active to prevent an
        # inactive/waiting -> active -> inactive/waiting ABA from admitting a
        # second worker that read an older row.
        "_claim_token": config.generate_entity_id(),
    }
    if loop_state is not None:
        snapshot["loop"] = loop_state
    if wait_state:
        snapshot["wait"] = wait_state
    if join_arrivals:
        snapshot["joins"] = join_arrivals
    if cancel_requested:
        snapshot["cancel_requested"] = True
    if audit_id:
        snapshot["audit_id"] = audit_id
    return snapshot


def _finish_run(
    state_id: str, payload: dict[str, Any], audit_id: str | None = None
) -> dict[str, Any]:
    """Persist a terminal payload (inactive / cancelled / error) for later polling."""
    resolved = payload.get("resolved")
    if isinstance(resolved, dict):
        _sync_audit_parameter_map(audit_id, resolved)
    try:
        payload = catalog.finish_state_result(state_id, payload)
        catalog.purge_finished_state_packages(exclude_id=state_id)
    except Exception as persist_err:
        sys.stderr.write(f"state-finish error: {persist_err}\n")
    return payload


def _execution_evidence(
    executed: list[dict[str, Any]], executed_count: int
) -> dict[str, Any]:
    """Bound the persisted/returned trace while preserving an exact total."""
    out: dict[str, Any] = {
        "executed": executed,
        "executed_count": executed_count,
    }
    if executed_count > len(executed):
        out["executed_truncated"] = True
        out["executed_omitted"] = executed_count - len(executed)
    return out


def _park_waiting(
    state_id: str,
    queue: list[str],
    resolved: dict[str, Any],
    visited: set[str],
    loop_progress: dict[str, Any] | None,
    wait_state: dict[str, Any],
    step_id: str | None = None,
    join_arrivals: dict[str, list[str]] | None = None,
    audit_id: str | None = None,
) -> dict[str, Any]:
    snapshot = _progress_snapshot(
        queue,
        resolved,
        visited,
        loop_progress,
        wait_state,
        join_arrivals,
        audit_id=audit_id,
    )
    if not catalog.transition_active_state(state_id, "waiting", snapshot):
        stored = catalog.fetch_state_package(state_id) or {}
        result = stored.get("result")
        if isinstance(result, dict):
            return result
        return {
            "status": str(stored.get("status") or "cancelled"),
            "state_id": state_id,
            "message": "Sequence stopped before it could wait.",
        }
    _sync_audit_parameter_map(audit_id, resolved)
    try:
        from . import scheduler

        scheduler.request_reload()
    except Exception:
        pass
    return execution_wait.waiting_payload(state_id, wait_state, step_id=step_id)


def _loop_exit_targets(
    loop: dict[str, Any], steps_by_id: dict[str, Any], resolved: dict[str, Any]
) -> list[str]:
    """Where the run goes once the loop is done: the tail's non-back-edge targets.

    Also used when the body is skipped entirely, so a zero-iteration loop continues
    into the rest of the chain instead of ending the run.
    """
    back_edge = loop.get("back_edge") or {}
    tail = steps_by_id.get(str(back_edge.get("from") or ""))
    if not tail:
        return []
    entry = str(back_edge.get("to") or "")
    return [target for target in _passing_targets(tail, resolved) if target != entry]


def run_execution(
    space_id: str,
    state_id: str,
    params: dict[str, Any] | None = None,
    trigger: str = "manual",
    event_id: str | None = None,
    principal_id: str | None = None,
    audit_detail: dict[str, Any] | None = None,
    release_after_claim: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """
    Run (or resume) a stored EXECUTION package.

    ``trigger`` / ``event_id`` are recorded in the audit log on a fresh run (manual
    UI runs default to ``"manual"``; the scheduler passes ``"event"`` / ``"recovery"``).
    ``principal_id`` identifies the user behind a manual run and is omitted (NULL) for
    scheduler-fired runs, which have no acting principal.

    Returns one of:
      - ``{"status": "pending", "step_id", "parameters": [...], "resolved": {...}}``
        when a step needs human-supplied parameters.
      - ``{"status": "waiting", "state_id", "reason", "wake_at"?}`` when a wait
        STEP, loop delay, or HTTP/LLM retry backoff has parked the run.
      - ``{"status": "cancelled", ...}`` when Stop ended the run.
      - ``{"status": "inactive", "resolved": {...}, "executed": [...]}`` when the
        chain has finished.
      - ``{"status": "error", "message": ...}`` when the state row is missing.
    """
    row = catalog.fetch_state_package(state_id)
    if not row:
        return {"status": "error", "message": "state not found"}
    if str(row.get("status") or "") == "cancelled":
        # The caller asked for this state_id and is receiving its terminal payload.
        catalog.mark_state_result_read(state_id)
        stored = row.get("result") if isinstance(row.get("result"), dict) else None
        return stored or {
            "status": "cancelled",
            "state_id": state_id,
            "message": "Sequence stopped.",
        }
    if str(row.get("status") or "") == "active":
        return {
            "status": "active",
            "state_id": state_id,
            "message": "This sequence run is already being handled.",
        }

    package = row.get("package") or {}
    package_space = str(package.get("space_id") or "").strip()
    if not package_space or package_space != (space_id or "").strip():
        raise PermissionError("Run state does not belong to this space.")
    # A finished run is idempotent. Re-sending its state_id (a lost response, a
    # client collecting a wait the way the API guide describes) returns the stored
    # result and does not execute again. Only a composed-but-unrun package
    # (inactive, no run_start_date) starts from the entry step. Pending and
    # waiting rows fall through and may be resumed. So does an error that kept
    # its queue: that state_id is how a crashed step is retried.
    if (
        str(row.get("status") or "") == "inactive"
        and str(row.get("run_start_date") or "").strip()
        and not catalog.state_resume_cursor(row)
    ):
        catalog.mark_state_result_read(state_id)
        stored = row.get("result") if isinstance(row.get("result"), dict) else None
        if stored:
            return stored
        return {"status": "inactive", "state_id": state_id, "resolved": {}, "executed": []}
    steps_list = package.get("steps") or []
    steps_by_id = {
        str(s.get("id")): s for s in steps_list if isinstance(s, dict) and s.get("id")
    }
    response_parameters = [
        rp for rp in (package.get("response_parameters") or []) if isinstance(rp, dict)
    ]
    response_param_names = {
        str(rp.get("parameter") or "").strip() for rp in response_parameters
    }

    loop = package.get("loop") if isinstance(package.get("loop"), dict) else None
    loop_entry = str(((loop or {}).get("back_edge") or {}).get("to") or "")
    loop_tail = str(((loop or {}).get("back_edge") or {}).get("from") or "")
    loop_body = {str(sid) for sid in (loop or {}).get("body") or []}
    max_iterations = int((loop or {}).get("max_iterations") or 0)
    if loop and max_iterations > execution_loop.HARD_MAX_ITERATIONS:
        return _finish_run(
            state_id,
            {
                "status": "error",
                "state_id": state_id,
                "message": (
                    f"This sequence requests {max_iterations} loop iterations; the "
                    f"hard maximum is {execution_loop.HARD_MAX_ITERATIONS}. "
                    "Lower max_iterations and save the sequence again."
                ),
                "reason": "loop_iteration_limit",
                "resolved": {},
                **_execution_evidence([], 0),
            },
        )

    progress = row.get("progress") or {}
    resolved: dict[str, Any] = dict(progress.get("resolved") or {})
    _merge_sequence_bindings(resolved, package.get("parameter_values"))
    try:
        execution_contract.apply_caller_values(resolved, params, steps_list, loop)
    except execution_contract.ContractError as exc:
        # Refuse before the run is claimed, so the same state_id can be sent again.
        return {
            "status": "error",
            "state_id": state_id,
            "message": str(exc),
            "resolved": resolved,
        }
    visited: set[str] = set(progress.get("visited") or [])
    loop_state: dict[str, Any] = dict(progress.get("loop") or {}) or _new_loop_state()
    wait_state: dict[str, Any] = (
        dict(progress.get("wait") or {}) if isinstance(progress.get("wait"), dict) else {}
    )
    join_arrivals: dict[str, list[str]] = {}
    raw_joins = progress.get("joins")
    if isinstance(raw_joins, dict):
        for key, value in raw_joins.items():
            if isinstance(value, list):
                join_arrivals[str(key)] = [str(item) for item in value]
    stored_queue = progress.get("queue")
    audit_id = str(progress.get("audit_id") or "").strip() or None

    if stored_queue is not None and wait_state and not execution_wait.wait_due(wait_state):
        return execution_wait.waiting_payload(
            state_id, wait_state, step_id=str((stored_queue or [None])[0] or "") or None
        )

    starting_status = str(row.get("status") or "inactive")
    if stored_queue is None:
        queue: list[str] = [str(steps_list[0]["id"])] if steps_list else []
        initial_progress = _progress_snapshot(
            queue,
            resolved,
            visited,
            loop_state if loop else None,
            wait_state,
            join_arrivals,
        )
        if not catalog.claim_state_active(
            state_id,
            starting_status,
            row.get("progress") if isinstance(row.get("progress"), dict) else None,
            str(row.get("run_start_date") or "") or None,
            initial_progress,
            run_start_date=_now_iso(),
        ):
            current = catalog.fetch_state_package(state_id) or {}
            return {
                "status": str(current.get("status") or "active"),
                "state_id": state_id,
                "message": "This sequence run is already being handled.",
            }
        if release_after_claim is not None:
            release_after_claim()
        # Audit only on a fresh run (no stored queue yet); resumes of a pending run
        # re-enter with a stored queue and must not double-log.
        sequence_query_id = str(package.get("sequence_query_id") or "").strip()
        try:
            audit_id = catalog.record_audit(
                space_id,
                [sequence_query_id] if sequence_query_id else [],
                event_id=event_id,
                trigger=trigger,
                principal_id=principal_id,
                detail=audit_detail,
                parameter_map=resolved,
            )
        except Exception as audit_err:  # never let audit failures break a run
            sys.stderr.write(f"audit-log error: {audit_err}\n")
    else:
        queue = [str(q) for q in stored_queue]
        if not catalog.claim_state_active(
            state_id,
            starting_status,
            row.get("progress") if isinstance(row.get("progress"), dict) else None,
            str(row.get("run_start_date") or "") or None,
            _progress_snapshot(
                queue,
                resolved,
                visited,
                loop_state if loop else None,
                wait_state,
                join_arrivals,
                audit_id=audit_id,
            ),
        ):
            current = catalog.fetch_state_package(state_id) or {}
            result = current.get("result")
            return result if isinstance(result, dict) else {
                "status": str(current.get("status") or "active"),
                "state_id": state_id,
                "message": "This sequence run is already being handled.",
            }
        if release_after_claim is not None:
            release_after_claim()

    executed: list[dict[str, Any]] = []
    executed_count = 0
    executed_limit = config.sequence_executed_trace_limit()
    active_budget = config.sequence_run_timeout_seconds()
    active_deadline = time.monotonic() + active_budget
    final_step: dict[str, Any] | None = None
    final_response: dict[str, Any] | None = None
    retry_attempt_by_step: dict[str, int] = {}

    loop_progress = loop_state if loop else None

    while queue:
        if catalog.state_cancel_requested(state_id):
            return _finish_run(
                state_id,
                {
                    "status": "cancelled",
                    "state_id": state_id,
                    "message": (
                        "Sequence stopped at a step boundary. Writes committed by "
                        "completed steps were kept."
                    ),
                    "cancellation_semantics": "stop_at_step_boundary",
                    "resolved": resolved,
                    **_execution_evidence(executed, executed_count),
                },
                audit_id=audit_id,
            )
        if time.monotonic() >= active_deadline:
            return _finish_run(
                state_id,
                {
                    "status": "error",
                    "state_id": state_id,
                    "message": (
                        f"Sequence exceeded its {active_budget}-second active execution "
                        "budget and stopped at a step boundary. Writes committed by "
                        "completed steps were kept."
                    ),
                    "reason": "execution_time_limit",
                    "cancellation_semantics": "stop_at_step_boundary",
                    "resolved": resolved,
                    **_execution_evidence(executed, executed_count),
                },
                audit_id=audit_id,
            )

        complete_pending_wait = False
        retry_resume_attempt = 0
        if wait_state:
            if not execution_wait.wait_due(wait_state):
                return _park_waiting(
                    state_id,
                    queue,
                    resolved,
                    visited,
                    loop_progress,
                    wait_state,
                    step_id=queue[0] if queue else None,
                    join_arrivals=join_arrivals,
                    audit_id=audit_id,
                )
            if str(wait_state.get("kind") or "") == "retry_backoff":
                try:
                    retry_resume_attempt = max(1, int(wait_state.get("attempt") or 1))
                except (TypeError, ValueError):
                    retry_resume_attempt = 1
            wait_state = {}
            complete_pending_wait = True

        step_id = queue[0]
        step = steps_by_id.get(step_id)
        if step is None or step_id in visited:
            queue.pop(0)
            continue

        # Pre-test the loop before its first pass. A for of zero, an already-false
        # condition, or an empty for-each row set skips the body without running it
        # (and without prompting for the entry step's inputs), continuing from the
        # tail's exit edges instead.
        if loop and step_id == loop_entry and not loop_state.get("entered"):
            loop_state["entered"] = True
            try:
                enter_body = _should_enter_loop_body(loop, loop_state, resolved)
            except ValueError as exc:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(exc),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )
            if not enter_body:
                _seed_loop_collect(loop, loop_state, resolved)
                queue.pop(0)
                tail = steps_by_id.get(loop_tail) or {"id": loop_tail, "next": []}
                execution_join.enqueue_from(
                    tail,
                    _loop_exit_targets(loop, steps_by_id, resolved),
                    queue,
                    steps_by_id,
                    visited,
                    join_arrivals,
                )
                continue
            # What the loop inherits: caller input plus anything the steps before it
            # resolved. These are off-limits to iteration-boundary clearing.
            _seed_loop_collect(loop, loop_state, resolved)
            loop_state["inherited"] = sorted(resolved)
            _bind_loop_item(loop, loop_state, resolved)

        step_defaults = _collect_step_defaults(step)

        interactive = trigger == "manual"
        unresolved = _unresolved_required_params(
            step, resolved, response_param_names, step_defaults, interactive
        )
        if unresolved:
            snapshot = _progress_snapshot(
                queue,
                resolved,
                visited,
                loop_progress,
                wait_state,
                join_arrivals,
                audit_id=audit_id,
            )
            if not catalog.transition_active_state(state_id, "pending", snapshot):
                stored = catalog.fetch_state_package(state_id) or {}
                result = stored.get("result")
                return result if isinstance(result, dict) else {
                    "status": "cancelled",
                    "state_id": state_id,
                    "message": "Sequence stopped before it could request input.",
                }
            _sync_audit_parameter_map(audit_id, resolved)
            return {
                "status": "pending",
                "state_id": state_id,
                "step_id": step_id,
                "parameters": _pending_step_parameters(
                    step, response_param_names, resolved
                ),
                "resolved": resolved,
            }

        _apply_step_defaults(step_defaults, resolved)

        if str(step.get("kind") or "").strip() == "wait" and not complete_pending_wait:
            try:
                spec = execution_wait.park_spec_for_step(step, resolved)
            except ValueError as e:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(e),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )
            if spec is not None:
                return _park_waiting(
                    state_id,
                    queue,
                    resolved,
                    visited,
                    loop_progress,
                    spec,
                    step_id=step_id,
                    join_arrivals=join_arrivals,
                    audit_id=audit_id,
                )

        minted = _mint_auto_ids(step, resolved)
        if minted:
            catalog.update_state_progress(
                state_id,
                _progress_snapshot(
                    queue,
                    resolved,
                    visited,
                    loop_progress,
                    wait_state,
                    join_arrivals,
                    audit_id=audit_id,
                ),
            )
            _sync_audit_parameter_map(audit_id, resolved)

        retryable = execution_call.is_retryable_step(step)
        attempt = 1
        if retryable:
            if retry_resume_attempt:
                attempt = retry_resume_attempt
                retry_resume_attempt = 0
            else:
                attempt = retry_attempt_by_step.get(step_id, 1)
            try:
                execution_call.timeout_seconds(
                    step, resolved, execution_call.default_timeout_seconds(step)
                )
                execution_call.max_attempts(step)
                execution_call.backoff_seconds(step, resolved)
            except ValueError as e:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(e),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )

        if not retryable:
            queue.pop(0)
            visited.add(step_id)

        try:
            response = _execute_step(space_id, step, resolved)
        except Exception as err:
            # Report the failure and leave the run inactive, but keep the progress
            # written before this step. Wiping it would mint a second id on retry.
            _sync_audit_parameter_map(audit_id, resolved)
            payload = {
                "status": "error",
                "state_id": state_id,
                "message": str(err),
                "resolved": resolved,
                **_execution_evidence(executed, executed_count),
            }
            try:
                payload = catalog.finish_state_result(
                    state_id, payload, clear_progress=False
                )
            except Exception as persist_err:
                sys.stderr.write(f"state-finish error: {persist_err}\n")
            return payload
        final_step = step
        final_response = response if isinstance(response, dict) else {}
        in_loop_body = bool(loop) and step_id in loop_body
        bound = _bind_query_return_columns(
            step, final_response, resolved, overwrite=in_loop_body
        )
        _bind_transport_outcome(step, final_response, resolved)
        _bind_response_parameters(final_response, response_parameters, resolved)
        if str(step.get("kind") or "").strip() == "operation":
            # After ``ok`` is published, so a collision policy can still decide a
            # write named ok. These names are not added to the loop's derived set:
            # an unmatched assignment leaves the previous iteration's value in place,
            # and the collision policy is how a later pass updates a key.
            try:
                execution_operation.apply(step, resolved)
            except ValueError as e:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(e),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )
        if str(step.get("kind") or "").strip() == "chance":
            try:
                execution_chance.apply(step, resolved)
            except ValueError as e:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(e),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )

        if retryable:
            ok = bool(final_response.get("_ok"))
            if not ok and attempt < execution_call.max_attempts(step):
                next_attempt = attempt + 1
                retry_attempt_by_step[step_id] = next_attempt
                backoff = execution_call.backoff_seconds(step, resolved)
                if backoff > 0:
                    spec = execution_wait.park_spec_for_retry_backoff(
                        backoff, next_attempt
                    )
                    if spec is not None:
                        return _park_waiting(
                            state_id,
                            queue,
                            resolved,
                            visited,
                            loop_progress,
                            spec,
                            step_id=step_id,
                            join_arrivals=join_arrivals,
                            audit_id=audit_id,
                        )
                continue
            retry_attempt_by_step.pop(step_id, None)
            queue.pop(0)
            visited.add(step_id)

        executed_entry = {
            "step_id": step_id,
            "query_id": str(step.get("query_id") or ""),
            "endpoint": str(step.get("endpoint") or ""),
        }
        if str(step.get("kind") or "").strip() == "code":
            executed_entry["kind"] = "code"
            executed_entry["resource_id"] = str(step.get("resource_id") or "")
        elif str(step.get("kind") or "").strip() == "wait":
            executed_entry["kind"] = "wait"
        elif str(step.get("kind") or "").strip() == "join":
            executed_entry["kind"] = "join"
        elif str(step.get("kind") or "").strip() == "operation":
            executed_entry["kind"] = "operation"
        elif str(step.get("kind") or "").strip() == "chance":
            executed_entry["kind"] = "chance"
        if loop and step_id in loop_body:
            # A body step appears once per pass; stamp the pass so a repeated entry
            # in the trace is readable.
            executed_entry["iteration"] = int(loop_state.get("iteration") or 0)
        executed_count += 1
        if len(executed) >= executed_limit:
            # Keep the most recent bounded window: it includes the final iteration
            # and failure boundary, which are more useful than only the first passes.
            del executed[0]
        executed.append(executed_entry)
        # A step may itself block (Neo4j / HTTP). Re-check both guards immediately
        # after it returns, including when it was the final step in the sequence.
        if catalog.state_cancel_requested(state_id):
            return _finish_run(
                state_id,
                {
                    "status": "cancelled",
                    "state_id": state_id,
                    "message": (
                        "Sequence stopped at a step boundary. Writes committed by "
                        "completed steps were kept."
                    ),
                    "cancellation_semantics": "stop_at_step_boundary",
                    "resolved": resolved,
                    **_execution_evidence(executed, executed_count),
                },
                audit_id=audit_id,
            )
        if time.monotonic() >= active_deadline:
            return _finish_run(
                state_id,
                {
                    "status": "error",
                    "state_id": state_id,
                    "message": (
                        f"Sequence exceeded its {active_budget}-second active execution "
                        "budget and stopped at a step boundary. Writes committed by "
                        "completed steps were kept."
                    ),
                    "reason": "execution_time_limit",
                    "cancellation_semantics": "stop_at_step_boundary",
                    "resolved": resolved,
                    **_execution_evidence(executed, executed_count),
                },
                audit_id=audit_id,
            )
        if loop:
            _capture_loop_items(
                loop,
                loop_state,
                step_id,
                response if isinstance(response, dict) else {},
            )
            if in_loop_body:
                # Only values a body step *introduced* are dropped at the boundary; a
                # value bound before the loop (or by the caller) has to survive.
                inherited = set(loop_state.get("inherited") or [])
                accumulators = set(loop_state.get("accumulators") or [])
                derived = loop_state.setdefault("derived", [])
                for name in sorted((bound | minted) - inherited - accumulators):
                    if name not in derived:
                        derived.append(name)

        if loop and step_id == loop_tail:
            _collect_loop_values(loop, loop_state, resolved)
            passing = _passing_targets(step, resolved)
            # The back-edge's own condition still gates it, so an author can stop the
            # loop with an edge guard as well as with the sequence's rule.
            try:
                continue_loop = _should_continue_loop(loop, loop_state, resolved)
            except ValueError as exc:
                return _finish_run(
                    state_id,
                    {
                        "status": "error",
                        "state_id": state_id,
                        "message": str(exc),
                        "resolved": resolved,
                        **_execution_evidence(executed, executed_count),
                    },
                    audit_id=audit_id,
                )
            if loop_entry in passing and continue_loop:
                next_iteration = int(loop_state.get("iteration") or 0) + 1
                if next_iteration >= max_iterations:
                    return _finish_run(
                        state_id,
                        {
                            "status": "error",
                            "state_id": state_id,
                            "message": (
                                f"Loop exceeded its limit of {max_iterations} iterations "
                                "without terminating. Check the loop's exit condition, or "
                                "raise the sequence's maximum iterations."
                            ),
                            "resolved": resolved,
                            **_execution_evidence(executed, executed_count),
                        },
                        audit_id=audit_id,
                    )
                _clear_iteration_state(loop, loop_state, resolved, visited)
                loop_state["iteration"] = next_iteration
                if loop.get("type") == "for_each":
                    loop_state["item_index"] = (
                        int(loop_state.get("item_index") or 0) + 1
                    )
                _bind_loop_item(loop, loop_state, resolved)
                queue.append(loop_entry)
                delay = int(loop.get("delay_seconds") or 0)
                delay_spec = execution_wait.park_spec_for_loop_delay(delay)
                if delay_spec is not None:
                    return _park_waiting(
                        state_id,
                        queue,
                        resolved,
                        visited,
                        loop_progress,
                        delay_spec,
                        step_id=loop_entry,
                        join_arrivals=join_arrivals,
                        audit_id=audit_id,
                    )
            else:
                execution_join.enqueue_from(
                    step,
                    [target for target in passing if target != loop_entry],
                    queue,
                    steps_by_id,
                    visited,
                    join_arrivals,
                )
        else:
            _enqueue_transitions(
                step, resolved, queue, steps_by_id, visited, join_arrivals
            )

    final_result = (
        _classify_final_response(final_step, final_response)
        if final_step is not None and final_response is not None
        else None
    )
    return _finish_run(
        state_id,
        {
            "status": "inactive",
            "state_id": state_id,
            "resolved": resolved,
            **_execution_evidence(executed, executed_count),
            "final_result": final_result,
        },
        audit_id=audit_id,
    )


def stop_execution(
    space_id: str, state_id: str | None = None, sequence_id: str | None = None
) -> dict[str, Any]:
    """Cancel one run, or every in-flight run of a sequence in the space."""
    sid = (space_id or "").strip()
    one = (state_id or "").strip()
    seq = (sequence_id or "").strip()
    if one:
        result = catalog.request_state_cancel(one)
        missing = result.get("status") == "error" and "not found" in str(
            result.get("message") or ""
        ).lower()
        if not missing or not seq:
            return result
        # Stale in-flight id (purged row, tab left open): cancel by sequence instead.
    if not seq:
        return {"status": "error", "message": "state_id or sequence_id is required"}
    stopped: list[str] = []
    results: list[dict[str, Any]] = []
    for row in catalog.list_in_flight_states(sid):
        if str(row.get("sequence_id") or "") != seq:
            continue
        result = catalog.request_state_cancel(str(row.get("state_id") or ""))
        results.append(result)
        stopped.append(str(row.get("state_id") or ""))
    if not stopped:
        return {"status": "inactive", "stopped": []}
    status = "cancelled"
    if any(r.get("status") == "cancelling" for r in results):
        status = "cancelling"
    return {"status": status, "stopped": stopped}
