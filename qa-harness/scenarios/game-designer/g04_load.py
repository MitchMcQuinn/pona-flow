"""Rapid concurrent state changes: do Neo4j (the world) and SQLite (the catalog's audit
trail, simulation sessions and run states) stay in step?

Each scenario counts what the callers were told, what Neo4j holds and what SQLite holds,
and compares the three.
"""

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _quest as quest  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime API + Neo4j + SQLite"
WORKERS = 16


def _pool(ctx, size: int):
    return [quest.bulk_client(ctx) for _ in range(size)]


def _latency(samples: list[float]) -> str:
    ordered = sorted(samples)
    return f"median {ordered[len(ordered) // 2] * 1000:.0f} ms, p95 {ordered[int(len(ordered) * 0.95) - 1] * 1000:.0f} ms"


@scenario(
    id="gd.load.concurrent-turns",
    category="Load / Neo4j and SQLite in step",
    description=f"120 turns hit one hero at once ({WORKERS} callers at a time): 60 ambushes of 1 damage and 60 safe turns of 1 gold, "
    "each a run of the two-step 'apply outcome' sequence (update the hero, create a log record).",
    expected="Every run succeeds. Neo4j: turns 120, hp 100 - 60, gold 60, 120 log records (60 of each kind). SQLite: 120 audit rows "
    "for the sequence and hero. No update is lost and none is applied twice.",
    tool=TOOL,
    order=500,
)
def concurrent_turns(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Crowd")
    quest.spawn(ctx, w, hero)
    clients = _pool(ctx, WORKERS)
    jobs = [("ambush", 1, 0) if n % 2 == 0 else ("safe travel", 0, 1) for n in range(120)]
    ctx.step(
        f"{WORKERS} threads send 120 x POST /api/spaces/{w.space_id}/sequences/<apply outcome>/run with params "
        f"{{'hero': {hero!r}, 'damage': 1|0, 'loot': 0|1, 'outcome_label': 'ambush'|'safe travel'}}"
    )

    def turn(index: int):
        label, damage, loot = jobs[index]
        started = time.monotonic()
        response = clients[index % WORKERS].post(
            f"/api/spaces/{w.space_id}/sequences/{w.sequences['apply outcome']}/run",
            {"params": {"hero": hero, "damage": damage, "loot": loot, "outcome_label": label}},
            timeout=120,
        )
        status = response.json().get("status") if response.status_code == 200 else response.text[:200]
        return response.status_code, status, time.monotonic() - started

    started = time.monotonic()
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(turn, range(120)))
    elapsed = time.monotonic() - started
    succeeded = sum(1 for code, status, _ in results if code == 200 and status == "inactive")
    failures = sorted({f"{code} {status}" for code, status, _ in results if not (code == 200 and status == "inactive")})

    state = quest.hero_state(ctx, w, hero)
    logs = quest.log_count(ctx, w, hero)
    by_kind = {
        row["title"]: row["n"]
        for row in ctx.graph.query(
            "MATCH (l:INSTANCE {attributive_label: $label, hero: $hero}) RETURN l.title AS title, count(*) AS n",
            label=w.log_schema, hero=hero,
        )
    }
    audited = quest.catalog(ctx).audit_runs(w.sequences["apply outcome"], hero)
    ctx.step(
        f"counts: callers told 'inactive' {succeeded}/120; Neo4j turns {state['turns']}, hp {state['hp']}, gold {state['gold']}, "
        f"log records {logs} {by_kind}; SQLite audit rows {audited}"
    )
    ctx.check(succeeded == 120, f"{120 - succeeded} of 120 concurrent runs did not succeed: {failures[:3]}")
    ctx.check(state["turns"] == 120, f"Neo4j has {state['turns']} turns for 120 successful runs")
    ctx.check(state["hp"] == quest.START_HP - 60 and state["gold"] == 60, f"hp {state['hp']} / gold {state['gold']}, expected 40 / 60")
    ctx.check(logs == 120 and by_kind == {"ambush": 60, "safe travel": 60}, f"{logs} log records {by_kind}, expected 60 of each")
    ctx.check(audited == 120, f"SQLite has {audited} audit rows for 120 runs")
    return (
        f"120 concurrent turns in {elapsed:.1f} s ({120 / elapsed:.0f}/s, {_latency([s for _, _, s in results])}): "
        f"callers 120 ok = Neo4j 120 turns / 120 log records = SQLite 120 audit rows"
    )


