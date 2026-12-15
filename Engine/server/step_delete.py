"""
STEP pattern delete cascade — resolution, preview, and execution.

Deleting a STEP must not leave dangling sequences: a sequence is a chain of STEP nodes
matched by ``attributive_label``, so removing a STEP that a sequence references would
leave that sequence pointing at a node that no longer exists. This module resolves the
full blast radius of a STEP delete and cascades it across the three pattern stores:

- Neo4j (the space's resolved store): STEP nodes + POINTS_TO relationships.
- ``entities`` (per-space SQLite mirror): one row per node/relationship.
- ``queries`` (catalog ``data.db``): the dependent sequences (kind = 'sequence').

A delete always **purges** — physically removing the STEP, its relationship patterns, and
every dependent sequence / orphaned state package — then strips the affected labels from
every space's nav index.

Split into a read-only :func:`preview_step_deletion` and :func:`execute_step_deletion`,
which only mutates when ``confirm=True``.
"""

from __future__ import annotations

from typing import Any

from . import cypher_utils, graph, spaces
from .schema_delete import (
    _catalog_queries,
    _graph_single_column,
    _labels_in_cypher_array,
    _state_rows,
    delete_catalog_rows,
    delete_entities_rows,
)


def _canonical_step_label(space_id: str, attributive_label: str) -> str:
    """Stored STEP attributive_label matching *attributive_label*, including UPPER_SNAKE aliases.

    Create-STEP titles can land on the graph as display names (``Call Discord General
    Webhook``) while delete/nav look up the normalized form (``CALL_DISCORD_GENERAL_WEBHOOK``).
    Exact match wins; otherwise a unique normalized match is accepted.
    """
    al = (attributive_label or "").strip()
    if not al:
        return ""
    exact = _graph_single_column(
        space_id,
        "MATCH (n:STEP {attributive_label: $al}) RETURN n.attributive_label AS label",
        {"al": al},
        "label",
    )
    if exact:
        return exact[0]

    wanted = cypher_utils.normalize_attributive_label(al)
    if not wanted:
        return ""
    rows = graph.run_cypher_for_space(
        space_id,
        "MATCH (n:STEP) RETURN DISTINCT n.attributive_label AS label",
        {},
    )
    matches: list[str] = []
    for row in rows.get("records") or []:
        label = (row.get("label") or "").strip()
        if label and cypher_utils.normalize_attributive_label(label) == wanted:
            matches.append(label)
    unique = list(dict.fromkeys(matches))
    if len(unique) == 1:
        return unique[0]
    if len(unique) > 1:
        raise ValueError(
            f"Multiple STEP nodes match attributive_label {al!r} in space {space_id!r}: {unique}"
        )
    return ""


def sequence_references_step(
    seq_step_labels: list[str] | set[str],
    seq_all_labels: set[str],
    step_labels: set[str],
    relationship_labels: set[str],
) -> bool:
    """True when a sequence MATCHES one of *step_labels* (display or UPPER_SNAKE) or a rel pattern."""
    if any(
        cypher_utils.attributive_labels_equivalent(seq_label, step_label)
        for seq_label in seq_step_labels
        for step_label in step_labels
        if seq_label and step_label
    ):
        return True
    return bool(set(relationship_labels) & set(seq_all_labels))


def _resolve_graph_targets(space_id: str, attributive_label: str) -> dict[str, Any]:
    """
    Collect graph-side ids/labels for a STEP delete from the space's Neo4j store.

    Returns the STEP node ids for this label, the ids of POINTS_TO relationships touching
    those nodes, and the attributive_labels of those relationship patterns.
    """
    al = _canonical_step_label(space_id, attributive_label) or (attributive_label or "").strip()

    step_node_ids = _graph_single_column(
        space_id,
        "MATCH (n:STEP {attributive_label: $al}) RETURN n.id AS id",
        {"al": al},
        "id",
    )

    rel_rows = graph.run_cypher_for_space(
        space_id,
        "MATCH (n:STEP {attributive_label: $al})-[r:POINTS_TO]-() "
        "RETURN DISTINCT r.id AS id, r.attributive_label AS label",
        {"al": al},
    )
    rel_ids: list[str] = []
    rel_labels: set[str] = set()
    for row in rel_rows.get("records") or []:
        rid = (row.get("id") or "").strip()
        rlabel = (row.get("label") or "").strip()
        if rid:
            rel_ids.append(rid)
        if rlabel:
            rel_labels.add(rlabel)

    return {
        "step_node_ids": step_node_ids,
        "step_rel_ids": rel_ids,
        "relationship_labels": sorted(rel_labels, key=str.casefold),
    }


def _sequence_entry_label(raw_cypher: str | None) -> str:
    """The entry (first) STEP attributive_label of a sequence query, used for nav index cleanup."""
    labels = spaces._parse_sequence_cypher_labels(raw_cypher)
    return labels[0] if labels else ""


