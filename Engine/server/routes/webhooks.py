"""Agent-callable sequence webhooks + the unauthenticated external event receiver.

The sequence routes mirror the UI's compose+run flow as a single inbound call so
external callers (and the per-space MCP server) can drive a sequence directly. Both
accept either a Clerk JWT (humans) or an ``stg_`` agent key, and reuse the same
per-sequence RBAC authorization as the UI run path.

The ``/api/hooks/{ingest_token}`` receiver is unauthenticated by Clerk/agent key:
external services (Slack, Zapier, email->webhook gateways, ...) cannot hold those
credentials. The high-entropy ingest token in the URL is the secret; an optional
per-event HMAC shared secret adds payload-integrity verification. The handler is
deliberately defensive (never 500 on a bad payload) so a misbehaving provider can't
get its hook auto-disabled.

``POST /api/hooks/{ingest_token}/test`` is the same door with the sequences left
off: it verifies the signature, stores the payload, and returns. The event builder
polls that capture so someone wiring the hook can see the body they just sent.
"""

from __future__ import annotations

import sys

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import HTTPException

from .. import (
    auth,
    catalog,
    execution_join,
    execution_loop,
    execution_workers,
    external_triggers,
    rbac,
    sequence_service,
    spaces,
)
from ..auth import Principal
from ..http_utils import (
    DOMAIN_ERRORS,
    JSONTooDeep,
    NON_FINITE_JSON,
    NonFiniteNumber,
    bad_request,
    domain_500,
    json_body,
    loads_json_text,
)

router = APIRouter()

# Inbound hook bodies, live and test. A capture is a debugging aid; the live
# receiver uses the same cap so one provider cannot park a huge document on the
# worker that also serves status and the audit log.
_MAX_HOOK_BODY_BYTES = 256 * 1024


def _load_external_event(ingest_token: str) -> dict:
    """Resolve an external event by ingest token, or raise 404/500."""
    token = (ingest_token or "").strip()
    if not token:
        raise HTTPException(404, "unknown ingest token")
    try:
        event = catalog.get_event_by_ingest_token(token)
    except DOMAIN_ERRORS as e:
        sys.stderr.write(f"external-ingest lookup error: {e}\n")
        raise HTTPException(500, "lookup failed")
    if event is None or str(event.get("type") or "") != "external":
        raise HTTPException(404, "unknown ingest token")
    return event


def _payload_from_raw(raw: bytes) -> object:
    """Parse an inbound body the same way the live receiver does.

    Non-finite numbers (``NaN``, ``Infinity``, ``1e999``) and a document nested
    too deeply for the decoder are refused with HTTP 400. Other non-JSON bodies
    stay as raw text so a form post does not disable the provider's hook.
    """
    if not raw:
        return {}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"raw": raw.decode("utf-8", "replace")}
    try:
        return loads_json_text(text)
    except NonFiniteNumber:
        raise bad_request(NON_FINITE_JSON)
    except JSONTooDeep as exc:
        raise bad_request(str(exc))
    except ValueError:
        return {"raw": text}


@router.get("/api/spaces/{space_id}/sequences")
def webhook_list_sequences(
    space_id: str,
    principal: Principal = Depends(auth.current_principal_or_agent),
):
    """Discovery: the runnable sequences in a space and their parameter schemas.

    This is the shape a per-space MCP server will expose as ``tools/list``; only
    sequences the principal is permitted to run are advertised."""
    sid = (space_id or "").strip()
    if not sid:
        raise bad_request("space_id is required")
    auth.require_space_access(principal, sid)
    with domain_500():
        all_sequences = sequence_service.list_runnable_sequences(sid)
    perms = auth.effective_permissions(principal, sid)
    runnable = [
        s
        for s in all_sequences
        if principal.is_superadmin
        or rbac.perms_allow_sequence(perms, str(s.get("id") or ""))
    ]
    return {"space_id": sid, "sequences": runnable}


