"""Human sign-off for a run parked on an event wait.

The workbench posts approve or reject here. The parked run is resumed with that
decision; other waiters on the same event stay parked.
"""

from __future__ import annotations

from typing import Any

from . import catalog, execution, execution_contract, execution_wait, external_triggers

APPROVED = "approved"
REJECTED = "rejected"


def normalize_decision(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text in ("approved", "approve"):
        return APPROVED
    if text in ("rejected", "reject"):
        return REJECTED
    raise ValueError("Sign-off needs approve or reject.")


def parked_event_wait(row: dict[str, Any] | None) -> dict[str, Any]:
    """Return the event-wait spec for a parked run, or raise ValueError."""
    if not row:
        raise ValueError("state not found")
    if str(row.get("status") or "") != "waiting":
        raise ValueError("This run is not waiting for a sign-off.")
    progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
    wait = progress.get("wait") if isinstance(progress.get("wait"), dict) else {}
    if str(wait.get("kind") or "") != "event":
        raise ValueError("This run is not waiting for a sign-off.")
    event_id = str(wait.get("event_id") or "").strip()
    if not event_id:
        raise ValueError("This run is not waiting for a sign-off.")
    return wait


def _step_label(package: dict[str, Any], step_id: str | None) -> str | None:
    if not step_id:
        return None
    for step in package.get("steps") or []:
        if isinstance(step, dict) and str(step.get("id") or "") == str(step_id):
            label = str(step.get("label") or step.get("name") or "").strip()
            return label or None
    return None


def waiting_view(row: dict[str, Any]) -> dict[str, Any]:
    """Names the event and step a parked run is waiting for."""
    package = row.get("package") if isinstance(row.get("package"), dict) else {}
    progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
    wait = progress.get("wait") if isinstance(progress.get("wait"), dict) else {}
    queue = progress.get("queue") if isinstance(progress.get("queue"), list) else []
    step_id = str(queue[0]) if queue else None
    event_id = str(wait.get("event_id") or "").strip() or None
    event_name = None
    if event_id:
        event = catalog.get_event(event_id)
        if event:
            event_name = str(event.get("name") or "").strip() or None
    return {
        "event_id": event_id,
        "event_name": event_name,
        "step_id": step_id,
        "step_name": _step_label(package, step_id),
        "reason": str(wait.get("kind") or "") or None,
    }


def _signoff_params(
    event: dict[str, Any],
    row: dict[str, Any],
    decision: str,
    comment: str | None,
    state_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    payload: dict[str, Any] = {"decision": decision, "state_id": state_id}
    if comment:
        payload["comment"] = comment
    package = event.get("external_package") if isinstance(event.get("external_package"), dict) else {}
    params = external_triggers.extract_params(package, payload)
    params["decision"] = decision
    params["state_id"] = state_id
    run_package = row.get("package") if isinstance(row.get("package"), dict) else {}
    progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
    steps = run_package.get("steps") if isinstance(run_package.get("steps"), list) else []
    accepted = execution_contract.accepted_input_names(steps, run_package.get("loop"))
    if comment and "comment" in accepted:
        params["comment"] = comment
    for name in execution_wait.gate_input_fields(run_package, progress):
        if name in params and execution_wait._value_carried(params.get(name)):
            continue
        if name in payload and execution_wait._value_carried(payload.get(name)):
            params[name] = payload[name]
        else:
            params[name] = decision
    # Resume refuses undeclared inputs. A one-step wait accepts no decision
    # field; the released event is the signal. Keep decision only when the
    # parked sequence already reads it.
    kept: dict[str, Any] = {"state_id": state_id}
    if "decision" in accepted:
        kept["decision"] = decision
    for name, value in params.items():
        if name in accepted:
            kept[name] = value
    return kept, payload


def sign_off_run(
    space_id: str,
    state_id: str,
    decision: str,
    comment: str | None = None,
) -> dict[str, Any]:
    """Resume one parked event wait with an approve or reject decision."""
    sid = (space_id or "").strip()
    run_id = (state_id or "").strip()
    chosen = normalize_decision(decision)
    note = str(comment or "").strip() or None
    row = catalog.fetch_state_package(run_id)
    package = (row or {}).get("package") if isinstance((row or {}).get("package"), dict) else {}
    stored_space = str(package.get("space_id") or "").strip()
    if not row or stored_space != sid:
        raise ValueError("state not found")
    wait = parked_event_wait(row)
    event_id = str(wait.get("event_id") or "").strip()
    event = catalog.get_event(event_id)
    if not event or str(event.get("space_id") or "").strip() != sid:
        raise ValueError("event not found")
    params, payload = _signoff_params(event, row, chosen, note, run_id)
    if not execution_wait.event_addresses_waiter(row, params, payload):
        raise ValueError("This sign-off does not match the parked run.")
    progress = dict(row.get("progress") or {}) if isinstance(row.get("progress"), dict) else {}
    wait_now = dict(progress.get("wait") or {}) if isinstance(progress.get("wait"), dict) else {}
    wait_now["released"] = True
    progress["wait"] = wait_now
    catalog.update_state_progress(run_id, progress)
    try:
        resumed = execution.run_execution(
            sid, run_id, dict(params), trigger="sign-off", event_id=event_id
        )
        if str((resumed or {}).get("status") or "") == "error":
            raise ValueError(str(resumed.get("message") or "The sign-off did not resume this run."))
    except Exception:
        current = catalog.fetch_state_package(run_id) or {}
        if str(current.get("status") or "") == "waiting":
            wait_now["released"] = False
            progress["wait"] = wait_now
            catalog.update_state_progress(run_id, progress)
        raise
    finished = catalog.fetch_state_package(run_id) or {}
    status = str(finished.get("status") or "")
    stored = finished.get("result") if isinstance(finished.get("result"), dict) else None
    view = waiting_view(row)
    if status in ("inactive", "cancelled") and stored:
        out = dict(stored)
        out["decision"] = chosen
        out["event_name"] = view.get("event_name")
        out["step_name"] = view.get("step_name")
        return out
    if status == "waiting":
        progress = finished.get("progress") if isinstance(finished.get("progress"), dict) else {}
        wait_now = progress.get("wait") if isinstance(progress.get("wait"), dict) else {}
        queue = progress.get("queue") if isinstance(progress.get("queue"), list) else []
        step_id = str(queue[0]) if queue else None
        body = execution_wait.waiting_payload(run_id, wait_now or {}, step_id=step_id)
        body["decision"] = chosen
        return body
    if status == "pending":
        progress = finished.get("progress") if isinstance(finished.get("progress"), dict) else {}
        return {
            "status": "pending",
            "state_id": run_id,
            "decision": chosen,
            "resolved": progress.get("resolved") or {},
            "queue": progress.get("queue") or [],
        }
    return {
        "status": status or "inactive",
        "state_id": run_id,
        "decision": chosen,
        "resolved": (stored or {}).get("resolved") if stored else {},
    }