@scenario(
    id="gd.load.three-doors",
    category="Load / Neo4j and SQLite in step",
    description="One hero is changed through all three run paths at the same time: 40 REST runs, 40 calls on the space's MCP "
    "gateway and 40 tics of the simulated event, 12 callers at once.",
    expected="120 turns and 120 log records in Neo4j; in SQLite 40 audit rows per path (webhook, mcp, simulated), 40 emissions "
    "and current_tic 40 for the session; hp and gold equal to what the outcomes add up to.",
    tool=TOOL,
    order=510,
)
def three_doors(ctx):
    w = quest.world(ctx)
    hero = quest.hero_name(ctx, "Doors")
    quest.spawn(ctx, w, hero)
    quest.encounter_event(ctx, w, hero)
    session = quest.new_session(ctx, w)
    clients = _pool(ctx, 12)
    sequence = w.sequences["apply outcome"]
    ctx.step(
        f"12 threads, interleaved: 40 x POST .../sequences/<apply outcome>/run (damage 1), 40 x tools/call <apply outcome> on "
        f"/api/spaces/{w.space_id}/mcp/ (loot 1), 40 x POST /api/events/{w.event_id}/sessions/{session}/tic"
    )

    def job(index: int):
        client = clients[index % 12]
        door = ("rest", "mcp", "tic")[index % 3]
        try:
            if door == "rest":
                body = client.run_sequence(w.space_id, sequence, {"hero": hero, "damage": 1, "loot": 0, "outcome_label": "rest"})
                return door, body.get("status") == "inactive", ""
            if door == "mcp":
                out = client.mcp_call(w.space_id, sequence, {"hero": hero, "damage": "0", "loot": "1", "outcome_label": "mcp"})
                return door, not out["is_error"], str(out.get("message") or "")[:200]
            response = client.post(f"/api/events/{w.event_id}/sessions/{session}/tic", timeout=120)
            if response.status_code != 200:
                return door, False, f"{response.status_code} {response.text[:200]}"
            emission = response.json()["emissions"][-1]
            return door, emission.get("run_status") == "inactive", str(emission["outcome"]["label"])
        except Exception as err:  # noqa: BLE001 - counted as a failed call
            return door, False, repr(err)[:200]

    started = time.monotonic()
    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(job, range(120)))
    elapsed = time.monotonic() - started
    ok = {door: sum(1 for d, good, _ in results if d == door and good) for door in ("rest", "mcp", "tic")}
    bad = [f"{d}: {note}" for d, good, note in results if not good]

    db = quest.catalog(ctx)
    emissions = db.scalar("SELECT count(*) FROM simulation_emissions WHERE session_id = ?", session)
    tics = db.scalar("SELECT count(DISTINCT tic) FROM simulation_emissions WHERE session_id = ?", session)
    current_tic = db.scalar("SELECT current_tic FROM simulation_sessions WHERE id = ?", session)
    ambushes = db.scalar(
        "SELECT count(*) FROM simulation_emissions WHERE session_id = ? AND json_extract(outcome_json, '$.label') = 'ambush'", session
    )
    audit = {trigger: db.audit_runs(sequence, hero, trigger=trigger) for trigger in ("webhook", "mcp", "simulated")}
    state = quest.hero_state(ctx, w, hero)
    logs = quest.log_count(ctx, w, hero)
    ctx.step(
        f"counts: callers ok {ok}; Neo4j turns {state['turns']}, hp {state['hp']}, gold {state['gold']}, log records {logs}; "
        f"SQLite audit {audit}, emissions {emissions} over {tics} distinct tics, current_tic {current_tic}, {ambushes} ambush outcomes"
    )
    ctx.check(ok == {"rest": 40, "mcp": 40, "tic": 40}, f"calls that did not succeed: {bad[:3]}")
    ctx.check(state["turns"] == 120 and logs == 120, f"Neo4j: {state['turns']} turns, {logs} log records, expected 120 each")
    ctx.check(audit == {"webhook": 40, "mcp": 40, "simulated": 40}, f"SQLite audit rows per path: {audit}")
    ctx.check(emissions == 40 and tics == 40 and current_tic == 40,
              f"SQLite session: {emissions} emissions, {tics} distinct tics, current_tic {current_tic}; expected 40 each")
    expected_hp = quest.START_HP - 40 - quest.AMBUSH_DAMAGE * ambushes
    expected_gold = 40 + quest.SAFE_LOOT * (40 - ambushes)
    ctx.check(state["hp"] == expected_hp and state["gold"] == expected_gold,
              f"hp {state['hp']} / gold {state['gold']}, the outcomes add up to {expected_hp} / {expected_gold}")
    return (
        f"120 mixed calls in {elapsed:.1f} s ({120 / elapsed:.0f}/s): Neo4j 120 turns / 120 log records; SQLite 40+40+40 audit rows, "
        f"40 emissions, tic 40; hp {state['hp']} and gold {state['gold']} match the {ambushes} ambushes drawn"
    )


