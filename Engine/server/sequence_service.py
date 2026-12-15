"""
Transport-agnostic sequence execution service.

Purpose in the project
----------------------
This module is the shared seam between the inbound HTTP webhook (this phase) and the
per-space MCP server (next phase). Both transports call the same two primitives, so the
run semantics — including the human-in-the-loop pause that returns required parameters —
live in exactly one place:

- ``run_sequence_once`` composes + runs a sequence in a single call (or resumes a paused
  run when given a ``state_id``), returning the executor's pending/inactive/error dict.
- ``list_runnable_sequences`` enumerates the triggerable sequences in a space with their
  aggregated parameter schema, which becomes an MCP tool's ``inputSchema`` later.

It deliberately wraps ``execution`` rather than reimplementing it: the executor remains
the single source of truth for the resumable state machine.
"""

from __future__ import annotations

import sys
import threading
from typing import Any, Callable

from . import catalog, execution

# Serializes compose → claim for one sequence and owner. compose_and_store deletes
# that owner's previous unrun package before inserting the new one. Two runs that
# start together used to delete each other's row in the gap before claim, and the
# caller then polled a state_id that no longer existed. The lock covers only that
# gap: it is released as soon as the new row is claimed (status active).
_start_guard = threading.Lock()
_start_locks: dict[tuple[str, str, str], threading.Lock] = {}


def _compose_run_release(space_id: str, sequence_id: str, owner_id: str | None) -> Callable[[], None]:
    key = ((space_id or "").strip(), (sequence_id or "").strip(), (owner_id or "").strip())
    with _start_guard:
        lock = _start_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _start_locks[key] = lock
    lock.acquire()
    open_lock = True

    def release() -> None:
        nonlocal open_lock
        if open_lock:
            open_lock = False
            lock.release()

    return release


def run_sequence_once(
    space_id: str,
    sequence_id: str,
    params: dict[str, Any] | None = None,
    state_id: str | None = None,
    owner_id: str | None = None,
    trigger: str = "webhook",
    principal_id: str | None = None,
    event_id: str | None = None,
    audit_detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Compose-and-run a sequence in one call, or resume a paused run.

    When ``state_id`` is omitted, the sequence is composed into a fresh EXECUTION
    package and run from the start. When ``state_id`` is supplied, the existing
    (paused) package is resumed with the new ``params`` — this is how a caller answers
    the required parameters returned by an earlier ``pending`` response.

    Returns the executor result dict verbatim, always carrying ``state_id`` so the
    caller can resume:
      - ``{"status": "pending", "state_id", "step_id", "parameters": [...], ...}``
      - ``{"status": "inactive", "state_id", "resolved", "executed", "final_result"}``
      - ``{"status": "error", "message": ...}``
    """
    sid = (space_id or "").strip()
    seq_id = (sequence_id or "").strip()
    resume_state = (state_id or "").strip()
    run_params = dict(params or {})

    if resume_state:
        return execution.run_execution(
            sid,
            resume_state,
            run_params,
            trigger=trigger,
            principal_id=principal_id,
            event_id=event_id,
            audit_detail=audit_detail,
        )

    # Hold the compose→claim lock until the new row is active, then let the run
    # proceed alongside any other run of this sequence.
    release_start = _compose_run_release(sid, seq_id, owner_id)
    try:
        composed = execution.compose_and_store(sid, seq_id, owner_id=owner_id)
        new_state_id = str(composed.get("state_id") or "")
        if not new_state_id:
            return {"status": "error", "message": "failed to compose sequence"}
        return execution.run_execution(
            sid,
            new_state_id,
            run_params,
            trigger=trigger,
            principal_id=principal_id,
            event_id=event_id,
            audit_detail=audit_detail,
            release_after_claim=release_start,
        )
    finally:
        release_start()


def list_runnable_sequences(space_id: str) -> list[dict[str, Any]]:
    """
    Enumerate the triggerable sequences in a space with an aggregated parameter schema.

    Listing uses catalog flags only (``kind == 'sequence'`` and ``runtime_enabled`` /
    ``triggerable``); parameter aggregation is best-effort: it composes each sequence's
    EXECUTION package and unions the parameters across its steps, dropping any satisfied
    by an upstream step response, minted ``auto_generate`` ids, or sequence-level
    bindings. A sequence whose graph can't be composed is still listed with an empty
    parameter list. This shape maps onto an MCP tool's ``inputSchema`` in the next phase.
    """
    sid = (space_id or "").strip()
    sequences: list[dict[str, Any]] = []
    for q in catalog.fetch_saved_queries(sid):
        if q.get("kind") != "sequence" or not int(q.get("runtime_enabled") or 0):
            continue
        if int(q.get("suspended") or 0):
            continue
        seq_id = str(q.get("id") or "")
        detail = catalog.fetch_query_for_compose(seq_id, sid) or {}
        if not int(detail.get("triggerable", 1)):
            continue
        sequences.append(
            {
                "id": seq_id,
                "name": q.get("name"),
                "group_title": q.get("group_title"),
                "description": str(q.get("description") or ""),
                "parameters": _aggregate_parameters(sid, seq_id),
            }
        )
    return sequences


def _aggregate_parameters(space_id: str, sequence_id: str) -> list[dict[str, Any]]:
    """Union of caller-supplied parameters across a sequence's steps (best-effort)."""
    try:
        package = execution.compose_execution_package(space_id, sequence_id)
    except Exception as err:  # compose/graph failures must not break discovery
        sys.stderr.write(f"sequence-params error ({sequence_id}): {err}\n")
        return []
    return execution.caller_facing_parameters(package)
