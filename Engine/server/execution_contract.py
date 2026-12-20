"""One input contract for a sequence run.

Decision steps, the workbench, discovery, and the MCP tool schema share the
parameters this module derives. A caller value is refused when it is undeclared
or the wrong type. A write checks the value against the SCHEMA property and
leaves a field out when the caller did not send it. A domain
property marked unique is refused when another instance of
that type already holds the value.

This module must not import the composer, the executor, or the loop analyzer.
Those modules call in here.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

from . import catalog

DECISION_INPUT_DESCRIPTION = "Read by a decision step."

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET = re.compile(r"^secret(?:\.|$)", re.IGNORECASE)
_ORDERED = {"<", "<=", ">", ">="}
_EQUALITY = {"=", "<>"}
_UNARY = {"EXISTS", "IS EMPTY"}
_PARAM_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
# SET is a boundary so ``ON CREATE SET ... SET ...`` is two clauses. One omitted
# property can then be dropped without taking the other assignment with it.
_SET_BOUNDARY = ("RETURN", "DELETE", "REMOVE", "WITH", "MATCH", "CREATE", "MERGE", "CALL", "WHERE", "SET")
_DIRECT_ASSIGN = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*(?:`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))"
    r"\s*=\s*\$([A-Za-z_][A-Za-z0-9_]*)\s*$"
)
_MAP_ENTRY = re.compile(
    r"^\s*(?:`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)\s*$"
)
_ATTR_LITERAL = re.compile(
    r"attributive_label\s*:\s*['\"]([^'\"]+)['\"]",
    re.IGNORECASE,
)
_NODE_LABELS = re.compile(
    r"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*((?::\s*[A-Za-z_][A-Za-z0-9_]*)+)"
)
_RESERVED_LABELS = {"INSTANCE", "STEP", "SCHEMA"}

ContractsForLabel = Callable[[str], dict[str, dict[str, Any]]]
KeyTaken = Callable[[str, str, Any, str | None], bool]

_MAP_VALUE = re.compile(
    r"^\s*(?:`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))\s*:\s*(.+?)\s*$"
)
_SET_VALUE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*(?:`([^`]+)`|([A-Za-z_][A-Za-z0-9_]*))"
    r"\s*=\s*(.+?)\s*$"
)
_INSTANCE_MAP = re.compile(
    r"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*:[^{]*\bINSTANCE\b[^{]*$",
    re.IGNORECASE,
)

_regex_cache: dict[str, str] | None = None


class ContractError(ValueError):
    """A caller value or a write violates the input contract."""


def value_is_blank(value: Any) -> bool:
    """True for a missing value. ``0`` and ``False`` are values."""
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def operand_name(raw: Any) -> str | None:
    """Root parameter of ``$name`` or ``$name.field``. Credentials are skipped."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text.startswith("$"):
        return None
    body = text[1:]
    if not body or _SECRET.match(body):
        return None
    root = body.split(".", 1)[0]
    if not _IDENT.match(root):
        return None
    return root