@scenario(
    id="gd.load.paced-loops",
    category="Load / Neo4j and SQLite in step",
    description=f"Six heroes each start the paced loop at the same moment ({quest.PACED_PASSES} turns, {quest.PACED_DELAY_SECONDS} s "
    "apart, so each run parks between passes), then every caller polls its own run until it finishes.",
    expected="All six heroes end with 3 turns in Neo4j, and all six callers can read their own run's result from the catalog.",
    tool=TOOL,
    order=520,
    defect={
        "key": "runtime:concurrent-wait-results-purged",
        "severity": "P1",
        "component": "runtime",
        "title": "Concurrent runs of a sequence with a WAIT lose their results: status polling returns 404 'state not found'",
        "area": "Run state",
        "leverage": 4,
    },
)
def paced_loops(ctx):
    w = quest.world(ctx)
    heroes = [quest.hero_name(ctx, f"Paced{n}") for n in range(6)]
    for name in heroes:
        quest.spawn(ctx, w, name)
    clients = _pool(ctx, 6)
    sequence = w.sequences["paced turns"]
    ctx.step(f"6 threads: POST .../sequences/<paced turns>/run with one hero each, then GET /api/sequence/status?state_id= every 0.4 s")

    def play(index: int):
        client, name = clients[index], heroes[index]
        body = client.run_sequence(w.space_id, sequence, {"hero": name})
        state_id, seen = str(body.get("state_id")), [str(body.get("status"))]
        deadline = time.monotonic() + 30
        while seen[-1] not in ("inactive", "error") and time.monotonic() < deadline:
            time.sleep(0.4)
            polled = client.sequence_status(state_id)
            if polled.status_code != 200:
                return name, state_id, seen, f"{polled.status_code} {polled.text[:120]}"
            status = str(polled.json().get("status"))
            if status != seen[-1]:
                seen.append(status)
        return name, state_id, seen, "" if seen[-1] == "inactive" else "did not finish in 30 s"

    started = time.monotonic()
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(play, range(6)))
    elapsed = time.monotonic() - started
    time.sleep(quest.PACED_PASSES * quest.PACED_DELAY_SECONDS + 2)  # let every parked run finish before counting
    turns = {name: quest.hero_state(ctx, w, name)["turns"] for name in heroes}
    db = quest.catalog(ctx)
    audited = sum(db.audit_runs(sequence, name) for name in heroes)
    kept = sum(1 for _, state_id, _, _ in results if db.scalar("SELECT count(*) FROM state WHERE id = ?", state_id))
    for name, state_id, seen, problem in results:
        ctx.step(f"{name}: state {state_id} statuses {seen}{' -> ' + problem if problem else ''}; Neo4j turns {turns[name]}")
    lost = [(name, problem) for name, _, _, problem in results if problem]
    wrong = {name: n for name, n in turns.items() if n != quest.PACED_PASSES}
    ctx.step(f"counts: Neo4j heroes with 3 turns {6 - len(wrong)}/6; SQLite audit rows {audited}, run states still stored {kept}/6")
    ctx.check(not wrong, f"Neo4j: heroes without exactly {quest.PACED_PASSES} turns: {wrong}")
    ctx.check(
        not lost,
        f"{len(lost)} of 6 callers could not read their run's result ({lost[0][1] if lost else ''}); all 6 heroes did get their "
        f"3 turns in Neo4j, but SQLite kept {kept} of the 6 run states and {audited} audit row(s)",
    )
    return f"6 paced loops finished in {elapsed:.1f} s; 6/6 heroes at 3 turns; 6/6 results readable; {audited} audit rows"
