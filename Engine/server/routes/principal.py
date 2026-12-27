"""Current-principal identity/settings + superadmin principal management."""

from __future__ import annotations

import logging
import sys

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import HTTPException

from .. import auth, local_auth, rbac
from ..auth import Principal
from ..http_utils import (
    bad_request,
    enrich_principal_identities,
    domain_500,
    is_valid_timezone,
    json_body,
    value_400_domain_500,
)

router = APIRouter()
log = logging.getLogger("pona_flow.auth")


@router.get("/api/me")
def whoami(principal: Principal = Depends(auth.current_principal)):
    """The authenticated principal's identity + server-level capabilities (UI gating)."""
    return {
        "principal_id": principal.user_id,
        "email": principal.email,
        "display_name": principal.display_name,
        "principal_type": principal.principal_type,
        "is_superadmin": principal.is_superadmin,
        "can_create_spaces": principal.can_create_spaces,
        "timezone": principal.timezone,
        "auth_mode": local_auth.auth_mode(),
        "onboarding_tour_seen": rbac.onboarding_tour_seen_for(
            principal.principal_type, principal.user_id
        ),
        "workbench_mode": rbac.get_workbench_mode(principal.user_id),
    }


@router.post("/api/me/onboarding")
async def update_my_onboarding(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    """Mark the product tour finished/skipped (``seen: true``) or reset it (``false``)."""
    body = await json_body(request)
    seen = body.get("seen")
    if not isinstance(seen, bool):
        raise bad_request("seen (boolean) is required")
    with value_400_domain_500():
        return rbac.set_onboarding_tour_seen(principal.user_id, seen)


@router.post("/api/me/settings")
async def update_my_settings(
    request: Request, principal: Principal = Depends(auth.current_principal)
):
    """Update the signed-in principal's own settings (timezone and workbench mode)."""
    body = await json_body(request)
    result: dict = {"id": principal.user_id}
    try:
        if "timezone" in body:
            tz_raw = body.get("timezone")
            if tz_raw is not None and not isinstance(tz_raw, str):
                raise bad_request("timezone must be a string or null")
            tz = (tz_raw or "").strip() or None
            if tz is not None and not is_valid_timezone(tz):
                raise bad_request("Unknown timezone")
            result.update(rbac.set_user_timezone(principal.user_id, tz))
        if "workbench_mode" in body:
            mode = body.get("workbench_mode")
            if mode not in ("chat", "classic"):
                raise bad_request("workbench_mode must be chat or classic")
            result.update(rbac.set_workbench_mode(principal.user_id, mode))
    except HTTPException:
        raise
    except Exception as e:
        sys.stderr.write(f"me-settings error: {e}\n")
        raise HTTPException(500, str(e))
    if "timezone" not in result:
        result["timezone"] = principal.timezone
    if "workbench_mode" not in result:
        result["workbench_mode"] = rbac.get_workbench_mode(principal.user_id)
    return result


@router.get("/api/principals")
def list_principals(_p: Principal = Depends(auth.require_instance_admin)):
    """Superadmin-only: all principals + their server-level capabilities."""
    enrich_principal_identities()
    with domain_500():
        return {"principals": rbac.list_principals()}


@router.post("/api/principals/update")
async def principals_update(
    request: Request, _p: Principal = Depends(auth.require_instance_admin)
):
    body = await json_body(request)
    principal_id = str(body.get("principal_id") or "").strip()
    if not principal_id:
        raise bad_request("principal_id is required")
    if not isinstance(body.get("can_create_spaces"), bool):
        raise bad_request("can_create_spaces (boolean) is required")
    with value_400_domain_500():
        return rbac.set_can_create_spaces(principal_id, bool(body.get("can_create_spaces")))


@router.post("/api/principals/password")
async def principals_reset_password(
    request: Request, admin: Principal = Depends(auth.require_instance_admin)
):
    """Instance admin sets a new password for a local account that forgot theirs.

    The local instance has no mail path, so recovery is an admin reset rather than a
    self-service email. Every session for the target account is revoked. Resetting
    your own password re-issues this browser's session so the admin stays signed in.
    """
    if local_auth.auth_mode() != local_auth.MODE_LOCAL:
        raise HTTPException(
            404, "Built-in accounts are disabled on this instance (PONA_FLOW_AUTH_MODE=clerk)."
        )
    body = await json_body(request)
    new_password = body.get("new_password")
    if not isinstance(new_password, str):
        raise bad_request("new_password is required")
    principal_id = str(body.get("principal_id") or "").strip()
    email = body.get("email")
    if not principal_id:
        if not isinstance(email, str) or not email.strip():
            raise bad_request("principal_id or email is required")
        try:
            normalized = local_auth.normalize_email(email)
        except ValueError as e:
            raise bad_request(str(e))
        found = local_auth.find_user_id_by_email(normalized)
        if found is None:
            raise HTTPException(404, "No local account exists for that email.")
        principal_id = found
    try:
        local_auth.set_password(principal_id, new_password)
    except ValueError as e:
        message = str(e)
        if "No local credentials" in message:
            raise HTTPException(404, message)
        raise bad_request(message)
    log.info("Instance admin %s reset a local account password.", admin.user_id)
    if principal_id == admin.user_id:
        from .auth import _signed_in_response

        return _signed_in_response(request, admin.user_id)
    return {"ok": True, "principal_id": principal_id}