def resolve_step_deletion(space_id: str, attributive_label: str) -> dict[str, Any]:
    """
    Compute the full set of artifacts affected by deleting STEP *attributive_label*.

    Pure read; never mutates. The returned dict drives both the preview and the execution
    (which re-resolves to avoid acting on stale data).
    """
    sid = (space_id or "").strip()
    al = (attributive_label or "").strip()
    if not sid:
        raise ValueError("space_id is required")
    if not al:
        raise ValueError("attributive_label is required")

    canonical = _canonical_step_label(sid, al)
    if not canonical:
        raise ValueError(f"No STEP node with attributive_label {al!r} in space {sid!r}")

    targets = _resolve_graph_targets(sid, canonical)
    if not targets["step_node_ids"]:
        raise ValueError(f"No STEP node with attributive_label {al!r} in space {sid!r}")

    # The stored graph label, the name the caller used, and POINTS_TO patterns touching it.
    step_keys = {canonical, al}
    affected_labels = step_keys | set(targets["relationship_labels"])

    # Sequences depend on a STEP when their cypher matches it by attributive_label (as a
    # chained STEP) or references one of the affected relationship-pattern labels.
    queries = _catalog_queries(sid)
    affected_sequences: list[dict[str, str]] = []
    affected_sequence_ids: set[str] = set()
    sequence_entry_labels: set[str] = set()
    for q in queries:
        if q["kind"] != "sequence":
            continue
        seq_step_labels = set(spaces._parse_sequence_cypher_labels(q["cypher"]))
        seq_labels = _labels_in_cypher_array(q["cypher"])
        if sequence_references_step(
            seq_step_labels,
            seq_labels,
            step_keys,
            set(targets["relationship_labels"]),
        ):
            affected_sequences.append({"id": q["id"], "name": q["name"]})
            affected_sequence_ids.add(q["id"])
            entry = _sequence_entry_label(q["cypher"])
            if entry:
                sequence_entry_labels.add(entry)

    # Removing these labels from spaces' nav indexes hides the step and its dependent
    # sequences (a sequence's nav label is its entry STEP's attributive_label).
    strip_labels = affected_labels | sequence_entry_labels

    # State packages that reference an affected sequence id or either form of the step label.
    ref_tokens = affected_sequence_ids | step_keys
    affected_state: list[dict[str, str]] = []
    for state in _state_rows(sid):
        package = state["package"]
        if any(token and token in package for token in ref_tokens):
            affected_state.append({"id": state["id"], "status": state["status"]})

    return {
        "space_id": sid,
        "attributive_label": canonical,
        "affected_labels": sorted(affected_labels, key=str.casefold),
        "relationship_labels": targets["relationship_labels"],
        "step_node_ids": targets["step_node_ids"],
        "step_rel_ids": targets["step_rel_ids"],
        "affected_sequences": affected_sequences,
        "affected_sequence_ids": sorted(affected_sequence_ids),
        "affected_state": affected_state,
        "strip_labels": sorted(strip_labels, key=str.casefold),
    }


def _build_warnings(_resolution: dict[str, Any]) -> list[dict[str, Any]]:
    return []


def preview_step_deletion(space_id: str, attributive_label: str) -> dict[str, Any]:
    """Read-only dry run: what a STEP delete *would* do, plus warnings. Mutates nothing."""
    resolution = resolve_step_deletion(space_id, attributive_label)
    return {
        "space_id": resolution["space_id"],
        "attributive_label": resolution["attributive_label"],
        "requires_confirmation": True,
        "summary": {
            "relationship_patterns": len(resolution["relationship_labels"]),
            "sequences": len(resolution["affected_sequences"]),
            "execution_packages": len(resolution["affected_state"]),
        },
        "affected": {
            "labels": resolution["affected_labels"],
            "relationship_labels": resolution["relationship_labels"],
            "sequences": resolution["affected_sequences"],
            "execution_packages": resolution["affected_state"],
        },
        "warnings": _build_warnings(resolution),
    }


def _delete_graph_nodes(space_id: str, attributive_label: str) -> dict[str, int]:
    """DETACH DELETE the STEP nodes from the space's graph (idempotent)."""
    al = _canonical_step_label(space_id, attributive_label) or (attributive_label or "").strip()
    out = graph.run_cypher_for_space(
        space_id,
        "MATCH (n:STEP {attributive_label: $al}) DETACH DELETE n",
        {"al": al},
    )
    deleted = int(out.get("summary", {}).get("counters", {}).get("nodes_deleted", 0))
    return {"nodes_deleted": deleted}


def execute_step_deletion(
    space_id: str, attributive_label: str, confirm: bool = False
) -> dict[str, Any]:
    """
    Apply the STEP delete cascade. Requires ``confirm=True`` (callers should show the
    preview first).

    Always purges: removes the STEP, its relationship patterns, dependent sequences, and
    orphaned state packages from Neo4j, ``entities``, and the catalog, then strips the
    affected labels from every space's nav index. Ordered graph → entities → catalog →
    labels; every step is idempotent so a partial failure can be retried.
    """
    if not confirm:
        raise ValueError("confirm must be true to execute a step deletion")

    resolution = resolve_step_deletion(space_id, attributive_label)
    sid = resolution["space_id"]
    al = resolution["attributive_label"]

    result: dict[str, Any] = {
        "space_id": sid,
        "attributive_label": al,
        "warnings": _build_warnings(resolution),
    }

    result["graph"] = _delete_graph_nodes(sid, al)
    result["entities_deleted"] = delete_entities_rows(
        sid, resolution["step_node_ids"] + resolution["step_rel_ids"]
    )
    result["catalog"] = delete_catalog_rows(
        sid,
        resolution["affected_sequence_ids"],
        [s["id"] for s in resolution["affected_state"]],
    )
    stripped = spaces.remove_space_attributive_labels(sid, resolution["strip_labels"])
    result["unlinked_labels"] = stripped.get("removed", [])
    result["purged"] = True
    return result
