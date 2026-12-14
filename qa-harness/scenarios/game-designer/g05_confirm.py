"""Defects found while building the harness (DEF-harness-008, 010, 014), checked again in the
terms a game designer meets them. DEF-harness-009 is ``gd.load.paced-loops`` in g04_load.py.

Each scenario carries the original defect's key, so a failure here adds the designer-side
evidence to that defect instead of opening a new one.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _quest as quest  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime API + Neo4j"
ABC = "hp 'abc'"


@scenario(
    id="gd.confirm.replayed-turn",
    category="Confirm harness defects",
    description="DEF-harness-008 from the designer's side: a 5-turn loop finishes, the response is lost on the way back, and "
    "the game client sends the same request again with the run's state_id.",
    expected="The finished result comes back and the hero still has 5 turns.",
    tool=TOOL,
    order=600,
    defect={
        "key": "runtime:finished-state-id-reruns-sequence",
        "severity": "P1",
        "component": "runtime",
        "title": "Re-sending a finished run's state_id runs the whole sequence again and duplicates its writes",
        "area": "Run state",
        "leverage": 5,
    },
)
def replayed_turn(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Replay")
    quest.spawn(ctx, w, hero)
    first = ctx.admin.run_sequence(w.space_id, w.sequences["play 5 turns"], {"hero": hero})
    ctx.check(first.get("status") == "inactive" and first.get("state_id"), f"the first run ended {first.get('status')!r}")
    once = quest.hero_state(ctx, w, hero)
    ctx.check(once["turns"] == 5, f"the hero has {once['turns']} turns after the first run, expected 5")
    again = ctx.admin.run_sequence(w.space_id, w.sequences["play 5 turns"], {"hero": hero}, state_id=str(first["state_id"]))
    twice = quest.hero_state(ctx, w, hero)
    ctx.check(
        twice["turns"] == 5,
        f"the repeated request answered {again.get('status')!r} after {quest.passes(again)} more passes "
        f"({len(again.get('executed') or [])} steps): the hero now has {twice['turns']} turns, hp {once['hp']} -> {twice['hp']}, "
        f"gold {once['gold']} -> {twice['gold']}. A retry plays the turns twice, with new dice",
        detail=f"first: state_id {first.get('state_id')}, resolved {first.get('resolved')}\nagain: state_id {again.get('state_id')}, resolved {again.get('resolved')}",
    )
    return "the repeated request returned the finished run; the hero still has 5 turns"


@scenario(
    id="gd.confirm.while-typo",
    category="Confirm harness defects",
    description="DEF-harness-010 from the designer's side: a 'while' loop whose condition names hp_left, when the step in the loop "
    "returns hp_now (a one-word slip). The sequence saves; run it.",
    expected="Saving is refused with the reason, or the run answers a 4xx or an error status that names the problem. Not HTTP 500.",
    tool=TOOL,
    order=610,
    defect={
        "key": "runtime:for-while-undeclared-parameter-500",
        "severity": "P2",
        "component": "runtime",
        "title": "for_while on a name that is not a declared parameter saves fine, then every run is HTTP 500",
        "area": "Loops",
        "leverage": 3,
    },
)
def while_typo(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Typo")
    quest.spawn(ctx, w, hero)
    run = ctx.admin.post(
        f"/api/spaces/{w.space_id}/sequences/{w.sequences['while typo']}/run", {"params": {"hero": hero, "go": "yes"}}
    )
    compose = ctx.admin.post("/api/sequence/compose", {"space_id": w.space_id, "query_id": w.sequences["while typo"]})
    ctx.step(
        f"the workbench's own call for the same sequence, POST /api/sequence/compose, answers {compose.status_code}; "
        "the workbench then leaves Run disabled and shows no message (see gd.journey.loop-needs-cycle-message)"
    )
    ctx.check(
        run.status_code < 500 and compose.status_code < 500,
        f"create_sequence accepted the loop; the run answered HTTP {run.status_code} and the workbench's compose call "
        f"HTTP {compose.status_code}: {run.text[:300]}",
        detail=f"run: {run.text[:1000]}\ncompose: {compose.text[:1000]}",
    )
    return f"run answered {run.status_code}, compose {compose.status_code}"


@scenario(
    id="gd.confirm.missing-hp",
    category="Confirm harness defects",
    description="DEF-harness-014 from the designer's side: an 'is the hero alive?' decision compares $hp > 0. Run it three ways: "
    "with hp 50, with no hp at all, and with hp 'abc'.",
    expected="hp 50 is alive. A missing hp is asked for (status 'pending') or reported; 'abc' is rejected or reported. "
    "Neither silently picks a branch.",
    tool=TOOL,
    order=620,
    defect={
        "key": "runtime:operation-step-compares-text-to-number",
        "severity": "P2",
        "component": "runtime",
        "title": "Decision steps silently mis-route bad input: 'abc' > 100 is true, a missing value is false",
        "area": "Operation steps",
        "leverage": 3,
    },
)
def missing_hp(ctx):
    w = quest.world(ctx)
    flag = f"{w.prefix}_alive"
    sequence = w.sequences["alive check"]
    runs = {
        "hp 50": ctx.admin.run_sequence(w.space_id, sequence, {"hp": 50}),
        "no hp": ctx.admin.run_sequence(w.space_id, sequence, {}),
        ABC: ctx.admin.run_sequence(w.space_id, sequence, {"hp": "abc"}),
    }
    seen = {name: (body.get("status"), (body.get("resolved") or {}).get(flag)) for name, body in runs.items()}
    ctx.step(f"status and {flag} per run: {seen}")
    ctx.check(seen["hp 50"] == ("inactive", True), f"hp 50 gave {seen['hp 50']}, expected ('inactive', True)")
    problems = []
    if seen["no hp"][0] == "inactive":
        problems.append(f"with no hp the run finished 'inactive' with {flag} = {seen['no hp'][1]}: the hero is declared dead "
                        "and nothing asks for the missing value")
    if seen[ABC][0] == "inactive":
        problems.append(f"with hp 'abc' the run finished 'inactive' with {flag} = {seen[ABC][1]}")
    ctx.check(not problems, "; ".join(problems), detail="\n".join(f"{name}: {str(body)[:700]}" for name, body in runs.items()))
    return "a missing or non-numeric hp was asked for or reported"
