"""Install one runnable sequence on a newly created space.

A fresh space used to open with an empty sequence list. The tour and the
getting-started guide both name this sequence, so the constant below has to
match ``App/ui/src/starterWorkflow.ts`` and ``Docs/GETTING-STARTED.md``.
"""

from __future__ import annotations

from . import catalog, id_generator, operation_nav, spaces

# The nav title. The tour and Docs/GETTING-STARTED.md say this name.
STARTER_SEQUENCE_NAME = "Welcome"
STARTER_GROUP = "Getting started"
STARTER_DESCRIPTION = (
    "A one-step hello. Run it to see a short message. It does not change your records."
)
STARTER_MESSAGE = "Welcome to pona flow. You just ran your first sequence."


def _cypher_string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def starter_read_cypher() -> str:
    """A read that returns one row and writes nothing."""
    return f"RETURN {_cypher_string(STARTER_MESSAGE)} AS message"


def install_starter_workflow(space_id: str) -> dict[str, str]:
    """File the Welcome sequence in this space. Safe to call again."""
    sid = (space_id or "").strip()
    if not sid:
        raise ValueError("space_id is required")

    existing = catalog.find_query_by_name(STARTER_SEQUENCE_NAME, sid)
    kind = str((existing or {}).get("kind") or "")
    if existing and kind == "sequence":
        return {"sequence_id": str(existing.get("id") or ""), "name": STARTER_SEQUENCE_NAME}

    if existing and kind == "operation":
        operation_id = str(existing.get("id") or "")
    else:
        operation_id = id_generator.generate_id()
        catalog.upsert_queries_catalog_row(
            operation_id,
            sid,
            STARTER_SEQUENCE_NAME,
            [starter_read_cypher()],
            [],
            [],
            kind="operation",
            operation="read",
            runtime_enabled=1,
            author_selectable=0,
            group_title=STARTER_GROUP,
            triggerable=0,
            description=STARTER_DESCRIPTION,
        )

    spaces.append_space_group(sid, STARTER_GROUP)
    sequence_id = operation_nav.publish_operation_sequence(sid, operation_id)
    if not sequence_id:
        raise RuntimeError("starter sequence was not published")
    return {"sequence_id": sequence_id, "name": STARTER_SEQUENCE_NAME}