def _bare_operand(raw: Any) -> str | None:
    """``$name`` only. ``$name.field`` reads a value already in the run."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text.startswith("$") or "." in text[1:]:
        return None
    return operand_name(text)


def ref_label(raw: Any) -> str:
    """The ``$`` reference without its sigil, for an error message."""
    if isinstance(raw, str) and raw.strip().startswith("$"):
        body = raw.strip()[1:]
        if body:
            return body
    return "value"


def _literal_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _infer_value_type(operator: str, other: Any) -> str:
    op = str(operator or "").strip().upper()
    if op in _ORDERED and _literal_number(other):
        return "number"
    if op in _EQUALITY and isinstance(other, bool):
        return "boolean"
    return "string"


def _walk_statements(evaluation: Any):
    if not isinstance(evaluation, dict):
        return
    groups = evaluation.get("groups")
    if not isinstance(groups, list):
        return
    for group in groups:
        if not isinstance(group, dict):
            continue
        statements = group.get("statements")
        if not isinstance(statements, list):
            continue
        for statement in statements:
            if isinstance(statement, dict):
                yield statement


_MATH_COLLISIONS = frozenset({"add", "subtract"})


def math_assignment_names(assignments: Any) -> list[str]:
    """Keys an add or subtract assignment reads before it writes."""
    names: list[str] = []
    seen: set[str] = set()
    if not isinstance(assignments, list):
        return names
    for item in assignments:
        if not isinstance(item, dict):
            continue
        mode = str(item.get("collision") or "").strip().lower()
        if mode not in _MATH_COLLISIONS:
            continue
        name = str(item.get("key") or "").strip()
        if not name or not _IDENT.match(name) or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def decision_inputs(evaluation: Any, assignments: Any = None) -> list[dict[str, Any]]:
    """Required inputs a decision reads as bare ``$name`` operands.

    A ``$name.field`` read is not an input: the object is already in the run.
    An ordered comparison with a numeric literal is a number; ``=`` / ``<>``
    against a boolean is a boolean; anything else is text.
    An add or subtract assignment also reads its key as a number.
    """
    specs: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for statement in _walk_statements(evaluation):
        operator = str(statement.get("operator") or "")
        sides = [("x", "y")]
        if operator.strip().upper() not in _UNARY:
            sides.append(("y", "x"))
        for side, other_side in sides:
            name = _bare_operand(statement.get(side))
            if not name:
                continue
            inferred = _infer_value_type(operator, statement.get(other_side))
            current = specs.get(name)
            if current is None:
                specs[name] = {
                    "name": name,
                    "is_required": True,
                    "value_type": inferred,
                    "description": DECISION_INPUT_DESCRIPTION,
                }
                order.append(name)
            elif current["value_type"] == "string" and inferred != "string":
                current["value_type"] = inferred
    for name in math_assignment_names(assignments):
        current = specs.get(name)
        if current is None:
            specs[name] = {
                "name": name,
                "is_required": True,
                "value_type": "number",
                "description": DECISION_INPUT_DESCRIPTION,
            }
            order.append(name)
        else:
            current["value_type"] = "number"
    return [specs[name] for name in order]


def operand_roots(evaluation: Any) -> list[str]:
    """Every ``$`` root a decision reads, including ``$name.field``."""
    seen: set[str] = set()
    ordered: list[str] = []
    for statement in _walk_statements(evaluation):
        operator = str(statement.get("operator") or "")
        sides = [statement.get("x")]
        if operator.strip().upper() not in _UNARY:
            sides.append(statement.get("y"))
        for raw in sides:
            name = operand_name(raw)
            if name and name not in seen:
                seen.add(name)
                ordered.append(name)
    return ordered


def assignment_roots(assignments: Any) -> list[str]:
    """Keys an add or subtract assignment reads."""
    return math_assignment_names(assignments)


def attach_decision_inputs(
    steps: list[dict[str, Any]],
    alias_by_step: dict[str, list[str]] | None = None,
) -> None:
    """Add decision inputs that no earlier step publishes and the step lacks.

    An author-saved parameter is left as they wrote it, description and type
    included. A name this step itself publishes (its result, an assignment, a
    RETURN alias) is not asked of the caller, unless an add or subtract
    assignment still needs the current value.
    """
    produced: set[str] = set()
    aliases = alias_by_step or {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_id = str(step.get("id") or "")
        own = {
            str(name).strip()
            for name in (aliases.get(step_id) or [])
            if str(name).strip()
        }
        params = step.get("parameters")
        if not isinstance(params, list):
            params = []
            step["parameters"] = params
        existing = {
            str(param.get("name") or "").strip()
            for param in params
            if isinstance(param, dict)
        }
        math_reads = set(math_assignment_names(step.get("assignments")))
        for spec in decision_inputs(step.get("evaluation"), step.get("assignments")):
            name = spec["name"]
            if name in existing or name in produced:
                continue
            # An overwrite assignment publishes the key, so the caller is not
            # asked for it. Add and subtract still need the current value.
            if name in own and name not in math_reads:
                continue
            params.append(dict(spec))
            existing.add(name)
        if str(step.get("kind") or "").strip() == "chance":
            from . import execution_chance

            for name in execution_chance.chance_input_names(step):
                if name in existing or name in produced or name in own:
                    continue
                params.append(
                    {
                        "name": name,
                        "value_type": "number",
                        "is_required": True,
                        "description": "Read by a chance step.",
                    }
                )
                existing.add(name)
        produced |= own


def accepted_input_names(
    steps: list[dict[str, Any]] | None,
    loop: dict[str, Any] | None = None,
) -> set[str]:
    """Names a caller may send: parameters, decision operands, gates, and waits."""
    names: set[str] = set()
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        for param in step.get("parameters") or []:
            if not isinstance(param, dict):
                continue
            name = str(param.get("name") or "").strip()
            if name:
                names.add(name)
        names.update(operand_roots(step.get("evaluation")))
        names.update(assignment_roots(step.get("assignments")))
        for transition in step.get("next") or []:
            if not isinstance(transition, dict):
                continue
            gate = str(transition.get("condition_parameter") or "").strip().lstrip("$").strip()
            if gate:
                names.add(gate)
        if str(step.get("kind") or "").strip() == "wait":
            for key in ("duration_seconds", "until"):
                waited = operand_name(step.get(key))
                if waited:
                    names.add(waited)
        if str(step.get("kind") or "").strip() == "chance":
            from . import execution_chance

            names.update(execution_chance.chance_input_names(step))
    if isinstance(loop, dict) and str(loop.get("type") or "") == "for_while":
        condition = loop.get("condition") if isinstance(loop.get("condition"), dict) else {}
        tested = str(condition.get("parameter") or "").strip()
        if tested:
            names.add(tested)
    names.discard("state_id")
    return names


def _declarations(steps: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """First declared shape for each name. A saved parameter beats an inference."""
    out: dict[str, dict[str, Any]] = {}
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        for param in step.get("parameters") or []:
            if not isinstance(param, dict):
                continue
            name = str(param.get("name") or "").strip()
            if name and name not in out:
                out[name] = param
        for spec in decision_inputs(step.get("evaluation"), step.get("assignments")):
            if spec["name"] not in out:
                out[spec["name"]] = spec
    return out


def apply_caller_values(
    resolved: dict[str, Any],
    params: dict[str, Any] | None,
    steps: list[dict[str, Any]] | None,
    loop: dict[str, Any] | None = None,
) -> None:
    """Overlay caller values. Blank is missing. Undeclared and ill-typed are refused.

    ``state_id`` is the resume token, not an input. A whitespace-only string is
    not stored, so a required field still pauses instead of being written.
    """
    if not params:
        return
    accepted = accepted_input_names(steps, loop)
    declared = _declarations(steps)
    for key, val in params.items():
        name = str(key)
        if not name or name == "state_id":
            continue
        if value_is_blank(val):
            continue
        if name not in accepted:
            raise ContractError(f"Undeclared input '{name}'.")
        spec = declared.get(name)
        resolved[name] = coerce_declared(spec, val) if spec else val


def _looks_numeric(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        try:
            return math.isfinite(float(text))
        except ValueError:
            return False
    return False


def _parse_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"[+-]?\d+", text):
            return int(text)
        try:
            number = float(text)
        except ValueError:
            return None
        if not math.isfinite(number):
            return None
        return int(number) if number.is_integer() else number
    return None


def _require_number(value: Any, name: str, integer: bool) -> int | float:
    number = _parse_number(value)
    if number is None:
        raise ContractError(f"{name} is not a number.")
    if integer and isinstance(number, float):
        raise ContractError(f"{name} is not a whole number.")
    return number


def _require_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value == 1:
        return True
    if value == 0:
        return False
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
    raise ContractError(f"{name} is not true or false.")


def _regex_for_format(fmt: Any) -> str | None:
    """Catalog pattern for a string format. A lookup failure does not refuse the write."""
    global _regex_cache
    name = str(fmt or "").strip().lower()
    if not name or name == "any":
        return None
    if _regex_cache is None:
        loaded: dict[str, str] = {}
        try:
            for row in catalog.list_regex_patterns():
                key = str(row.get("name") or "").strip().lower()
                pattern = str(row.get("regex") or "")
                if key and pattern.strip():
                    loaded[key] = pattern
        except Exception:
            loaded = {}
        _regex_cache = loaded
    pattern = _regex_cache.get(name) if _regex_cache else None
    return pattern or None


def _check_format(text: str, fmt: Any, name: str) -> None:
    pattern = _regex_for_format(fmt)
    if not pattern:
        return
    try:
        if re.search(pattern, text) is None:
            raise ContractError(f"{name} is not a valid {str(fmt).strip()}.")
    except re.error:
        return


def _require_text(value: Any, name: str, fmt: Any) -> str:
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (int, float)):
        number = _parse_number(value)
        if number is None:
            raise ContractError(f"{name} is not text.")
        text = str(number)
    else:
        raise ContractError(f"{name} is not text.")
    _check_format(text, fmt, name)
    return text


def _require_choice(value: Any, name: str, options: Any) -> str:
    text = value if isinstance(value, str) else str(value)
    allowed = [str(option) for option in (options or []) if str(option).strip()]
    if allowed and text not in allowed:
        raise ContractError(f"{name} must be one of: {', '.join(allowed)}.")
    return text


def coerce_declared(spec: dict[str, Any], value: Any) -> Any:
    """Coerce one caller value to the parameter's declared type."""
    name = str(spec.get("name") or "value").strip() or "value"
    value_type = str(spec.get("value_type") or "string").strip() or "string"
    if value_type == "number":
        return _require_number(value, name, integer=False)
    if value_type == "integer":
        return _require_number(value, name, integer=True)
    if value_type == "boolean":
        return _require_bool(value, name)
    if value_type in ("string", "UID"):
        return _require_text(value, name, spec.get("format") if value_type == "string" else None)
    if value_type == "radio":
        return _require_choice(value, name, spec.get("options"))
    if value_type in ("array", "checkbox"):
        if not isinstance(value, list):
            raise ContractError(f"{name} is not a list.")
        return value
    return value


