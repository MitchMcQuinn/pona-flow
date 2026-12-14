"""The first-time designer's journey through the UI, scripted.

``gd.journey.first-loop-ui`` walks the shortest path found by hand to a working count
loop, using only controls the workbench shows, and records what the screen said at each
point. The two scenarios after it judge what was recorded: what a designer is told when a
loop cannot run, and what they are shown when it has run. The last one asks the in-app
chat to build the quest engine.

Machine time is not a person's time: the hand-driven first run took 609 s from the account
form to the first finished loop (see the journey artifacts of the manual run).
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _quest as quest  # noqa: E402
from qalib import Skip, config, scenario  # noqa: E402

TOOL = "ui_driver (headless Chrome)"
PASSES = 5
TRAIL = "turn." * PASSES


class _Hand:
    """Counts what a designer has to do: every click, typed field and menu choice."""

    def __init__(self, ui):
        self.ui, self.page, self.actions = ui, ui.page, 0

    def _did(self, text: str) -> None:
        self.actions += 1
        self.ui.step(text)

    def click(self, selector: str, what: str, force: bool = False) -> None:
        self.page.locator(selector).first.click(force=force)
        self._did(f"click {what} ({selector})")

    def fill(self, selector: str, value: str, what: str) -> None:
        self.page.locator(selector).first.fill(value)
        self._did(f"type {value!r} into {what} ({selector})")

    def choose(self, selector: str, label: str, what: str) -> None:
        self.page.locator(selector).first.select_option(label=label)
        self._did(f"choose {label!r} for {what} ({selector})")

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)
        self._did(f"press {key}")

    def wait(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)


def _pick_step(hand: _Hand, step: str) -> None:
    hand.click("button:has-text('select or create node')", "the node picker")
    hand.wait(700)
    hand.click(f"[data-testid=builder-picker-menu] >> text={step}", f"'{step}' in the picker menu")
    hand.wait(1200)


def _visible(ui) -> str:
    text = ui.text()
    start = text.find("sequences")
    return text[start:] if start >= 0 else text


@scenario(
    id="gd.journey.first-loop-ui",
    category="Designer journey / Workbench",
    description="Build the smallest working loop by hand in the workbench: one operation step ('is the hero alive?', appending "
    "'turn.' to a log), a 'for (fixed count)' sequence of 5 passes that starts on it, a self-transition drawn with 'link dots', "
    "then press run.",
    expected="The run request the workbench sends comes back finished with 5 passes and log = 'turn.turn.turn.turn.turn.'.",
    tool=TOOL,
    tags=("ui",),
    order=200,
)
def first_loop_ui(ctx):
    w = quest.world(ctx)
    suffix = ctx.run_id[-4:]
    step, sequence = f"turn_{suffix}", f"five turns {suffix}"
    seen: dict = {"step": step, "sequence": sequence, "compose": [], "run": []}
    ctx.shared["gd_journey"] = seen
    sent = 0

    def on_response(response) -> None:
        for key in ("compose", "run"):
            if response.url.split("?")[0].endswith(f"/api/sequence/{key}") and response.request.method == "POST":
                try:
                    seen[key].append({"status": response.status, "body": response.text()[:6000]})
                except Exception as err:  # noqa: BLE001 - the page moved on before the body was read
                    seen[key].append({"status": response.status, "body": f"(unreadable: {err})"})

    with ctx.browser(w.space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_workbench()
        ui.page.on("response", on_response)
        hand = _Hand(ui)
        started = time.monotonic()

        # 1. the step
        hand.click("[data-testid=nav-workbench]", "workbench")
        hand.wait(1200)
        hand.click("[data-testid=builder-operation-toggle-option-create]", "'create'")
        hand.click("[data-testid=builder-label-toggle-option-STEP]", "'STEP'")
        hand.wait(800)
        hand.click("[data-testid=builder-picker-toggle]", "the node picker")
        hand.click("text=+ add new node", "'+ add new node'")
        hand.fill("[data-testid=inline-create-name]", step, "the new node's name")
        hand.press("Enter")
        hand.wait(1200)
        hand.click("[data-testid=builder-step-type-option-operation]", "step type 'operation'")
        hand.wait(800)
        hand.fill("[data-testid=builder-operation-name]", f"alive_{suffix}", "evaluation name")
        hand.fill("[data-testid=builder-operation-x-0-0]", "$hp", "condition X")
        hand.choose("[data-testid=builder-operation-operator-0-0]", "greater than", "the operator")
        hand.fill("[data-testid=builder-operation-y-0-0]", "0", "condition Y")
        hand.click("[data-testid=builder-operation-add-assignment]", "'+ assignment'")
        hand.choose("[data-testid=builder-operation-when-0]", "ALWAYS", "assignment 'when'")
        hand.choose("[data-testid=builder-operation-collision-0]", "append", "assignment 'collision'")
        hand.fill("[data-testid=builder-operation-key-0]", "log", "assignment key")
        hand.fill("[data-testid=builder-operation-value-0]", "turn.", "assignment value")
        hand.click("[data-testid=builder-create-operation-btn]", "the create button")
        hand.wait(1500)
        hand.click("[data-testid=modal-confirm-btn]", "confirm")
        hand.wait(3000)
        ctx.attach(config.REPO_ROOT / ui.shot("step-created"), always=True)
        step_done = time.monotonic() - started
        steps_to_step = hand.actions

        # 2. the loop
        hand.click("[data-testid=nav-add-sequence]", "'+' next to sequences")
        hand.wait(1000)
        hand.fill("[data-testid=builder-sequence-name]", sequence, "sequence name")
        hand.click("button:has-text('DAG (no looping)')", "the loop type menu")
        hand.click("button:has-text('for (fixed count)')", "'for (fixed count)'")
        hand.fill("input[placeholder='how many passes']", str(PASSES), "iterations")
        _pick_step(hand, step)
        hand.click("[data-testid=builder-create-sequence-btn]", "create sequence")
        hand.wait(3500)
        hand.click(f"[data-testid=nav-sequence-item]:has-text('{sequence}')", f"the sequence '{sequence}' in the list")
        hand.wait(2500)
        run_button = ui.testid("topbar-run-btn").first
        seen["before_link"] = {
            "run_enabled": bool(run_button.count() and run_button.is_enabled()),
            "compose": seen["compose"][-1] if seen["compose"] else None,
            "screen": _visible(ui)[:1500],
            "shot": ui.shot("loop-without-cycle"),
            "steps": list(ctx.steps),
        }
        ctx.attach(config.REPO_ROOT / seen["before_link"]["shot"], always=True)

        # 3. the cycle: a transition from the step back to itself
        hand.click("[data-testid=nav-workbench]", "workbench")
        hand.wait(1000)
        hand.click("[data-testid=builder-operation-toggle-option-create]", "'create'")
        hand.click("[data-testid=builder-label-toggle-option-STEP]", "'STEP'")
        hand.wait(600)
        _pick_step(hand, step)
        hand.click("[data-testid=match-connect-toggle]", "'link dots'")
        hand.wait(600)
        dots = ui.page.locator(".matchGraphCanvas circle[data-port]")
        ctx.check(dots.count() == 1, f"expected one step dot on the canvas to link, found {dots.count()}")
        for _ in range(2):  # the same dot as start and as end
            hand.click(".matchGraphCanvas circle[data-port]", "the step's dot on the canvas", force=True)
            hand.wait(900)
        hand.click("button:has-text('done linking')", "'done linking'")
        hand.click("[data-testid=builder-run-btn]", "the builder's run button (saves the link)")
        hand.wait(3000)
        ctx.attach(config.REPO_ROOT / ui.shot("self-link-saved"), always=True)

        # 4. run it
        hand.click(f"[data-testid=nav-sequence-item]:has-text('{sequence}')", f"the sequence '{sequence}' in the list")
        hand.wait(2500)
        ctx.check(ui.testid("topbar-run-btn").first.is_enabled(), "the run button is still disabled after the self-transition was saved",
                  detail=json.dumps(seen["compose"][-1:], indent=1))
        sent = len(seen["run"])
        hand.click("[data-testid=topbar-run-btn]", "run sequence")
        deadline = time.monotonic() + 30
        while len(seen["run"]) == sent and time.monotonic() < deadline:
            hand.wait(200)
        elapsed = time.monotonic() - started
        hand.wait(1500)
        seen["after_run"] = {"screen": _visible(ui)[:2500], "shot": ui.shot("loop-run"), "steps": list(ctx.steps)}
        ctx.attach(config.REPO_ROOT / seen["after_run"]["shot"], always=True)
        seen["actions"], seen["seconds"] = hand.actions, elapsed

    ctx.check(len(seen["run"]) > sent, "pressing run sent no POST /api/sequence/run within 30 s")
    answer = seen["run"][-1]
    body = json.loads(answer["body"]) if answer["status"] == 200 else {}
    seen["run_body"] = body
    log = (body.get("resolved") or {}).get("log")
    ctx.check(answer["status"] == 200 and body.get("status") == "inactive",
              f"the run answered HTTP {answer['status']} status {body.get('status')!r}: {answer['body'][:300]}")
    ctx.check(quest.passes(body) == PASSES and log == TRAIL, f"{quest.passes(body)} passes, log = {log!r}; expected {PASSES} and {TRAIL!r}")
    ctx.write_artifact("journey.json", json.dumps({k: v for k, v in seen.items() if k != "run"}, indent=1, default=str))
    return (
        f"{seen['actions']} clicks, fields and menu choices ({steps_to_step} for the step alone); the script needed {elapsed:.0f} s "
        f"({step_done:.0f} s to the step) with no reading or thinking; the loop made {PASSES} passes, log = {log!r}"
    )


def _recorded(ctx, key: str) -> dict:
    seen = ctx.shared.get("gd_journey") or {}
    if key not in seen:
        raise Skip("gd.journey.first-loop-ui did not get this far in this run, so there is nothing to judge")
    for line in seen[key]["steps"]:
        ctx.steps.append(line)
    ctx.attach(config.REPO_ROOT / seen[key]["shot"])
    return seen


@scenario(
    id="gd.journey.loop-needs-cycle-message",
    category="Designer journey / Workbench",
    description="A 'for (fixed count)' sequence is created on a step that has no transition back to itself, exactly as the "
    "create-a-sequence form allows, and opened. (Judged on the screen recorded by gd.journey.first-loop-ui.)",
    expected="The form refuses the sequence, or the screen says why it cannot run: a looping sequence needs a cycle in its steps.",
    tool=TOOL,
    tags=("ui",),
    order=210,
    defect={
        "key": "ui:loop-without-cycle-compose-error-not-shown",
        "severity": "P2",
        "component": "ui",
        "title": "A count loop saved without a cycle cannot run, and the workbench only greys out Run: the reason "
        "(HTTP 500 from /api/sequence/compose) is never shown",
        "area": "Workbench / Loops",
        "leverage": 4,
    },
)
def loop_needs_cycle_message(ctx):
    seen = _recorded(ctx, "before_link")
    before = seen["before_link"]
    compose = before["compose"] or {"status": None, "body": ""}
    told = re.search(r"cycle|loop back|transition", before["screen"], re.I)
    ctx.step(f"the workbench's POST /api/sequence/compose answered {compose['status']}: {compose['body'][:300]}")
    ctx.step(f"run button enabled: {before['run_enabled']}; the words cycle / loop back / transition on screen: {bool(told)}")
    ctx.check(
        before["run_enabled"] or told,
        f"the sequence was saved, Run is disabled and nothing on screen says why. The reason exists only in the network log: "
        f"HTTP {compose['status']} {compose['body'][:240]}",
        detail=f"screen text after opening the sequence:\n{before['screen']}",
    )
    return "the screen explained what the loop needs"


@scenario(
    id="gd.journey.loop-result-visible",
    category="Designer journey / Workbench",
    description="The 5-pass loop has just run from the workbench. (Judged on the screen recorded by gd.journey.first-loop-ui.)",
    expected="The designer can see what the run did: the number of passes, or the values it produced (log = 'turn.' five times, "
    "the alive flag).",
    tool=TOOL,
    tags=("ui",),
    order=220,
    defect={
        "key": "ui:run-result-hides-run-state",
        "severity": "P2",
        "component": "ui",
        "title": "After a run the workbench shows 'SUCCESS / No response body returned': the passes made and the values "
        "the steps set are not shown anywhere",
        "area": "Workbench / Run result",
        "leverage": 4,
    },
)
def loop_result_visible(ctx):
    seen = _recorded(ctx, "after_run")
    full = seen["after_run"]["screen"]
    screen = full[max(full.rfind("\nresult\n"), 0):]  # the result panel, not the list of sequence names
    body = seen.get("run_body") or {}
    resolved = body.get("resolved") or {}
    shown = TRAIL in screen or re.search(r"\b5\s*(passes|iterations|turns)\b", screen, re.I)
    ctx.step(f"the run's response held resolved = {json.dumps(resolved)[:300]} over {quest.passes(body)} passes")
    ctx.check(
        shown,
        f"the response held {quest.passes(body)} passes and log = {resolved.get('log')!r}, but the screen shows none of it: "
        f"{' / '.join(line for line in screen.splitlines() if line.strip())[:260]!r}",
        detail=f"screen text after the run:\n{screen}",
    )
    return "the run's passes or values are on screen"


CHAT_REQUEST = (
    "Build me a small quest engine in this space. A hero record with name, hp 100 and gold 0. A sequence 'quest turn' that "
    "rolls a random number: 30% of the time the hero is ambushed and loses 25 hp, otherwise finds 10 gold. Then a sequence "
    "that repeats the turn 5 times. Use your best judgement for anything else and build it now, without asking me more questions."
)
CHAT_ANSWER = (
    "Yes to everything. Use your defaults for every open point: names as you proposed, numbers as I gave them, and a fixed "
    "count of 5. Do not ask anything else. Build it now."
)


# Visible buttons whose label starts with a verb that would turn the proposal into real records.
APPLY_CONTROLS = """() => [...document.querySelectorAll('button')]
  .filter((b) => b.offsetParent && !b.disabled)
  .map((b) => (b.innerText || '').trim())
  .filter((t) => t.length < 40 && !t.includes('\\n') && /^(apply|approve|accept|confirm|build|create|publish|save)\\b/i.test(t))"""


@scenario(
    id="gd.journey.chat-builds-engine",
    category="Designer journey / Chat",
    description="Ask the in-app chat to build the quest engine (hero, a turn with a 30% ambush, a 5-turn loop), answer whatever "
    "it asks with 'yes, use your defaults, build it now', for up to 3 turns.",
    expected="Within 3 turns the chat has built something: the space has at least one new sequence, or the chat offers a "
    "control to apply its proposal.",
    tool=TOOL + " + chat model",
    tags=("ui", "llm", "slow"),
    order=230,
    defect={
        "key": "ui:chat-repeats-blocking-question-never-builds",
        "severity": "P2",
        "component": "ui",
        "title": "Asked to build a looping quest engine, the chat keeps re-asking the same blocking questions after "
        "they are answered and never builds anything",
        "area": "Chat",
        "leverage": 5,
    },
)
def chat_builds_engine(ctx):
    if not any(key.startswith("PONA_FLOW_CHAT_") and value for key, value in os.environ.items()):
        raise Skip("no PONA_FLOW_CHAT_* settings in the environment, so the chat has no model to call")
    w = quest.world(ctx)
    before = {str(s.get("id")) for s in ctx.admin.list_sequences(w.space_id)}
    turns: list[tuple[float, str]] = []
    apply_control = False
    with ctx.browser(w.space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        for index, message in enumerate([CHAT_REQUEST, CHAT_ANSWER, CHAT_ANSWER]):
            started = time.monotonic()
            reply = quest.scrub(ui.send_chat(message, timeout_ms=180000))
            turns.append((time.monotonic() - started, reply))
            ctx.step(f"reply {index + 1} after {turns[-1][0]:.1f} s: {reply[:400]!r}")
            ctx.attach(config.REPO_ROOT / ui.shot(f"chat-turn-{index + 1}", full_page=True), always=True)
            labels = ui.page.evaluate(APPLY_CONTROLS)
            apply_control = bool(labels)
            if labels:
                ctx.step(f"buttons that could apply the proposal: {labels}")
            now = {str(s.get("id")) for s in ctx.admin.list_sequences(w.space_id)}
            if now - before or apply_control:
                break
    built = len({str(s.get("id")) for s in ctx.admin.list_sequences(w.space_id)} - before)
    asks = [reply.strip().splitlines()[-1][:200] for _, reply in turns if reply.strip()]
    repeated = len(asks) - len(set(asks))
    ctx.write_artifact("chat.txt", "\n\n".join(f"--- reply {n + 1} ({seconds:.1f} s)\n{reply}" for n, (seconds, reply) in enumerate(turns)))
    ctx.check(
        built or apply_control,
        f"after {len(turns)} turns ({', '.join(f'{seconds:.0f} s' for seconds, _ in turns)}) the space has {built} new sequences and "
        f"the chat offers no control to apply its draft; {repeated} of its replies repeated an earlier request word for word. "
        f"It last asked: {asks[-1]!r}",
        detail="\n\n".join(f"--- reply {n + 1} ({seconds:.1f} s)\n{reply}" for n, (seconds, reply) in enumerate(turns)),
    )
    return f"after {len(turns)} turn(s) the chat had built {built} sequence(s)" + (" and offers an apply control" if apply_control else "")
