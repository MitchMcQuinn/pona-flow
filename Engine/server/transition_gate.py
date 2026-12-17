"""Transition gates the executor actually enforces.

A STEP-to-STEP edge may always follow (``null`` or empty) or gate on a boolean
parameter. ``cypher``, ``implicit``, and ``query`` are accepted by the authoring
schemas and then composed as unconditional edges, so a saved condition always
fires. Those types are refused at save. A gate of one of those types that is
already stored is left out of the composed package, so it does not fire either.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Empty and ``null`` always follow. ``parameter`` is the only evaluated gate.
ENFORCED_CONDITION_TYPES = frozenset({"", "null", "parameter"})

_TYPE_RE = re.compile(
    r"""(?i)condition_type["']?\s*:\s*["']([^"']*)["']"""
)
_STEP_LABEL_RE = re.compile(r":STEP\b")
_SCHEMA_LABEL_RE = re.compile(r":SCHEMA\b")
_ENTITIES_WRITE_RE = re.compile(r"(?i)\b(?:INSERT\s+INTO|UPDATE)\s+entities\b")


def normalize_condition_type(value: Any) -> str:
    return str(value or "").strip().lower()


def is_unevaluated_condition_type(value: Any) -> bool:
    """True when a stored type is not a gate the executor evaluates."""
    kind = normalize_condition_type(value)
    return bool(kind) and kind not in ENFORCED_CONDITION_TYPES


def refusal_message(condition_type: str) -> str:
    shown = normalize_condition_type(condition_type) or "unknown"
    return (
        f"A transition condition_type of {shown!r} is not evaluated, so it cannot be saved. "
        "Use 'parameter' to gate the branch on a boolean, or 'null' to always follow."
    )


def require_authorable_condition_type(value: Any) -> str:
    """Return ``null`` or ``parameter``, or raise when the type would not be enforced."""
    kind = normalize_condition_type(value) or "null"
    if kind in {"null", "parameter"}:
        return kind
    raise ValueError(refusal_message(kind))


def _sql_string_literals(statement: str) -> list[str]:
    """Single-quoted SQL literals, with ``''`` escapes decoded."""
    out: list[str] = []
    i = 0
    length = len(statement)
    while i < length:
        if statement[i] != "'":
            i += 1
            continue
        i += 1
        buf: list[str] = []
        while i < length:
            if statement[i] == "'":
                if i + 1 < length and statement[i + 1] == "'":
                    buf.append("'")
                    i += 2
                    continue
                i += 1
                break
            buf.append(statement[i])
            i += 1
        out.append("".join(buf))
    return out


def _json_gate(literal: str) -> str | None:
    text = literal.strip()
    if not text.startswith("{"):
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    kind = normalize_condition_type(payload.get("condition_type"))
    if is_unevaluated_condition_type(kind):
        return kind
    return None


def _schema_only(statement: str) -> bool:
    """A SCHEMA write is not a sequence transition, even when it stores a condition."""
    mentions_schema = bool(_SCHEMA_LABEL_RE.search(statement)) or "'SCHEMA'" in statement
    mentions_step = bool(_STEP_LABEL_RE.search(statement)) or "'STEP'" in statement
    return mentions_schema and not mentions_step


def unevaluated_type_in_statement(statement: str) -> str | None:
    """The unevaluated transition type a STEP save would persist, if any.

    SCHEMA relationship payloads may still carry a condition type; those are not
    sequence gates and are left alone. A top-level ``condition_type`` on a STEP
    entity payload, or a ``condition_type`` property on a ``:STEP`` pattern, is
    a transition gate.
    """
    text = statement or ""
    if not text.strip() or _schema_only(text):
        return None

    if _ENTITIES_WRITE_RE.search(text):
        literals = _sql_string_literals(text)
        step_insert = "STEP" in literals
        schema_insert = "SCHEMA" in literals
        step_update = step_insert or (not schema_insert and re.match(r"(?i)\s*UPDATE\b", text))
        if step_insert or step_update:
            for literal in literals:
                found = _json_gate(literal)
                if found:
                    return found

    if _STEP_LABEL_RE.search(text):
        for match in _TYPE_RE.finditer(text):
            kind = normalize_condition_type(match.group(1))
            if is_unevaluated_condition_type(kind):
                return kind
    return None