def ensure_ordered(left: Any, right: Any, name: str) -> None:
    """Refuse an ordered comparison that is missing a side or mixes text with a number.

    Two numbers compare numerically. Two non-numeric texts stay lexical.
    """
    if value_is_blank(left) or value_is_blank(right):
        raise ContractError(f"{name} has no value.")
    if _looks_numeric(left) != _looks_numeric(right):
        raise ContractError(f"{name} is not a number.")


def _split_top_commas(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _brace_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    quote: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                spans.append((start, i + 1))
                start = -1
        i += 1
    return spans


def _last_clause(prefix: str) -> str:
    found = ""
    for match in re.finditer(r"\b(MATCH|CREATE|MERGE|SET)\b", prefix, re.IGNORECASE):
        found = match.group(1).upper()
    return found


def _variable_labels(statement: str) -> dict[str, str]:
    """Map a Cypher variable to the SCHEMA label written on its node pattern."""
    labels: dict[str, str] = {}
    for match in re.finditer(
        r"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*:[^{;]*\{[^}]*?attributive_label\s*:\s*['\"]([^'\"]+)['\"]",
        statement,
        re.IGNORECASE,
    ):
        labels[match.group(1)] = match.group(2)
    for match in _NODE_LABELS.finditer(statement):
        variable = match.group(1)
        if variable in labels:
            continue
        raw = [part.strip() for part in match.group(2).split(":") if part.strip()]
        useful = [part for part in raw if part.upper() not in _RESERVED_LABELS]
        if useful:
            labels[variable] = useful[0]
    return labels


def _property(contracts: dict[str, dict[str, Any]], key: str) -> dict[str, Any] | None:
    if key in contracts:
        return contracts[key]
    folded = key.lower()
    for name, prop in contracts.items():
        if name.lower() == folded:
            return prop
    return None


def _coerce_property(value: Any, prop: dict[str, Any] | None, key: str) -> Any:
    if not prop:
        return value
    shaped = dict(prop)
    shaped["name"] = key
    return coerce_declared(shaped, value)


def _referenced_params(statement: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(statement):
        ch = statement[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "$":
            match = _PARAM_RE.match(statement, i)
            if match:
                name = match.group(1)
                if name not in seen:
                    seen.add(name)
                    ordered.append(name)
                i = match.end()
                continue
        i += 1
    return ordered


def prepare_statement(
    statement: str,
    resolved: dict[str, Any],
    contracts_for_label: ContractsForLabel,
    operation: str,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Rewrite one Cypher statement to the caller's supplied fields.

    Returns ``(cypher, neo4j_params, resolved_updates)``. A CREATE of a
    schema-required property the caller did not send raises. An update, and a
    relationship property set after MERGE, drops that assignment so the stored
    field stays as it was. A bare ``ON CREATE`` / ``ON MATCH`` left behind is
    removed. Direct ``n.prop = $param`` and ``{ prop: $param }`` values are
    checked against the property type. A parameter the rewritten statement
    still references, and the caller did not send, is bound to ``""`` only in
    the Neo4j parameter map.
    """
    creating = str(operation or "").strip().lower() == "create"
    labels = _variable_labels(statement)
    cache: dict[str, dict[str, dict[str, Any]]] = {}
    updates: dict[str, Any] = {}

    def contracts(label: str) -> dict[str, dict[str, Any]]:
        key = (label or "").strip()
        if not key:
            return {}
        if key not in cache:
            try:
                loaded = contracts_for_label(key) or {}
            except Exception:
                loaded = {}
            cache[key] = loaded if isinstance(loaded, dict) else {}
        return cache[key]

    def supplied(name: str) -> bool:
        if name in updates:
            return not value_is_blank(updates[name])
        return name in resolved and not value_is_blank(resolved.get(name))

    def current(name: str) -> Any:
        if name in updates:
            return updates[name]
        return resolved.get(name)

    def consider(param: str, key: str, label: str, create_rule: bool) -> str:
        """Return ``keep``, ``drop``, or raise when the write is refused."""
        prop = _property(contracts(label), key) if label else None
        if not supplied(param):
            if create_rule and prop and prop.get("is_required"):
                raise ContractError(f"{key} is required.")
            return "drop"
        coerced = _coerce_property(current(param), prop, key)
        updates[param] = coerced
        return "keep"

    def rewrite_map(span: tuple[int, int], source: str) -> str | None:
        start, end = span
        if _last_clause(source[:start]) != "CREATE":
            return None
        body = source[start + 1 : end - 1]
        attr = _ATTR_LITERAL.search(body)
        label = attr.group(1) if attr else ""
        if not label:
            # (var:Label { ... }) — the variable sits just before this map.
            prefix = source[:start]
            var_match = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*$", prefix)
            if var_match:
                label = labels.get(var_match.group(1), "")
        kept: list[str] = []
        for part in _split_top_commas(body):
            entry = _MAP_ENTRY.match(part)
            if not entry:
                if part.strip():
                    kept.append(part.strip())
                continue
            key = entry.group(1) or entry.group(2)
            param = entry.group(3)
            if consider(param, key, label, creating) == "drop":
                continue
            kept.append(part.strip())
        return "{ " + ", ".join(kept) + " }" if kept else "{}"

    rewritten = statement
    # Rewrite later maps first so earlier spans stay valid.
    for span in reversed(_brace_spans(rewritten)):
        replacement = rewrite_map(span, rewritten)
        if replacement is None:
            continue
        rewritten = rewritten[: span[0]] + replacement + rewritten[span[1] :]

    def rewrite_set(match: re.Match[str]) -> str:
        on_clause = match.group(1) or ""
        body = match.group(2)
        kept: list[str] = []
        for part in _split_top_commas(body):
            if not part.strip():
                continue
            assignment = _DIRECT_ASSIGN.match(part)
            if not assignment:
                kept.append(part.strip())
                continue
            variable, quoted, plain, param = assignment.groups()
            key = quoted or plain
            label = labels.get(variable, "")
            if consider(param, key, label, creating) == "drop":
                continue
            kept.append(part.strip())
        if not kept:
            return ""
        prefix = on_clause.upper() if on_clause else ""
        # Keep the author's ON CREATE / ON MATCH, normalized to a single space.
        if prefix:
            prefix = "ON " + ("CREATE" if "CREATE" in prefix else "MATCH") + " "
        return prefix + "SET " + ", ".join(kept)

    boundary = "|".join(_SET_BOUNDARY)
    # The whitespace before the next clause stays in the statement. Consuming it
    # glues the replacement to RETURN (``$quantityRETURN``). ON CREATE / ON MATCH
    # belongs to this SET, so dropping the assignment drops the ON clause too
    # instead of letting it attach to the following SET.
    rewritten = re.sub(
        rf"(\bON\s+(?:CREATE|MATCH)\s+)?\bSET\b(.*?)(?=[ \t]*(?:\b(?:{boundary})\b|$))",
        rewrite_set,
        rewritten,
        flags=re.IGNORECASE | re.DOTALL,
    )
    rewritten = re.sub(
        r"\bON\s+(?:CREATE|MATCH)\b(?!\s+SET\b)",
        "",
        rewritten,
        flags=re.IGNORECASE,
    )
    rewritten = re.sub(r"[ \t]+\n", "\n", rewritten)
    rewritten = re.sub(r"\n{3,}", "\n\n", rewritten).strip()

    neo = dict(resolved)
    neo.update(updates)
    for name in _referenced_params(rewritten):
        if name not in neo or value_is_blank(neo.get(name)):
            neo[name] = ""
    return rewritten, neo, updates


def _unquote_cypher(text: str) -> str:
    body = text[1:-1]
    return body.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _read_cypher_value(raw: str, resolved: dict[str, Any]) -> tuple[bool, Any]:
    """``(known, value)`` for a map or SET right-hand side.

    Unknown means an expression this check does not interpret. A missing
    parameter is unknown so the caller can decide whether that is a refusal.
    """
    text = (raw or "").strip()
    if not text:
        return False, None
    param = re.fullmatch(r"\$([A-Za-z_][A-Za-z0-9_]*)", text)
    if param:
        name = param.group(1)
        if name not in resolved:
            return False, None
        return True, resolved.get(name)
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return True, _unquote_cypher(text)
    lowered = text.lower()
    if lowered == "true":
        return True, True
    if lowered == "false":
        return True, False
    if lowered == "null":
        return True, None
    if re.fullmatch(r"-?\d+", text):
        return True, int(text)
    if re.fullmatch(r"-?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", text):
        try:
            number = float(text)
        except ValueError:
            return False, None
        if not math.isfinite(number):
            return False, None
        return True, number
    return False, None


def _map_entries(body: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for part in _split_top_commas(body):
        entry = _MAP_VALUE.match(part)
        if not entry:
            continue
        key = entry.group(1) or entry.group(2)
        if key:
            entries.append((key, entry.group(3)))
    return entries


def _domain_key(
    contracts: dict[str, dict[str, Any]], key: str
) -> dict[str, Any] | None:
    """A non-UID property the schema stores as unique, or None."""
    prop = _property(contracts, key)
    if not prop or not prop.get("is_key"):
        return None
    if str(prop.get("value_type") or "").strip() == "UID":
        return None
    return prop


def _shown_value(value: Any) -> str:
    text = str(value)
    if len(text) > 200:
        return text[:200] + "…"
    return text


def _value_token(value: Any) -> str:
    if isinstance(value, bool):
        return f"b:{int(value)}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"n:{value}"
    return f"s:{value}"


def _node_id(statement: str, variable: str, resolved: dict[str, Any]) -> str | None:
    """Graph id bound on ``variable`` in this statement, when it is a plain value."""
    pattern = re.compile(
        rf"\(\s*{re.escape(variable)}\b[^{{]*\{{([^{{}}]*)\}}",
        re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(statement):
        for key, raw in _map_entries(match.group(1)):
            if key != "id":
                continue
            known, value = _read_cypher_value(raw, resolved)
            if known and not value_is_blank(value):
                return str(value).strip() or None
    return None


def assert_unique_writes(
    statement: str,
    resolved: dict[str, Any],
    contracts_for_label: ContractsForLabel,
    key_taken: KeyTaken,
) -> None:
    """Refuse a domain key that another instance of the type already holds.

    UID keys are minted per run and stay merge-idempotent, so a retry can
    write the same id again. A sku, email, or other domain ``is_key`` is
    unique across instances of that type. A blank domain key is required.
    ``key_taken(label, key, value, exclude_id)`` is true when some other
    instance already stores that value. ``exclude_id`` is the node a SET
    is updating, so writing the key it already holds is not a duplicate.
    """
    text = str(statement or "")
    if not text.strip():
        return
    cache: dict[str, dict[str, dict[str, Any]]] = {}
    claimed: set[tuple[str, str, str]] = set()

    def contracts(label: str) -> dict[str, dict[str, Any]]:
        key = (label or "").strip()
        if not key:
            return {}
        if key not in cache:
            try:
                loaded = contracts_for_label(key) or {}
            except Exception:
                loaded = {}
            cache[key] = loaded if isinstance(loaded, dict) else {}
        return cache[key]

    def label_of(entries: list[tuple[str, str]], variable: str) -> str:
        for key, raw in entries:
            if key != "attributive_label":
                continue
            known, value = _read_cypher_value(raw, resolved)
            if known and isinstance(value, str) and value.strip():
                return value.strip()
        return _variable_labels(text).get(variable, "")

    def refuse(label: str, key: str, value: Any, exclude_id: str | None) -> None:
        if not _domain_key(contracts(label), key):
            return
        if value_is_blank(value):
            raise ContractError(f"{key} is required.")
        token = (label, key.lower(), _value_token(value))
        taken = token in claimed or key_taken(label, key, value, exclude_id)
        if taken:
            raise ContractError(f'{key} "{_shown_value(value)}" is already used.')
        claimed.add(token)

    for start, end in _brace_spans(text):
        prefix = text[:start]
        clause = _last_clause(prefix)
        if clause not in ("CREATE", "MERGE"):
            continue
        node = _INSTANCE_MAP.search(prefix)
        if not node:
            continue
        entries = _map_entries(text[start + 1 : end - 1])
        label = label_of(entries, node.group(1))
        for key, raw in entries:
            if not _domain_key(contracts(label), key):
                continue
            known, value = _read_cypher_value(raw, resolved)
            if not known:
                raise ContractError(f"{key} is required.")
            refuse(label, key, value, None)

    labels = _variable_labels(text)
    boundary = "|".join(_SET_BOUNDARY)
    for match in re.finditer(
        rf"\bSET\b(.*?)(?=\b(?:{boundary})\b|$)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        for part in _split_top_commas(match.group(1)):
            assignment = _SET_VALUE.match(part)
            if not assignment:
                continue
            variable, quoted, plain, raw = assignment.groups()
            key = quoted or plain
            label = labels.get(variable, "")
            if not _domain_key(contracts(label), key):
                continue
            known, value = _read_cypher_value(raw, resolved)
            if not known:
                continue
            refuse(label, key, value, _node_id(text, variable, resolved))
