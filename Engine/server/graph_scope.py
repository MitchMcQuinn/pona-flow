"""Mandatory space ownership for Cypher executed against a shared Neo4j database.

Every graph node is stamped with ``_pona_space_id``.  User-authored Cypher is rewritten
at the execution boundary so each node pattern both reads and writes only the caller's
space.  A variable that is already bound is left as it was written: Neo4j rejects a
property map on a MERGE (or MATCH or CREATE) of a variable declared earlier in the
query.  The reserved property may not appear in submitted Cypher; only this module may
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


_VAR_RE = re.compile(r"`[^`]+`|[^\W\d]\w*")
_CLAUSE_WORDS = (
    "WHERE",
    "RETURN",
    "OPTIONAL",
    "MATCH",
    "MERGE",
    "CREATE",
    "DELETE",
    "DETACH",
    "REMOVE",
    "UNWIND",
    "ORDER",
    "SKIP",
    "LIMIT",
    "UNION",
    "CALL",
    "FOREACH",
    "LOAD",
    "YIELD",
    "WITH",
    "SET",
)


class _BindingScope:
    """Variables currently in scope. Nested ``{}`` / ``[]`` restore the outer names."""

    def __init__(self) -> None:
        self.visible: set[str] = set()
        self._stack: list[set[str]] = []

    def bind(self, name: str) -> None:
        if name:
            self.visible.add(name)

    def bound(self, name: str) -> bool:
        return bool(name) and name in self.visible

    def push(self) -> None:
        self._stack.append(set(self.visible))
        self.visible = set(self.visible)

    def pop(self) -> None:
        if self._stack:
            self.visible = self._stack.pop()

    def replace(self, names: set[str]) -> None:
        self.visible = set(names)

    def extend(self, names: set[str]) -> None:
        self.visible.update(names)

    def clear_visible(self) -> None:
        self.visible = set()

    def at_root(self) -> bool:
        return not self._stack

    def reset(self) -> None:
        self.visible = set()
        self._stack.clear()


def _word_at(text: str, index: int, word: str) -> bool:
    end = index + len(word)
    if text[index:end].upper() != word:
        return False
    before = text[index - 1] if index else ""
    after = text[end] if end < len(text) else ""
    if before and (before.isalnum() or before == "_" or before in "`:."):
        return False
    if after and (after.isalnum() or after == "_"):
        return False
    return True


def _clause_word(text: str, index: int) -> str | None:
    for word in _CLAUSE_WORDS:
        if _word_at(text, index, word):
            return word
    return None


def _preceded_by_word(text: str, index: int, word: str) -> bool:
    prefix = text[:index].rstrip()
    if len(prefix) < len(word) or prefix[-len(word) :].upper() != word:
        return False
    return _word_at(prefix, len(prefix) - len(word), word)


def _is_string_predicate_with(text: str, index: int) -> bool:
    """``STARTS WITH`` / ``ENDS WITH`` are predicates, not ``WITH`` clauses."""
    return _word_at(text, index, "WITH") and (
        _preceded_by_word(text, index, "STARTS")
        or _preceded_by_word(text, index, "ENDS")
    )


def _clause_end(masked: str, start: int) -> int:
    """Index of the next clause keyword at depth 0, or the end of the text."""
    depth = 0
    i = start
    while i < len(masked):
        ch = masked[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            # A closer at depth 0 belongs to an outer subquery or comprehension.
            # The projection cannot cross it, or a failed parse would clear the
            # outer scope and a later bound MERGE would be stamped again.
            if depth == 0 and ch in "}]":
                return i
            depth = max(0, depth - 1)
        elif (
            depth == 0
            and _clause_word(masked, i)
            and not _is_string_predicate_with(masked, i)
        ):
            return i
        i += 1
    return len(masked)


def _last_top_level_as(text: str) -> int | None:
    depth = 0
    last: int | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and _word_at(text, i, "AS"):
            last = i
            i += 2
            continue
        i += 1
    return last


def _split_items(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(text):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return parts


def _alias_of(item: str) -> str | None:
    text = item.strip()
    if not text:
        return ""
    as_at = _last_top_level_as(text)
    if as_at is None:
        return text if _VAR_RE.fullmatch(text) else None
    alias = text[as_at + 2 :].strip()
    return alias if _VAR_RE.fullmatch(alias) else None


def _with_update(masked: str, start: int) -> tuple[int, str, set[str]]:
    """How a ``WITH`` changes scope, applied at the returned index.

    ``kind`` is ``replace`` (projected names only), ``extend`` (``WITH *``),
    or ``clear`` when the projection is not one this rewriter can name. Clearing
    keeps a later node stamped rather than treating a reused name as already bound.
    """
    end = _clause_end(masked, start)
    text = masked[start:end].strip()
    distinct = re.match(r"(?i)DISTINCT\b", text)
    if distinct:
        text = text[distinct.end() :].strip()
    star = False
    names: set[str] = set()
    for item in _split_items(text):
        token = item.strip()
        if not token:
            continue
        if token == "*":
            star = True
            continue
        alias = _alias_of(token)
        if not alias:
            return end, "clear", set()
        names.add(alias)
    if not star and not names:
        return end, "clear", set()
    return end, ("extend" if star else "replace"), names


def _unwind_binding(masked: str, start: int) -> tuple[int, str] | None:
    end = _clause_end(masked, start)
    segment = masked[start:end]
    as_at = _last_top_level_as(segment)
    if as_at is None:
        return None
    after = segment[as_at + 2 :]
    alias_at = as_at + 2 + (len(after) - len(after.lstrip()))
    match = _VAR_RE.match(segment[alias_at:])
    if not match or segment[alias_at + match.end() :].strip():
        return None
    return start + alias_at + match.end(), match.group(0)


def _pattern_variable(body: str) -> str | None:
    inline_where = re.search(r"(?i)\bWHERE\b", body)
    pattern = body[: inline_where.start()] if inline_where is not None else body
    stripped = pattern.strip()
    if not stripped or stripped[0] in ":{":
        return None
    match = _VAR_RE.match(stripped)
    return match.group(0) if match else None


def _stamp_new_node(masked: str, start: int, end: int) -> tuple[int, str]:
    body = masked[start + 1 : end]
    inline_where = re.search(r"(?i)\bWHERE\b", body)
    pattern_body = body[: inline_where.start()] if inline_where is not None else body
    map_start = pattern_body.find("{")
    if map_start >= 0:
        return (
            start + 1 + map_start + 1,
            f"{SPACE_PROPERTY}: ${SPACE_PARAMETER}, ",
        )
    position = start + 1 + inline_where.start() if inline_where is not None else end
    return position, f" {{{SPACE_PROPERTY}: ${SPACE_PARAMETER}}} "


def _scope_node_patterns(cypher: str) -> str:
    masked = _mask_literals_and_comments(cypher)
    scope = _BindingScope()
    edits: list[tuple[int, str]] = []
    deferred: list[tuple[int, str, set[str] | str]] = []
    i = 0

    def flush(pos: int) -> None:
        ready = [item for item in deferred if item[0] <= pos]
        deferred[:] = [item for item in deferred if item[0] > pos]
        for _at, kind, payload in ready:
            if kind == "replace":
                scope.replace(payload if isinstance(payload, set) else set())
            elif kind == "extend":
                scope.extend(payload if isinstance(payload, set) else set())
            elif kind == "clear":
                scope.clear_visible()
            elif kind == "bind":
                scope.bind(payload if isinstance(payload, str) else "")

    while i < len(masked):
        flush(i)
        ch = masked[i]
        if ch in "{[":
            scope.push()
            i += 1
            continue
        if ch in "}]":
            scope.pop()
            i += 1
            continue
        if ch == ";" and scope.at_root():
            scope.reset()
            i += 1
            continue
        if _is_string_predicate_with(masked, i):
            i += 4
            continue
        if _word_at(masked, i, "WITH"):
            apply_at, kind, names = _with_update(masked, i + 4)
            deferred.append((apply_at, kind, names))
            i += 4
            continue
        if _word_at(masked, i, "UNION"):
            scope.clear_visible()
            i += 5
            continue
        if _word_at(masked, i, "UNWIND"):
            binding = _unwind_binding(masked, i + 6)
            if binding:
                deferred.append((binding[0], "bind", binding[1]))
            i += 6
            continue
        if ch != "(":
            i += 1
            continue
        end = _matching_paren(masked, i)
        if _is_node_pattern(masked, i, end):
            variable = _pattern_variable(masked[i + 1 : end])
            # Neo4j rejects labels or a property map on a variable this query
            # already bound. Stamp the first pattern only; a later MERGE of
            # that variable stays as the author wrote it.
            if not (variable and scope.bound(variable)):
                edits.append(_stamp_new_node(masked, i, end))
            if variable:
                scope.bind(variable)
        i = end + 1
    flush(len(masked))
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

