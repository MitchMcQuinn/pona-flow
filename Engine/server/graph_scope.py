"""Mandatory space ownership for Cypher executed against a shared Neo4j database.

Every graph node is stamped with ``_pona_space_id``.  User-authored Cypher is rewritten
at the execution boundary so each node pattern both reads and writes only the caller's
space.  The reserved property may not appear in submitted Cypher; only this module may
set it.
"""

from __future__ import annotations

import re

SPACE_PROPERTY = "_pona_space_id"
SPACE_PARAMETER = "__pona_space_id"

_RESERVED_RE = re.compile(r"\b_pona_space_id\b", re.IGNORECASE)
_VECTOR_CALL_RE = re.compile(
    r"(?is)\bCALL\s+db\.index\.vector\.query"
    r"(?P<kind>Nodes|Relationships)\s*\([^)]*\)\s+"
    r"YIELD\s+(?P<base>node|relationship)"
    r"(?:\s+AS\s+(?P<alias>`?[A-Za-z_][A-Za-z0-9_]*`?))?\s*,\s*score\b"
)
_ANY_CALL_RE = re.compile(r"(?i)\bCALL\b")
_DYNAMIC_PROPERTY_WRITE_RE = re.compile(
    r"(?i)\b(?:SET|REMOVE)\s+(?:`[^`]+`|\w+)\s*\["
)
_PROPERTY_REPLACEMENT_RE = re.compile(
    r"(?i)(?:\bSET\b|,)\s*(?:`[^`]+`|\w+)\s*="
)


def _mask_literals_and_comments(text: str) -> str:
    """Same-length mask for strings/comments, preserving structural punctuation."""
    out = list(text)
    i = 0
    quote = ""
    while i < len(text):
        ch = text[i]
        if quote:
            out[i] = " "
            if ch == "\\" and i + 1 < len(text):
                out[i + 1] = " "
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out[i] = " "
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            out[i:end] = " " * (end - i)
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end < 0 else end + 2
            out[i:end] = " " * (end - i)
            i = end
            continue
        i += 1
    return "".join(out)


def _matching_paren(masked: str, start: int) -> int:
    depth = 0
    for i in range(start, len(masked)):
        if masked[i] == "(":
            depth += 1
        elif masked[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("Unbalanced parentheses in Cypher")


def _is_node_pattern(masked: str, start: int, end: int) -> bool:
    body = masked[start + 1 : end].strip()
    # Function calls and grouping expressions are not graph patterns.
    immediate = masked[start - 1] if start else ""
    if immediate and (immediate.isalnum() or immediate in "_`."):
        return False
    if not body:
        return True
    # A node starts with an optional variable, then a label/map/closing paren.
    match = re.match(r"`[^`]+`|[^\W\d]\w*", body)
    rest = body[match.end() :].lstrip() if match else body
    if rest.startswith((".", "=", "+", "-", "*", "/")):
        return False
    return bool(
        rest.startswith((":", "{"))
        or re.match(r"(?i)^WHERE\b", rest)
        or (match and not rest)
        or body.startswith((":", "{"))
    )


def _scope_node_patterns(cypher: str) -> str:
    masked = _mask_literals_and_comments(cypher)
    edits: list[tuple[int, str]] = []
    i = 0
    while i < len(masked):
        if masked[i] != "(":
            i += 1
            continue
        end = _matching_paren(masked, i)
        if _is_node_pattern(masked, i, end):
            body = masked[i + 1 : end]
            inline_where = re.search(r"(?i)\bWHERE\b", body)
            pattern_body = (
                body[: inline_where.start()]
                if inline_where is not None
                else body
            )
            map_start = pattern_body.find("{")
            if map_start >= 0:
                absolute = i + 1 + map_start + 1
                edits.append(
                    (absolute, f"{SPACE_PROPERTY}: ${SPACE_PARAMETER}, ")
                )
            else:
                position = (
                    i + 1 + inline_where.start()
                    if inline_where is not None
                    else end
                )
                edits.append(
                    (position, f" {{{SPACE_PROPERTY}: ${SPACE_PARAMETER}}} ")
                )
        i = end + 1
    scoped = cypher
    for position, addition in reversed(edits):
        scoped = scoped[:position] + addition + scoped[position:]
    return scoped


def _scope_vector_call(cypher: str, match: re.Match[str]) -> str:
    variable = match.group("alias") or match.group("base")
    owner = f"{variable}.{SPACE_PROPERTY} = ${SPACE_PARAMETER}"
    tail = cypher[match.end() :]
    where = re.search(r"(?i)\bWHERE\b", tail)
    returned = re.search(r"(?i)\bRETURN\b", tail)
    if where and (not returned or where.start() < returned.start()):
        pos = match.end() + where.end()
        return cypher[:pos] + f" {owner} AND" + cypher[pos:]
    pos = match.end()
    return cypher[:pos] + f" WHERE {owner}" + cypher[pos:]


def scope_cypher(cypher: str) -> str:
    """Return Cypher restricted to the injected ``$__pona_space_id`` parameter."""
    text = str(cypher or "")
    if _RESERVED_RE.search(_mask_literals_and_comments(text)):
        raise ValueError(f"{SPACE_PROPERTY} is a reserved system property")
    masked = _mask_literals_and_comments(text)
    vector = _VECTOR_CALL_RE.search(masked)
    if vector:
        if len(list(_ANY_CALL_RE.finditer(masked))) != 1:
            raise ValueError(
                "Only one vector procedure call is allowed in a space-scoped query"
            )
        return _scope_vector_call(text, vector)
    if _ANY_CALL_RE.search(masked):
        raise ValueError("Cypher procedure calls are not allowed in space-scoped queries")
    if _DYNAMIC_PROPERTY_WRITE_RE.search(masked):
        raise ValueError("Dynamic property writes are not allowed in space-scoped queries")
    if _PROPERTY_REPLACEMENT_RE.search(masked):
        raise ValueError("Whole-property replacement is not allowed in space-scoped queries")
    return _scope_node_patterns(text)