@router.post("/api/spaces/{space_id}/sequences/{sequence_id}/run")
async def webhook_run_sequence(
    space_id: str,
    sequence_id: str,
    request: Request,
    principal: Principal = Depends(auth.current_principal_or_agent),
):
    """Inbound webhook: compose+run a sequence in one call (or resume a paused run).

    Body: ``{"params": {...}, "state_id": "optional-resume-token"}``. Returns the
    executor's pending (with required ``parameters``) / inactive (with
    ``final_result``) shape verbatim — the human-in-the-loop contract."""
    sid = (space_id or "").strip()
    seq_id = (sequence_id or "").strip()
    if not sid or not seq_id:
        raise bad_request("space_id and sequence_id are required")
    body = await json_body(request)
    if "params" in body:
        params = body.get("params")
        if not isinstance(params, dict):
            raise bad_request("params must be an object")
    else:
        params = {}
    state_id = str(body.get("state_id") or "").strip() or None
    # Superadmin access skips the space lookup, so an unknown id used to fall
    # through to compose and answer HTTP 500. Keep the existing message.
    try:
        spaces.get_space_row(sid)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if catalog.fetch_query_for_compose(seq_id, sid) is None:
        raise HTTPException(404, "sequence not found")
    auth.require_sequence_run(principal, sid, seq_id)
    # When resuming, make sure the stored package belongs to the named sequence
    # (and the caller may run whatever sequence actually composed it).
    if state_id:
        stored = catalog.fetch_state_package(state_id)
        stored_space = str(
            (stored or {}).get("package", {}).get("space_id") or ""
        ).strip()
        if not stored or stored_space != sid:
            raise HTTPException(404, "state not found")
        stored_seq = str(
            (stored or {}).get("package", {}).get("sequence_query_id") or ""
        ).strip()
        if stored_seq != seq_id:
            raise HTTPException(404, "state not found")
    try:
        return await execution_workers.run(
            sequence_service.run_sequence_once,
            sid,
            seq_id,
            params,
            state_id=state_id,
            owner_id=principal.user_id,
            trigger="webhook",
            principal_id=principal.user_id,
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        message = str(e)
        if message.startswith("Unknown space id"):
            raise HTTPException(404, message)
        # A stored for/while that tests an undeclared name, or a join that
        # cannot run, is an authoring mistake. Answer with the compose reason
        # instead of HTTP 500.
        if execution_loop.is_for_while_undeclared_name_error(message):
            raise bad_request(message)
        if execution_join.is_join_policy_error(message):
            raise bad_request(message)
        sys.stderr.write(f"sequence-webhook error: {e}\n")
        raise HTTPException(500, message)
    except Exception as e:
        sys.stderr.write(f"sequence-webhook error: {e}\n")
        raise HTTPException(500, str(e))


@router.post("/api/hooks/{ingest_token}")
async def external_event_ingest(ingest_token: str, request: Request):
    """Inbound webhook: fire an external event's sequences from a posted payload.

    Resolves the event by ``ingest_token``, optionally verifies an HMAC signature
    (``X-Pona-Signature``) over the raw body, matches the payload against the
    event's filters, maps payload fields into sequence parameters, and dispatches
    the target sequences (trigger ``external``). Returns ``accepted`` / ``ignored``
    with a 200 so providers keep the hook enabled."""
    event = _load_external_event(ingest_token)
    if not int(event.get("enabled") or 0):
        raise HTTPException(403, "event is disabled")

    config_pkg = event.get("external_package") or {}
    raw = await request.body()
    if len(raw) > _MAX_HOOK_BODY_BYTES:
        raise HTTPException(413, "payload too large")
    if not external_triggers.verify_signature(
        config_pkg.get("secret"), raw, request.headers.get("X-Pona-Signature")
    ):
        raise HTTPException(401, "invalid signature")

    payload = _payload_from_raw(raw)

    try:
        if not external_triggers.matches(config_pkg, payload):
            return {"status": "ignored"}
        result = await execution_workers.run(
            external_triggers.dispatch_external_event, event, payload
        )
    except Exception as e:  # never surface internals; keep the provider happy
        sys.stderr.write(f"external-ingest dispatch error: {e}\n")
        raise HTTPException(500, "dispatch failed")
    return {"status": "accepted", **result}


@router.post("/api/hooks/{ingest_token}/test")
async def external_event_test_ingest(ingest_token: str, request: Request):
    """Capture a sample payload for the event builder without running sequences.

    Same token and optional HMAC check as the live receiver. Disabled events still
    capture, so a hook can be inspected before it is turned on. Filters are not
    applied: the point is to see the body that arrived.
    """
    event = _load_external_event(ingest_token)
    config_pkg = event.get("external_package") or {}
    raw = await request.body()
    if len(raw) > _MAX_HOOK_BODY_BYTES:
        raise HTTPException(413, "payload too large")
    if not external_triggers.verify_signature(
        config_pkg.get("secret"), raw, request.headers.get("X-Pona-Signature")
    ):
        raise HTTPException(401, "invalid signature")
    payload = _payload_from_raw(raw)
    try:
        capture = catalog.record_event_test_capture(
            str(event.get("id") or ""),
            payload,
            content_type=request.headers.get("content-type"),
        )
    except Exception as e:
        sys.stderr.write(f"external-ingest test capture error: {e}\n")
        raise HTTPException(500, "capture failed")
    return {"status": "captured", "received_at": capture["received_at"]}
