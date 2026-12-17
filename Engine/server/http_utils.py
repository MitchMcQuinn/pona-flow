"""
Shared HTTP helpers for the API route modules under ``server.routes``.

These capture the request-validation and error-mapping ritual that used to be repeated
inline in every handler of the monolithic ``app.py``:

- ``json_body`` — parse a JSON object body. Non-finite numbers and a document
  nested too deeply for the decoder are HTTP 400.
- ``loads_json_text`` / ``json_safe`` — the same refusal for callers that parse
  text themselves, and a renderer that turns a stored NaN or infinity into null.
- ``require_body_space_id`` / ``require_query_space_id`` — the 30x "space_id is
  required" preamble.
- ``domain_500`` / ``value_400_domain_500`` — the standard exception -> status mapping
  (``DOMAIN_ERRORS`` -> 500, optionally ``ValueError`` -> 400 first).
- ``require_space`` / ``require_read`` / ``infer_node_label`` — space + RBAC-flow
  validation shared by the graph/schema read routes.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from typing import Any

from fastapi import Request
from fastapi.exceptions import HTTPException

from . import auth, clerk_api, config, rbac
from .auth import Principal

log = logging.getLogger("pona_flow.http")

# A stored document deeper than this is truncated on the way out. Real status
# and audit payloads sit well under it; the cap keeps one bad row from blowing
# the stack while the response is rendered.
_JSON_SAFE_DEPTH = 100

NON_FINITE_JSON = "JSON body contains a non-finite number"
JSON_TOO_DEEP = "JSON body is nested too deeply"

# Exception types produced by the domain layer that map to a 500 with the message
# as the error body (the React client reads ``data.error``).
DOMAIN_ERRORS = (sqlite3.Error, OSError, KeyError, ValueError)


def bad_request(msg: str) -> HTTPException:
    return HTTPException(status_code=400, detail=msg)


class NonFiniteNumber(Exception):
    """JSON text contained NaN or an infinity. Not a ``ValueError``.

    Callers that tolerate non-JSON bodies catch ``ValueError`` and keep the raw
    text. This stays a separate type so a number JSON forbids is refused instead
    of stored.
    """


class JSONTooDeep(Exception):
    """The decoder could not read the document because it is nested too deeply."""


def _reject_json_constant(token: str) -> None:
    """``json.loads`` hook for the ``NaN`` / ``Infinity`` / ``-Infinity`` tokens."""
    raise NonFiniteNumber(token)


def _reject_non_finite(value: Any) -> None:
    """Refuse floats that overflowed to infinity (``1e999``) after a successful parse."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise NonFiniteNumber("non-finite number")
        return
    if isinstance(value, dict):
        for item in value.values():
            _reject_non_finite(item)
        return
    if isinstance(value, list):
        for item in value:
            _reject_non_finite(item)


def loads_json_text(text: str) -> Any:
    """Parse JSON, refusing non-finite numbers and nesting the decoder cannot read.

    ``parse_constant`` rejects the ``NaN`` and ``Infinity`` tokens. A number that
    overflows to infinity (``1e999``) is not one of those tokens, so the parsed
    value is walked as well. ``RecursionError`` from either step becomes
    ``JSONTooDeep`` with a message a caller can return as HTTP 400.
    """
    try:
        value = json.loads(text, parse_constant=_reject_json_constant)
    except RecursionError as exc:
        raise JSONTooDeep(JSON_TOO_DEEP) from exc
    except NonFiniteNumber:
        raise
    try:
        _reject_non_finite(value)
    except RecursionError as exc:
        raise JSONTooDeep(JSON_TOO_DEEP) from exc
    return value


def json_safe(value: Any, _depth: int = 0) -> Any:
    """Copy ``value``, replacing NaN and infinities with null.

    Starlette encodes responses with ``allow_nan=False``. A row already stored
    with a non-finite number would otherwise make the whole response HTTP 500.
    Nesting past ``_JSON_SAFE_DEPTH`` is replaced with null so one deep document
    cannot exhaust the reader.
    """
    if _depth > _JSON_SAFE_DEPTH:
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return value
    if isinstance(value, dict):
        return {key: json_safe(item, _depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item, _depth + 1) for item in value]
    if isinstance(value, tuple):
        return [json_safe(item, _depth + 1) for item in value]
    return value


