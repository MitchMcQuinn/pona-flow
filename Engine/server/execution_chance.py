"""Chance STEP: a dice roll or a percent draw written into the run.

A chance step does not query the graph. Dice writes the total of ``count``
rolls of ``sides``. Percent draws 1 through 100 and writes true when that
draw is at most ``percent``. Count, sides, and percent are literals or a
``$name`` already in the run.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from . import execution_operation

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MODES = ("dice", "percent")
_COLLISIONS = ("overwrite", "skip", "append", "sequence")
MAX_DICE = 100
MAX_SIDES = 1000

_RNG = secrets.SystemRandom()


def _parameter_name(raw: Any, label: str) -> str:
    name = str(raw or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError(
            f"{label} must be a parameter name (letter or underscore, then letters, digits, or underscores)."
        )
    return name


def _mode(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text not in _MODES:
        raise ValueError("Chance mode must be dice or percent.")
    return text


def _collision(raw: Any) -> str:
    text = str(raw or "overwrite").strip().lower() or "overwrite"
    if text not in _COLLISIONS:
        raise ValueError("Collision must be overwrite, skip, append, or sequence.")
    return text


def _whole_number(raw: Any, resolved: dict[str, Any], label: str) -> int:
    value, missing = execution_operation.resolve_operand(raw, resolved)
    if missing:
        raise ValueError(f"{label} has no value.")
    number = execution_operation._finite_number(value, label)
    if isinstance(number, float):
        if not number.is_integer():
            raise ValueError(f"{label} must be a whole number.")
        number = int(number)
    return int(number)


def chance_input_names(step: dict[str, Any]) -> list[str]:
    """Bare ``$name`` values a chance step reads."""
    names: list[str] = []
    seen: set[str] = set()
    mode = str(step.get("mode") or "").strip().lower()
    keys = ("percent",) if mode == "percent" else ("count", "sides") if mode == "dice" else ()
    for key in keys:
        raw = step.get(key)
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text.startswith("$") or "." in text[1:]:
            continue
        name = text[1:]
        if _NAME_RE.match(name) and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def apply(step: dict[str, Any], resolved: dict[str, Any], rng: Any = None) -> Any:
    """Roll or draw, then write the result. Returns the written value."""
    if not isinstance(step, dict):
        raise ValueError("Chance step must be an object.")
    mode = _mode(step.get("mode"))
    name = _parameter_name(step.get("name"), "Chance name")
    collision = _collision(step.get("collision"))
    roller = rng or _RNG
    if mode == "dice":
        count = _whole_number(step.get("count", 1), resolved, "Dice count")
        sides = _whole_number(step.get("sides", 20), resolved, "Dice sides")
        if count < 1 or count > MAX_DICE:
            raise ValueError(f"Dice count must be from 1 to {MAX_DICE}.")
        if sides < 2 or sides > MAX_SIDES:
            raise ValueError(f"Dice sides must be from 2 to {MAX_SIDES}.")
        total = 0
        for _ in range(count):
            total += roller.randint(1, sides)
        execution_operation.write_collision(resolved, name, total, collision)
        return total
    percent = _whole_number(step.get("percent", 0), resolved, "Chance percent")
    if percent < 0 or percent > 100:
        raise ValueError("Chance percent must be from 0 to 100.")
    draw = roller.randint(1, 100)
    hit = draw <= percent
    execution_operation.write_collision(resolved, name, hit, collision)
    return hit
