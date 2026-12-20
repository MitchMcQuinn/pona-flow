"""Package execution routes — create/mutation packages and sequence compose/run."""

from __future__ import annotations

import asyncio
import sqlite3
import sys

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import HTTPException

from .. import (
    auth,
    catalog,
    cypher_utils,
    embeddings,
    execution,
    execution_workers,
    execution_wait,
    packages,
    signoff,
    scheduler,
    schema_currency,
)
from ..auth import Principal
from ..http_utils import (
    bad_request,
    domain_500,
    infer_node_label,
    json_body,
    json_safe,
    require_body_space_id,
    require_query_space_id,
)

router = APIRouter()


@router.post("/api/execute-create")
async def execute_create(
    request: Request, principal: Principal = Depends(auth.current_principal_or_agent)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    auth.require_flow(principal, space_id, "create", infer_node_label(body))
    cypher_statements = body.get("cypher") or []
    sqlite_statements = body.get("sqlite") or []
    if not isinstance(cypher_statements, list) or not isinstance(sqlite_statements, list):
        raise bad_request("cypher and sqlite must be arrays")
    cypher_params = body.get("cypher_params") or {}
    if not isinstance(cypher_params, dict):
        raise bad_request("cypher_params must be an object")
    queries_catalog = body.get("queries_catalog")
    if queries_catalog is not None and not isinstance(queries_catalog, dict):
        raise bad_request("queries_catalog must be an object")
    attributive_labels = body.get("attributive_labels")
    if attributive_labels is not None:
        if not isinstance(attributive_labels, list):
            raise bad_request("attributive_labels must be an array")
        attributive_labels = [
            str(i).strip() for i in attributive_labels if str(i).strip()
        ]
    catalog_labels = body.get("catalog_labels")
    if catalog_labels is not None:
        if not isinstance(catalog_labels, list):
            raise bad_request("catalog_labels must be an array")
        catalog_labels = [str(i).strip() for i in catalog_labels if str(i).strip()]
    # Entity ids this package writes, so re-MERGEing a label the caller already owns is
    # not mistaken for a collision (see packages._assert_attributive_labels_available).
    owner_ids = body.get("attributive_label_owner_ids")
    if owner_ids is not None:
        if not isinstance(owner_ids, list):
            raise bad_request("attributive_label_owner_ids must be an array")
        owner_ids = [str(i).strip() for i in owner_ids if str(i).strip()]
    try:
        result = packages.execute_create_package(
            space_id,
            [str(s) for s in cypher_statements],
            [str(s) for s in sqlite_statements],
            cypher_params,
            queries_catalog=queries_catalog,
            attributive_labels=attributive_labels,
            attributive_label_owner_ids=owner_ids,
            catalog_labels=catalog_labels,
        )
    except ValueError as e:
        raise bad_request(str(e))
    except (RuntimeError, sqlite3.Error, KeyError) as e:
        raise HTTPException(500, str(e))
    return {"space_id": space_id, "result": result}


@router.post("/api/execute-query")
async def execute_query(
    request: Request, principal: Principal = Depends(auth.current_principal_or_agent)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    cypher_statements = body.get("cypher") or []
    sqlite_statements = body.get("sqlite") or []
    if not isinstance(cypher_statements, list) or not isinstance(sqlite_statements, list):
        raise bad_request("cypher and sqlite must be arrays")
    cypher_params = body.get("cypher_params") or {}
    if not isinstance(cypher_params, dict):
        raise bad_request("cypher_params must be an object")
    declared = body.get("parameters")
    if declared is not None and not isinstance(declared, list):
        raise bad_request("parameters must be an array")
    operation = str(body.get("operation") or "read").strip().lower()
    if operation not in ("read", "update", "delete"):
        raise bad_request("operation must be read, update, or delete")
    auth.require_flow(principal, space_id, operation, infer_node_label(body))
    try:
        result = packages.execute_mutation_package(
            space_id,
            [str(s) for s in cypher_statements],
            [str(s) for s in sqlite_statements],
            cypher_params,
            operation=operation,
            declared=declared if isinstance(declared, list) else None,
        )
    except embeddings.EmbeddingsUnavailable as e:
        # A vector-search read cannot degrade: the query text must be embedded with the
        # same model, so there is no partial answer to return.
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise bad_request(str(e))
    except (RuntimeError, sqlite3.Error, KeyError) as e:
        raise HTTPException(500, str(e))
    # After an INSTANCE update, release the is_current marker from any instance of the
    # touched label(s) that now fully conforms to its SCHEMA (filled in the required property).
    if operation == "update" and infer_node_label(body) == "INSTANCE":
        labels: set[str] = set()
        for stmt in cypher_statements:
            for m in cypher_utils.ATTR_LABEL_RE.finditer(str(stmt or "")):
                label = m.group(1).strip()
                if label:
                    labels.add(label)
        schema_currency.reconcile_labels(space_id, labels)
        # An updated record's stored vector describes its old text. A *created* record
        # needs no marker: it has no vector, which the reindex already treats as pending.
        embeddings.mark_labels_stale(space_id, labels)
        # Re-embedding is deferred, not skipped: ask the periodic job to sweep sooner than
        # its next tick. Requests coalesce, so a burst of updates still costs one sweep.
        scheduler.request_embedding_sweep()
    return {"space_id": space_id, "result": result}


@router.post("/api/sequence/compose")
async def sequence_compose(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    query_id = (str(body.get("query_id") or "")).strip()
    if not query_id:
        raise bad_request("query_id is required")
    # Composing walks the STEP chain (a read), and the resulting package may only be
    # run if the principal can run that sequence.
    auth.require_flow(principal, space_id, "read", "STEP")
    if catalog.fetch_query_for_compose(query_id, space_id) is None:
        raise HTTPException(404, "sequence not found")
    auth.require_sequence_run(principal, space_id, query_id)
    try:
        return execution.compose_and_store(space_id, query_id, owner_id=principal.user_id)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        # A missing cycle, a second cycle, a bad loop config, or a join with no
        # inbound arm is an authoring problem. Keep the message compose already
        # raises; do not turn it into 500.
        raise bad_request(str(e))
    except Exception as e:
        sys.stderr.write(f"sequence-compose error: {e}\n")
        raise HTTPException(500, str(e))


@router.post("/api/sequence/preview-parameters")
async def sequence_preview_parameters(
    request: Request, principal: Principal = Depends(auth.current_principal_or_agent)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    auth.require_flow(principal, space_id, "read", "STEP")
    sequence_id = str(body.get("sequence_id") or "").strip()
    entry_step = str(body.get("entry_step") or "").strip()
    traversal = str(body.get("traversal") or "downstream").strip() or "downstream"
    if traversal not in ("single", "downstream"):
        traversal = "downstream"
    if not sequence_id and not entry_step:
        raise bad_request("sequence_id or entry_step is required")
    if sequence_id:
        auth.require_sequence_run(principal, space_id, sequence_id)
    try:
        return execution.preview_sequence_inputs(
            space_id,
            sequence_id=sequence_id or None,
            entry_step=entry_step or None,
            traversal=traversal,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except Exception as e:
        sys.stderr.write(f"sequence-preview-parameters error: {e}\n")
        raise HTTPException(500, str(e))


@router.post("/api/sequence/run")
async def sequence_run(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    state_id = (str(body.get("state_id") or "")).strip()
    params = body.get("params")
    if not isinstance(params, dict):
        params = {}
    if not state_id:
        raise bad_request("state_id is required")
    auth.require_space_access(principal, space_id)
    stored = catalog.fetch_state_package(state_id)
    stored_space = str((stored or {}).get("package", {}).get("space_id") or "").strip()
    if not stored or stored_space != space_id:
        raise HTTPException(404, "state not found")
    # Gate on the sequence behind this state package (superadmin/owner bypass inside).
    if not principal.is_superadmin:
        seq_id = str((stored or {}).get("package", {}).get("sequence_query_id") or "").strip()
        if seq_id:
            auth.require_sequence_run(principal, space_id, seq_id)
    try:
        return await execution_workers.run(
            execution.run_execution,
            space_id, state_id, params, principal_id=principal.user_id
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except embeddings.EmbeddingsUnavailable as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise bad_request(str(e))
    except Exception as e:
        sys.stderr.write(f"sequence-run error: {e}\n")
        raise HTTPException(500, str(e))


@router.get("/api/sequence/in-flight")
def sequence_in_flight(
    space_id: str = Query(""),
    principal: Principal = Depends(auth.current_principal),
):
    sid = require_query_space_id(space_id)
    auth.require_space_access(principal, sid)
    with domain_500():
        items = catalog.list_in_flight_states(sid)
    return {"space_id": sid, "runs": items}


@router.get("/api/sequence/status")
def sequence_status(
    state_id: str = Query(""),
    principal: Principal = Depends(auth.current_principal_or_agent),
):
    """Read one run. A signed-in user or an agent key for the run's space may call it.

    Returning a finished result marks it read, so a later purge can drop it once
    the caller has collected it. Waiting and pending polls do not. An error that
    kept its queue is still retryable, so that poll does not count as a read.
    """
    sid = (state_id or "").strip()
    if not sid:
        raise bad_request("state_id is required")
    row = catalog.fetch_state_package(sid)
    if not row:
        raise HTTPException(404, "state not found")
    package = row.get("package") or {}
    space_id = str(package.get("space_id") or "").strip()
    if not space_id:
        raise HTTPException(404, "state not found")
    auth.require_space_access(principal, space_id)
    status = str(row.get("status") or "inactive")
    progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
    wait = progress.get("wait") if isinstance((progress or {}).get("wait"), dict) else {}
    stored = row.get("result") if isinstance(row.get("result"), dict) else None
    terminal = status in ("inactive", "cancelled") and str(row.get("run_start_date") or "").strip()
    if terminal and not catalog.state_resume_cursor(row):
        catalog.mark_state_result_read(sid)
    if status in ("inactive", "cancelled") and stored:
        body = stored
    elif status == "pending":
        body = {
            "status": "pending",
            "state_id": sid,
            "resolved": (progress or {}).get("resolved") or {},
            "queue": (progress or {}).get("queue") or [],
        }
    elif status == "waiting":
        queue = (progress or {}).get("queue") if isinstance((progress or {}).get("queue"), list) else []
        step_id = str(queue[0]) if queue else None
        body = execution_wait.waiting_payload(sid, wait or {}, step_id=step_id)
        view = signoff.waiting_view(row)
        if view.get("event_name"):
            body["event_name"] = view.get("event_name")
        if view.get("step_name"):
            body["step_name"] = view.get("step_name")
    else:
        body = {
            "status": status,
            "state_id": sid,
            "sequence_id": str(package.get("sequence_query_id") or ""),
            "resolved": (progress or {}).get("resolved") or {},
        }
    # A parameter stored as NaN or Infinity must not make this run's status 500.
    return json_safe(body)


@router.post("/api/sequence/sign-off")
async def sequence_sign_off(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    """Approve or reject a run parked on an event wait, then return its outcome."""
    body = await json_body(request)
    space_id = require_body_space_id(body)
    auth.require_space_access(principal, space_id)
    state_id = str(body.get("state_id") or "").strip()
    if not state_id:
        raise bad_request("state_id is required")
    stored = catalog.fetch_state_package(state_id)
    stored_space = str(
        (stored or {}).get("package", {}).get("space_id") or ""
    ).strip()
    if not stored or stored_space != space_id:
        raise HTTPException(404, "state not found")
    if not principal.is_superadmin:
        seq_id = str((stored or {}).get("package", {}).get("sequence_query_id") or "").strip()
        if seq_id:
            auth.require_sequence_run(principal, space_id, seq_id)
    try:
        signoff.normalize_decision(body.get("decision"))
        signoff.parked_event_wait(stored)
    except ValueError as e:
        raise bad_request(str(e))
    try:
        return await execution_workers.run(
            signoff.sign_off_run,
            space_id,
            state_id,
            body.get("decision"),
            str(body.get("comment") or "").strip() or None,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise bad_request(str(e))
    except Exception as e:
        sys.stderr.write(f"sequence-sign-off error: {e}\n")
        raise HTTPException(500, str(e))


@router.post("/api/sequence/stop")
async def sequence_stop(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    body = await json_body(request)
    space_id = require_body_space_id(body)
    auth.require_space_access(principal, space_id)
    state_id = str(body.get("state_id") or "").strip()
    sequence_id = str(body.get("sequence_id") or "").strip()
    if state_id:
        stored = catalog.fetch_state_package(state_id)
        stored_space = str(
            (stored or {}).get("package", {}).get("space_id") or ""
        ).strip()
        if not stored or stored_space != space_id:
            raise HTTPException(404, "state not found")
    if sequence_id and catalog.fetch_query_for_compose(sequence_id, space_id) is None:
        raise HTTPException(404, "sequence not found")
    if state_id and not principal.is_superadmin:
        seq_id = str((stored or {}).get("package", {}).get("sequence_query_id") or "").strip()
        if seq_id:
            auth.require_sequence_run(principal, space_id, seq_id)
    elif sequence_id and not principal.is_superadmin:
        auth.require_sequence_run(principal, space_id, sequence_id)
    try:
        return await asyncio.to_thread(
            execution.stop_execution,
            space_id,
            state_id or None,
            sequence_id or None,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except Exception as e:
        sys.stderr.write(f"sequence-stop error: {e}\n")
        raise HTTPException(500, str(e))