async def json_body(request: Request) -> dict[str, Any]:
    """Parse a JSON object request body, mirroring the original handler semantics.

    Non-finite numbers and a body the decoder cannot read because it is nested
    too deeply are HTTP 400. Other decode failures stay HTTP 400 as well.
    """
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = loads_json_text(raw.decode("utf-8"))
    except NonFiniteNumber:
        raise bad_request(NON_FINITE_JSON)
    except JSONTooDeep as exc:
        raise bad_request(str(exc))
    except (ValueError, UnicodeDecodeError) as e:
        raise bad_request(str(e))
    if not isinstance(data, dict):
        raise bad_request("JSON body must be an object")
    return data


def _debug_errors() -> bool:
    """``PONA_FLOW_DEBUG_ERRORS=1`` echoes raw exception text in 500 bodies (dev only)."""
    raw = (os.environ.get("PONA_FLOW_DEBUG_ERRORS") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def internal_error(exc: BaseException) -> HTTPException:
    """Log a domain failure server-side and return a 500 whose body does not leak it.

    Driver and SQLite messages can include file paths, hostnames, and query fragments.
    Operators read the log; the browser gets a stable, generic message (or the raw text
    when ``PONA_FLOW_DEBUG_ERRORS`` is on, which the dev server docs recommend locally).
    """
    log.error("request failed: %s: %s", type(exc).__name__, exc, exc_info=_debug_errors())
    detail = str(exc) if _debug_errors() else "Internal server error. Check the server log."
    return HTTPException(500, detail)


@contextmanager
def domain_500():
    """Map ``DOMAIN_ERRORS`` raised by the wrapped domain call to an HTTP 500."""
    try:
        yield
    except DOMAIN_ERRORS as e:
        raise internal_error(e)


@contextmanager
def value_400_domain_500():
    """Map ``ValueError`` to 400 (caller mistake) and other ``DOMAIN_ERRORS`` to 500."""
    try:
        yield
    except ValueError as e:
        raise bad_request(str(e))
    except DOMAIN_ERRORS as e:
        raise internal_error(e)


def require_body_space_id(body: dict[str, Any], *, allow_id: bool = False) -> str:
    """The required ``space_id`` from a JSON body (optionally falling back to ``id``)."""
    space_id = str(body.get("space_id") or (body.get("id") if allow_id else "") or "").strip()
    if not space_id:
        raise bad_request("space_id is required")
    return space_id


def require_query_space_id(space_id: str | None) -> str:
    sid = (space_id or "").strip()
    if not sid:
        raise bad_request("Query parameter space_id is required")
    return sid


def require_path_space_id(space_id: str | None) -> str:
    sid = (space_id or "").strip()
    if not sid:
        raise bad_request("space_id is required")
    return sid


def require_space(principal: Principal, space_id: str | None) -> str:
    """Validate a query-param space_id and require space access. Returns the id."""
    sid = require_query_space_id(space_id)
    auth.require_space_access(principal, sid)
    return sid


def require_read(principal: Principal, space_id: str | None, element: str) -> str:
    """Validate space_id, then require the read flow for ``element``. Returns the id."""
    sid = require_query_space_id(space_id)
    auth.require_flow(principal, sid, "read", element)
    return sid


def node_label_in(value: str) -> str:
    nl = (value or "").strip().upper()
    return nl if nl in rbac.ELEMENTS else ""


def infer_node_label(body: dict[str, Any]) -> str:
    """Resolve the target element for a flow check from the request body.

    Prefers an explicit ``node_label``; otherwise infers from the first labeled
    Cypher pattern; defaults to STEP so a flow check is always applied.
    """
    nl = node_label_in(str(body.get("node_label") or ""))
    if nl:
        return nl
    for stmt in body.get("cypher") or []:
        m = re.search(r":(STEP|SCHEMA|INSTANCE)\b", str(stmt))
        if m:
            return m.group(1)
    return "STEP"


def is_valid_timezone(tz: str) -> bool:
    """True if ``tz`` is a resolvable IANA timezone name."""
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(tz)
        return True
    except Exception:
        return False


def enrich_principal_identities() -> None:
    """Best-effort backfill of member/principal emails+names from Clerk's Backend API.

    Called before serving the management lists so raw ids get resolved to human labels.
    No-op when Clerk is unconfigured; never raises (identity is non-critical to the read).
    """
    try:
        conn = config.connect_sqlite(config.catalog_sqlite_path())
        try:
            clerk_api.enrich_missing_identities(conn)
        finally:
            conn.close()
    except Exception:
        pass
