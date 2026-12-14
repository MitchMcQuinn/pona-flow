"""The Game Designer's world: a hero record, a turn loop with a random encounter, and the
adversarial fixtures (runaway loops, paced loops, a simulated event).

Everything here is authored through the authoring MCP with the same building blocks the
workbench offers (a schema, read/update steps, a decision step, transitions, a sequence with
a loop type, a simulated event). Scenario files in this directory import it with
``from _quest import ...``; the leading underscore keeps the runner from loading it as a suite
file.

Shape of one turn (the cycle the count loop and the while loop both walk):

    roll (read: d100 = toInteger(rand() * 100))
      -> encounter (decision: ambushed = $d100 < AMBUSH_PERCENT)
           -> ambush (update: hp - 25, turns + 1)      when ambushed
           -> safe   (update: gold + 10, turns + 1)    when not ambushed
      -> status (read: hp, gold, turns)
      -> back to roll
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from qalib import config
from qalib.flows import FlowBuilder, new_prefix

SPACE_NAME = "Quest World"
GROUP = "Quest engine"
AMBUSH_PERCENT = 30
AMBUSH_DAMAGE = 25
SAFE_LOOT = 10
START_HP = 100
FREEZE_CAP = 3000  # passes of the write-free runaway loop used to measure the freeze
HUGE_CAP = 100_000_000  # only saved, to show the cap has no upper limit
PACED_PASSES = 3
PACED_DELAY_SECONDS = 1
STATE_FILE = "quest-world.json"
DATA_DB = config.REPO_ROOT / "data.db"


# A saved world that lacks one of these was authored by an older version of this file.
REQUIRED_SEQUENCES = {
    "spawn", "one turn", "play 5 turns", "play until dead", "apply outcome", "forever default",
    "forever freeze", "forever huge", "forever cap5", "count over cap", "while typo", "paced turns",
    "cypher gate", "alive check",
}


@dataclass
class World:
    space_id: str
    prefix: str
    hero_schema: str
    log_schema: str
    sequences: dict[str, str] = field(default_factory=dict)
    steps: dict[str, str] = field(default_factory=dict)
    event_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _operation(b: FlowBuilder, name: str, schema: str, **arguments: Any) -> str:
    """A saved read or update on the hero, filtered by ``$hero``. Returns the STEP label."""
    result = b.authoring.call(
        "create_operation",
        space_id=b.space_id,
        name=b.label(name),
        group_title=GROUP,
        node_label="INSTANCE",
        attributive_label=schema,
        where=[{"property_key": "name", "operator": "=", "value": "$hero"}],
        add_as_sequence=False,
        **arguments,
    )
    return str(result["step_attributive_label"])


def _build(ctx: Any, space_id: str) -> World:
    b = FlowBuilder(ctx.authoring(space_id), ctx.admin, space_id, prefix=new_prefix("g"), group=GROUP)
    hero = b.schema(
        "hero",
        [
            {"key": "name", "value_type": "string", "is_required": True, "is_label": True},
            {"key": "hp", "value_type": "number"},
            {"key": "gold", "value_type": "number"},
            {"key": "turns", "value_type": "number"},
        ],
    )
    log = b.schema(
        "turn_log",
        [
            {"key": "title", "value_type": "string", "is_required": True, "is_label": True},
            {"key": "hero", "value_type": "string"},
        ],
    )
    world = World(space_id=space_id, prefix=b.prefix, hero_schema=hero, log_schema=log)
    needs_hero = [{"name": "hero", "is_required": True}]

    b.create_instance_operation(
        "spawn",
        hero,
        {"name": "$hero", "hp": str(START_HP), "gold": "0", "turns": "0"},
        needs_hero,
    )

    # -- one turn, with the random encounter ---------------------------------
    roll = _operation(
        b,
        "roll",
        hero,
        operation="read",
        parameters=needs_hero,
        return_items=[{"expression": "toInteger(rand() * 100)", "alias": "d100"}],
    )
    ambushed = f"{b.prefix}_ambushed"
    encounter = b.decide("encounter", ambushed, "$d100", "<", AMBUSH_PERCENT)
    ambush = _operation(
        b,
        "ambush",
        hero,
        operation="update",
        parameters=needs_hero,
        set_expressions=[f"{hero}.hp = {hero}.hp - {AMBUSH_DAMAGE}", f"{hero}.turns = {hero}.turns + 1"],
    )
    safe = _operation(
        b,
        "safe",
        hero,
        operation="update",
        parameters=needs_hero,
        set_expressions=[f"{hero}.gold = {hero}.gold + {SAFE_LOOT}", f"{hero}.turns = {hero}.turns + 1"],
    )
    status = _operation(
        b,
        "status",
        hero,
        operation="read",
        parameters=needs_hero,
        return_items=[
            {"expression": f"{hero}.hp", "alias": "hp"},
            {"expression": f"{hero}.gold", "alias": "gold"},
            {"expression": f"{hero}.turns", "alias": "turns"},
        ],
    )
    b.link(roll, encounter)
    b.link(encounter, ambush, when=(ambushed, True))
    b.link(encounter, safe, when=(ambushed, False))
    b.link(ambush, status)
    b.link(safe, status)
    b.link(status, roll)
    b.sequence("one turn", roll, description="One turn: roll, resolve the encounter, report the hero.")
    b.sequence("play 5 turns", roll, loop={"type": "for", "count": 5}, description="Five turns.")
    alive = {"parameter": "hp", "operator": ">", "value": "0"}
    b.sequence("play until dead", roll, loop={"type": "for_while", "condition": alive}, description="Turns while hp > 0.")
    world.steps.update(roll=roll, encounter=encounter, ambush=ambush, safe=safe, status=status, ambushed=ambushed)

    # -- the sequence a simulated event runs: apply an outcome, write a log record ----
    apply = _operation(
        b,
        "apply",
        hero,
        operation="update",
        parameters=needs_hero + [{"name": "damage", "value": "0"}, {"name": "loot", "value": "0"}],
        set_expressions=[
            f"{hero}.hp = {hero}.hp - toInteger($damage)",
            f"{hero}.gold = {hero}.gold + toInteger($loot)",
            f"{hero}.turns = {hero}.turns + 1",
        ],
    )
    write_log = b.create_instance_operation(
        "log",
        log,
        {"title": "$outcome_label", "hero": "$hero"},
        [{"name": "outcome_label", "is_required": True}, {"name": "hero", "is_required": True}],
        add_as_sequence=False,
    )["step_attributive_label"]
    b.link(apply, write_log)
    b.sequence("apply outcome", apply, description="Apply one encounter outcome to the hero and log it.")

    # -- runaway loops ------------------------------------------------------------
    forever = {"parameter": "go", "operator": "=", "value": "yes"}
    gate_params = needs_hero + [{"name": "go", "is_required": True}]
    gate = _operation(
        b, "gate", hero, operation="read", parameters=gate_params,
        return_items=[{"expression": f"{hero}.hp", "alias": "hp_now"}],
    )
    tick = b.mark("tick", "t")
    b.link(gate, tick)
    b.link(tick, gate)
    b.sequence("forever default", gate, loop={"type": "for_while", "condition": forever})
    b.sequence("forever freeze", gate, loop={"type": "for_while", "condition": forever, "max_iterations": FREEZE_CAP})
    b.sequence("forever huge", gate, loop={"type": "for_while", "condition": forever, "max_iterations": HUGE_CAP})  # never run
    b.sequence("count over cap", gate, loop={"type": "for", "count": 2000})
    b.sequence("while typo", gate, loop={"type": "for_while", "condition": {"parameter": "hp_left", "operator": ">", "value": "0"}})

    wgate = _operation(
        b, "wgate", hero, operation="read", parameters=gate_params,
        return_items=[{"expression": f"{hero}.hp", "alias": "hp_seen"}],
    )
    wtick = _operation(
        b, "wtick", hero, operation="update", parameters=needs_hero,
        set_expressions=[f"{hero}.turns = {hero}.turns + 1"],
    )
    b.link(wgate, wtick)
    b.link(wtick, wgate)
    b.sequence("forever cap5", wgate, loop={"type": "for_while", "condition": forever, "max_iterations": 5})

    # -- a paced loop: parks between passes ------------------------------------------
    pace = _operation(
        b, "pace", hero, operation="update", parameters=needs_hero,
        set_expressions=[f"{hero}.turns = {hero}.turns + 1"],
    )
    b.link(pace, pace)
    b.sequence(
        "paced turns", pace,
        loop={"type": "for", "count": PACED_PASSES, "delay_seconds": PACED_DELAY_SECONDS},
        description="Three turns, one second apart.",
    )

    # -- what the in-app chat suggests for a random branch: a cypher-gated transition ----
    start, never = b.mark("gate_start", "start."), b.mark("gate_never", "never.")
    b.authoring.call(
        "create_step_transition", space_id=space_id, from_step=start, to_step=never,
        condition_type="cypher", condition="rand() < 0.0",
    )
    b.sequence("cypher gate", start)

    # -- a decision on an input nobody is asked for ------------------------------------
    b.decide("alive_check", f"{b.prefix}_alive", "$hp", ">", 0, mark="checked.")
    b.sequence("alive check", b.label("alive_check"))

    world.sequences = dict(b.sequences)

    # The product's own probability feature, a simulated event, is saved by encounter_event().
    world.event_id = ctx.admin.generate_id()
    return world


def world(ctx: Any) -> World:
    """The quest world, authored once per instance and reused while it still exists."""
    if "quest_world" in ctx.shared:
        cached = ctx.shared["quest_world"]
        ctx.step(f"use the quest world {cached.prefix}_* in {cached.space_id} (authored by _quest.py)")
        return cached
    space_id = ctx.space(SPACE_NAME, "Game Designer persona: world and quest progression engine")
    saved = config.load_state(STATE_FILE)
    if REQUIRED_SEQUENCES <= set(saved.get("sequences") or {}) and saved.get("space_id") == space_id:
        listed = {str(s.get("id")) for s in ctx.admin.list_sequences(space_id)}
        if set(saved["sequences"].values()) <= listed:
            found = World(**saved)
            ctx.shared["quest_world"] = found
            ctx.step(f"use the quest world {found.prefix}_* in {space_id} (authored by _quest.py)")
            return found
    ctx.step(
        f"author the quest world in {space_id} through the authoring MCP: hero and turn_log schemas, "
        "a roll/encounter/ambush/safe/status turn cycle, count and while sequences, runaway and "
        "paced loops (qa-harness/scenarios/game-designer/_quest.py)"
    )
    built = _build(ctx, space_id)
    config.save_state(STATE_FILE, built.to_dict())
    ctx.shared["quest_world"] = built
    return built


def encounter_event(ctx: Any, w: World, hero: str) -> str:
    """Save (or re-point) the simulated event so its outcomes act on ``hero``. Returns its id."""
    package = {
        "tic_unit": "hours",
        "tic_duration": 1,
        "sequence_id": w.sequences["apply outcome"],
        "probabilities": [
            {
                "id": "p_encounter",
                "name": "encounter",
                "description": "",
                "priority": 1,
                "schedule": {"type": "recurring", "every_x": 1, "delay_y": 0},
                "outcomes": [
                    {"id": "o_ambush", "label": "ambush", "weight": str(AMBUSH_PERCENT),
                     "payload": {"hero": hero, "damage": str(AMBUSH_DAMAGE), "loot": "0"}},
                    {"id": "o_safe", "label": "safe travel", "weight": str(100 - AMBUSH_PERCENT),
                     "payload": {"hero": hero, "damage": "0", "loot": str(SAFE_LOOT)}},
                ],
            }
        ],
    }
    response = ctx.admin.post(
        "/api/events/upsert",
        {
            "id": w.event_id,
            "space_id": w.space_id,
            "name": f"{w.prefix} random encounters",
            "type": "simulated",
            "enabled": True,
            "sequences": [],
            "simulation_package": package,
        },
    )
    ctx.check(response.status_code == 200, f"saving the simulated event answered {response.status_code}: {response.text[:300]}")
    return w.event_id


def new_session(ctx: Any, w: World) -> str:
    response = ctx.admin.post(f"/api/events/{w.event_id}/sessions", {"world_start_at": "2026-01-01T00:00:00Z"})
    ctx.check(response.status_code == 201, f"creating a simulation session answered {response.status_code}: {response.text[:300]}")
    return str(response.json()["id"])


# -- heroes ------------------------------------------------------------------------


def hero_name(ctx: Any, stem: str) -> str:
    return f"{stem}-{ctx.run_id[-13:]}-{int(time.time() * 1000) % 100000}"


def spawn(ctx: Any, w: World, name: str) -> None:
    body = ctx.admin.run_sequence(w.space_id, w.sequences["spawn"], {"hero": name})
    ctx.check(body.get("status") == "inactive", f"spawning the hero {name!r} ended {body.get('status')!r}: {body.get('message')}")


def hero_state(ctx: Any, w: World, name: str) -> dict[str, Any]:
    rows = ctx.graph.query(
        "MATCH (n:INSTANCE {attributive_label: $label, name: $name}) "
        "RETURN n.hp AS hp, n.gold AS gold, n.turns AS turns",
        label=w.hero_schema,
        name=name,
    )
    ctx.check(len(rows) == 1, f"Neo4j holds {len(rows)} hero record(s) named {name!r}, expected 1")
    return dict(rows[0])


def log_count(ctx: Any, w: World, name: str) -> int:
    return int(
        ctx.graph.scalar(
            "MATCH (n:INSTANCE {attributive_label: $label, hero: $name}) RETURN count(n)",
            label=w.log_schema,
            name=name,
        )
        or 0
    )


def passes(body: dict[str, Any]) -> int:
    executed = body.get("executed") or []
    return (max(int(e.get("iteration") or 0) for e in executed) + 1) if executed else 0


# -- the catalog SQLite (this machine's file only, opened read-only) ------------------


class Catalog:
    def __init__(self) -> None:
        if not DATA_DB.is_file():
            raise RuntimeError(f"no catalog database at {DATA_DB}")
        self.conn = sqlite3.connect(f"file:{DATA_DB}?mode=ro", uri=True, timeout=10)

    def close(self) -> None:
        self.conn.close()

    def scalar(self, sql: str, *args: Any) -> Any:
        row = self.conn.execute(sql, args).fetchone()
        return row[0] if row else None

    def audit_runs(self, sequence_id: str, hero: str, trigger: str = "") -> int:
        """Audit rows of ``sequence_id`` whose parameter map names ``hero``."""
        sql = (
            "SELECT count(*) FROM audit_log WHERE sequence_ids LIKE ? "
            "AND json_extract(parameter_map, '$.hero') = ?"
        )
        args: list[Any] = [f'%"{sequence_id}"%', hero]
        if trigger:
            sql += " AND trigger = ?"
            args.append(trigger)
        return int(self.scalar(sql, *args) or 0)


def catalog(ctx: Any) -> Catalog:
    if "quest_catalog" not in ctx.shared:
        ctx.shared["quest_catalog"] = Catalog()
    return ctx.shared["quest_catalog"]


def scrub(text: str) -> str:
    """Model replies are recorded as evidence; keep the chat and embedding settings out of them."""
    for key, value in os.environ.items():
        if key.startswith(("PONA_FLOW_CHAT_", "PONA_FLOW_EMBED_")) and len(value) >= 3:
            text = re.sub(re.escape(value), "[redacted]", text, flags=re.IGNORECASE)
    return text


def bulk_client(ctx: Any) -> Any:
    """An admin client whose requests are not written into the scenario's step list."""
    client = ctx.session.admin().clone(label="bulk")
    client.trace = []
    ctx._cleanup.append(client.close)
    return client
