"""The quest engine a designer can build: a count loop, a while loop, and chance.

The world is authored once by ``_quest.py`` with the workbench's own building blocks.
Every scenario spawns its own hero, so the numbers it checks are its own.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _quest as quest  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime API + Neo4j"


def _split(ctx, hero_before: dict, hero_after: dict) -> tuple[int, int]:
    """Ambushes and safe turns, read back from what the hero lost and gained."""
    lost = hero_before["hp"] - hero_after["hp"]
    gained = hero_after["gold"] - hero_before["gold"]
    ctx.check(lost % quest.AMBUSH_DAMAGE == 0, f"hp fell by {lost}, not a multiple of {quest.AMBUSH_DAMAGE}")
    ctx.check(gained % quest.SAFE_LOOT == 0, f"gold rose by {gained}, not a multiple of {quest.SAFE_LOOT}")
    return lost // quest.AMBUSH_DAMAGE, gained // quest.SAFE_LOOT


@scenario(
    id="gd.engine.count-loop",
    category="Quest engine / Loops",
    description="Play a fixed number of turns: a 'for' loop of 5 passes over roll, encounter, ambush or safe travel, status.",
    expected="The run finishes after exactly 5 passes of 4 steps, and the hero record in Neo4j shows 5 turns "
    "whose hp loss and gold gain add up to 5 encounters.",
    tool=TOOL,
    order=300,
)
def count_loop(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Count")
    quest.spawn(ctx, w, hero)
    before = quest.hero_state(ctx, w, hero)
    started = time.monotonic()
    body = ctx.admin.run_sequence(w.space_id, w.sequences["play 5 turns"], {"hero": hero})
    elapsed = int((time.monotonic() - started) * 1000)
    ctx.check(body.get("status") == "inactive", f"the run ended {body.get('status')!r}: {body.get('message')}")
    ctx.check(quest.passes(body) == 5, f"the loop made {quest.passes(body)} passes, expected 5")
    ctx.check(len(body.get("executed") or []) == 20, f"{len(body.get('executed') or [])} steps ran, expected 20")
    after = quest.hero_state(ctx, w, hero)
    ambushes, safe = _split(ctx, before, after)
    ctx.check(after["turns"] == 5, f"the hero has {after['turns']} turns in Neo4j, expected 5")
    ctx.check(ambushes + safe == 5, f"{ambushes} ambushes + {safe} safe turns is not 5")
    resolved = body.get("resolved") or {}
    ctx.check(resolved.get("hp") == after["hp"], f"the run reported hp {resolved.get('hp')}, Neo4j has {after['hp']}")
    return f"5 passes, 20 steps in {elapsed} ms; {ambushes} ambush(es), {safe} safe; hero hp {after['hp']}, gold {after['gold']}"


@scenario(
    id="gd.engine.while-loop",
    category="Quest engine / Loops",
    description="Play while the hero is alive: a 'for/while' loop on hp > 0, started with the hero's hp passed in.",
    expected="The loop stops on the pass that takes hp to 0: 4 ambushes, hp exactly 0, and as many passes as turns.",
    tool=TOOL,
    order=310,
)
def while_loop(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "While")
    quest.spawn(ctx, w, hero)
    before = quest.hero_state(ctx, w, hero)
    started = time.monotonic()
    body = ctx.admin.run_sequence(w.space_id, w.sequences["play until dead"], {"hero": hero, "hp": quest.START_HP})
    elapsed = int((time.monotonic() - started) * 1000)
    ctx.check(body.get("status") == "inactive", f"the run ended {body.get('status')!r}: {body.get('message')}")
    after = quest.hero_state(ctx, w, hero)
    ambushes, safe = _split(ctx, before, after)
    turns = quest.passes(body)
    ctx.check(after["hp"] == 0, f"the hero ended with hp {after['hp']}, expected 0")
    ctx.check(ambushes == quest.START_HP // quest.AMBUSH_DAMAGE, f"{ambushes} ambushes, expected 4")
    ctx.check(after["turns"] == turns == ambushes + safe, f"{turns} passes, {after['turns']} turns, {ambushes}+{safe} encounters")
    return f"{turns} passes in {elapsed} ms ({ambushes} ambushes, {safe} safe) until hp 0; gold {after['gold']}"


@scenario(
    id="gd.engine.while-loop-unseeded",
    category="Quest engine / Loops",
    description="Run the same 'while hp > 0' loop the way a designer would: give only the hero, since hp is read by a step.",
    expected="The loop plays turns until the hero is dead, or the run says that hp has no value yet.",
    tool=TOOL,
    order=320,
    defect={
        "key": "runtime:for-while-alias-unbound-zero-passes-silent",
        "severity": "P2",
        "component": "runtime",
        "title": "A while loop on a value one of its steps reads (hp) makes zero passes and reports success, "
        "because the value is not known before the first pass",
        "area": "Loops",
        "leverage": 3,
    },
)
def while_loop_unseeded(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Unseeded")
    quest.spawn(ctx, w, hero)
    body = ctx.admin.run_sequence(w.space_id, w.sequences["play until dead"], {"hero": hero})
    after = quest.hero_state(ctx, w, hero)
    turns = quest.passes(body)
    explained = body.get("status") in ("error", "pending") and "hp" in str(body.get("message") or body.get("parameters") or "")
    ctx.check(
        turns > 0 or explained,
        f"status {body.get('status')!r}, {turns} passes, message {body.get('message')!r}; "
        f"the hero is alive and untouched (hp {after['hp']}, {after['turns']} turns)",
        detail=f"response: {str(body)[:600]}",
    )
    return f"{turns} passes; status {body.get('status')}"


@scenario(
    id="gd.random.in-sequence-roll",
    category="Quest engine / Chance",
    description="Probabilistic branching inside a sequence: a read step returns toInteger(rand() * 100) as d100 and a "
    f"decision sends d100 < {quest.AMBUSH_PERCENT} to the ambush step. Play 200 turns (40 runs of the 5-turn loop).",
    expected=f"200 turns land on the hero, every turn takes exactly one branch, and the ambush share is near {quest.AMBUSH_PERCENT}% "
    "(between 20% and 40%).",
    tool=TOOL,
    order=330,
)
def in_sequence_roll(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Roller")
    quest.spawn(ctx, w, hero)
    before = quest.hero_state(ctx, w, hero)
    client = quest.bulk_client(ctx)
    ctx.step(f"POST /api/spaces/{w.space_id}/sequences/<play 5 turns>/run with hero {hero!r}, 40 times in a row")
    rolls: set[int] = set()
    started = time.monotonic()
    for _ in range(40):
        body = client.run_sequence(w.space_id, w.sequences["play 5 turns"], {"hero": hero})
        ctx.check(body.get("status") == "inactive", f"a run ended {body.get('status')!r}: {body.get('message')}")
        rolls.add(int((body.get("resolved") or {}).get("d100", -1)))
    elapsed = time.monotonic() - started
    after = quest.hero_state(ctx, w, hero)
    ambushes, safe = _split(ctx, before, after)
    ctx.check(after["turns"] == 200, f"the hero has {after['turns']} turns, expected 200")
    ctx.check(ambushes + safe == 200, f"{ambushes} ambushes + {safe} safe turns is not 200")
    ctx.check(all(0 <= r <= 99 for r in rolls), f"a roll fell outside 0..99: {sorted(rolls)[:5]} .. {sorted(rolls)[-5:]}")
    share = ambushes / 2
    ctx.check(20 <= share <= 40, f"ambush share {share:.1f}% over 200 turns is not near {quest.AMBUSH_PERCENT}%")
    return f"200 turns in {elapsed:.1f} s ({200 / elapsed:.0f} turns/s): {ambushes} ambushes ({share:.1f}%), {safe} safe"


@scenario(
    id="gd.random.simulated-event",
    category="Quest engine / Chance",
    description=f"The product's own chance feature: a simulated event with outcomes weighted {quest.AMBUSH_PERCENT}/"
    f"{100 - quest.AMBUSH_PERCENT} runs a sequence that updates the hero and writes a log record. Step it 200 tics.",
    expected="200 emissions in SQLite, 200 turns and 200 log records in Neo4j, hp and gold matching the outcomes "
    f"drawn, and an ambush share near {quest.AMBUSH_PERCENT}% (between 20% and 40%).",
    tool=TOOL + " + SQLite",
    order=340,
)
def simulated_event(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Sim")
    quest.spawn(ctx, w, hero)
    quest.encounter_event(ctx, w, hero)
    session = quest.new_session(ctx, w)
    client = quest.bulk_client(ctx)
    ctx.step(f"POST /api/events/{w.event_id}/sessions/{session}/tic, 200 times in a row")
    labels: list[str] = []
    started = time.monotonic()
    for index in range(200):
        response = client.post(f"/api/events/{w.event_id}/sessions/{session}/tic")
        ctx.check(response.status_code == 200, f"tic {index + 1} answered {response.status_code}: {response.text[:300]}")
        emission = response.json()["emissions"][-1]
        ctx.check(emission.get("run_status") == "inactive", f"tic {index + 1}: the outcome's run ended {emission.get('run_status')!r}")
        labels.append(str(emission["outcome"]["label"]))
    elapsed = time.monotonic() - started
    ambushes, safe = labels.count("ambush"), labels.count("safe travel")
    after = quest.hero_state(ctx, w, hero)
    db = quest.catalog(ctx)
    emissions = db.scalar("SELECT count(*) FROM simulation_emissions WHERE session_id = ?", session)
    current_tic = db.scalar("SELECT current_tic FROM simulation_sessions WHERE id = ?", session)
    audited = db.audit_runs(w.sequences["apply outcome"], hero, trigger="simulated")
    logs = quest.log_count(ctx, w, hero)
    ctx.check(ambushes + safe == 200, f"outcome labels were {sorted(set(labels))}")
    ctx.check(after["turns"] == 200 and logs == 200, f"Neo4j: {after['turns']} turns, {logs} log records, expected 200 each")
    ctx.check(emissions == 200 and current_tic == 200 and audited == 200,
              f"SQLite: {emissions} emissions, current_tic {current_tic}, {audited} audit rows, expected 200 each")
    ctx.check(after["hp"] == quest.START_HP - quest.AMBUSH_DAMAGE * ambushes, f"hp {after['hp']} does not match {ambushes} ambushes")
    ctx.check(after["gold"] == quest.SAFE_LOOT * safe, f"gold {after['gold']} does not match {safe} safe turns")
    share = ambushes / 2
    ctx.check(20 <= share <= 40, f"ambush share {share:.1f}% over 200 tics is not near {quest.AMBUSH_PERCENT}%")
    return (
        f"200 tics in {elapsed:.1f} s ({200 / elapsed:.0f}/s): {ambushes} ambushes ({share:.1f}%), {safe} safe; "
        f"SQLite 200 emissions / 200 audit rows, Neo4j 200 turns / 200 log records"
    )


@scenario(
    id="gd.random.cypher-gate",
    category="Quest engine / Chance",
    description="The in-app chat's recipe for a random branch: a transition with condition type 'cypher'. Gate a step "
    "on 'rand() < 0.0', which can never be true, and run the sequence 5 times.",
    expected="The gated step never runs (or the transition is refused when it is saved).",
    tool="authoring MCP + runtime API",
    order=350,
    defect={
        "key": "runtime:non-parameter-transition-gates-always-fire",
        "severity": "P1",
        "component": "runtime",
        "title": "A transition gated with condition type cypher, implicit or query is saved and then always fires; "
        "only parameter gates are enforced",
        "area": "Transitions",
        "leverage": 4,
    },
)
def cypher_gate(ctx):
    w = quest.world(ctx)
    ctx.step(
        f"the sequence '{w.prefix} cypher gate' is {w.prefix}_gate_start -> {w.prefix}_gate_never, joined by "
        "create_step_transition(condition_type='cypher', condition='rand() < 0.0')"
    )
    trails = []
    for _ in range(5):
        body = ctx.admin.run_sequence(w.space_id, w.sequences["cypher gate"], {})
        trails.append(str((body.get("resolved") or {}).get("trail")))
    fired = sum(1 for trail in trails if "never" in trail)
    ctx.check(fired == 0, f"the step behind the gate ran in {fired} of 5 runs (trail {trails[0]!r})")
    return "the gated step never ran"
