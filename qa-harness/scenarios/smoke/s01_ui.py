"""Browser smoke: landing page, first-run onboarding, chat, the graph explorer, a UI run.

These run first on purpose: on a fresh instance the admin account and the first space are
created here, in the browser, the way a new user would.
"""

import os
import re
import time

from qalib import Skip, scenario
from qalib import config
from qalib.fixtures import SMOKE_SPACE_ID, SMOKE_SPACE_NAME, runtime_fixtures, smoke_space

TOOL = "ui_driver"


def _clean(ctx, ui, where: str) -> None:
    """No server errors and no console errors on the screens just visited."""
    broken = ui.failed_api_calls(500)
    ctx.check(not broken, f"{where}: the UI received HTTP 5xx from {broken[:3]}")
    errors = [e for e in ui.console_problems() if "unique \"key\" prop" not in e]
    ctx.check(not errors, f"{where}: browser console errors: {errors[:3]}")


@scenario(
    id="smoke.ui.landing",
    category="UI / Landing",
    description="Open the app signed out and look at the first screen a visitor gets.",
    expected="A setup form on a fresh instance (a sign-in form otherwise) with email, password and a "
    "submit button; a wrong password is rejected with a visible message; no console or server errors.",
    tool=TOOL,
    order=10,
)
def landing(ctx):
    status = ctx.anonymous().auth_status()
    ctx.check(status.get("mode") == "local", f"auth mode is {status.get('mode')!r}, the harness needs local auth")
    want = "setup" if status.get("setup_required") else "login"
    with ctx.browser() as ui:
        ui.goto("/")
        screen = ui.auth_screen()
        ctx.attach(ui.shot(f"landing-{screen}"))
        ctx.check(screen == want, f"the app opened on {screen!r}, expected the {want} form")
        for selector in ("#auth-email", "#auth-password", "form.authCard button[type=submit]"):
            ctx.check(ui.page.locator(selector).count() == 1, f"the {want} form has no {selector}")
        rejected = ""
        if screen == "login":
            ui.submit_auth_form(config.ADMIN_EMAIL, "definitely-not-the-password")
            rejected = ui.auth_error()
            ctx.check(rejected, "a wrong password produced no visible error message")
            ctx.check(ui.auth_screen() == "login", "a wrong password left the sign-in screen")
        errors = [e for e in ui.console_problems()]
        ctx.check(not errors, f"console errors on the landing screen: {errors[:3]}")
        ctx.check(not ui.failed_api_calls(500), f"HTTP 5xx on the landing screen: {ui.failed_api_calls(500)[:3]}")
    return f"{screen} form shown" + (f"; wrong password rejected with {rejected!r}" if rejected else "")


@scenario(
    id="smoke.ui.onboarding",
    category="UI / Onboarding",
    description="Get from the first screen into the app: create the admin (or sign in), create the "
    "first space when asked, and click through the product tour.",
    expected="The account form is accepted, a fresh instance asks for a first space and accepts a name, "
    "the tour can be walked to its end, and the app shell is left open on that space.",
    tool=TOOL,
    order=20,
)
def onboarding(ctx):
    with ctx.browser() as ui:
        started = ui.ensure_signed_in()
        created_space = False
        if ui.create_space_modal_open(3000):
            ctx.attach(ui.shot("create-first-space"))
            ui.create_space(SMOKE_SPACE_NAME)
            created_space = True
        cards: list[str] = []
        if ui.tour_open(4000):
            ctx.attach(ui.shot("tour-first-card"))
            cards = ui.walk_tour()
            ctx.check(len(cards) >= 3, f"the tour only had {len(cards)} card(s): {cards}")
            ctx.check(not ui.testid("tour-card").count(), "the tour did not close after its last card")
        ui.page.wait_for_timeout(800)
        view = ui.view()
        ctx.attach(ui.shot("app-shell"))
        ctx.check(view in ("chat", "workbench"), f"after onboarding the app is in an unknown view: {ui.inventory()['headings']}")
        space_id = ui.current_space_id()
        ctx.check(space_id, "the top bar shows no space after onboarding")
        if created_space:
            ctx.check(space_id == SMOKE_SPACE_ID, f"created {SMOKE_SPACE_NAME!r} but the app opened {space_id!r}")
        _clean(ctx, ui, "onboarding")
    listed = [space["id"] for space in ctx.admin.list_spaces()]
    ctx.check(space_id in listed, f"the UI shows space {space_id!r} but the API lists {listed}")
    return (
        f"started on the {started} form; "
        + ("created the first space in the browser; " if created_space else "a space already existed; ")
        + (f"walked {len(cards)} tour cards; " if cards else "no tour was offered; ")
        + f"app open on {space_id} in {view} view"
    )


@scenario(
    id="smoke.ui.chat",
    category="UI / Chat",
    description="Send one message in the in-app chat.",
    expected="The assistant answers with text within two minutes and nothing errors.",
    tool=TOOL,
    order=30,
)
def chat(ctx):
    env = {**config.repo_env(), **os.environ}
    if not any(key.startswith("PONA_FLOW_CHAT_") and value for key, value in env.items()):
        raise Skip("no PONA_FLOW_CHAT_* settings in the environment, so the chat has no model to call")
    space_id = smoke_space(ctx)
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        started = time.monotonic()
        reply = ui.send_chat("Reply with one short sentence that contains the word pong.")
        seconds = time.monotonic() - started
        ctx.attach(ui.shot("chat-reply"))
        ctx.check(reply.strip(), "the assistant reply was empty")
        ctx.check(
            not re.search(r"(traceback|internal server error|unable to reach|api key)", reply, re.I),
            f"the assistant reply looks like an error: {reply[:300]!r}",
        )
        _clean(ctx, ui, "chat")
    return f"assistant replied in {seconds:.1f}s: {reply[:120]!r}"


@scenario(
    id="smoke.ui.graph",
    category="UI / Graph explorer",
    description="Open a four-step branching sequence in the workbench and read its graph.",
    expected="The graph explorer draws one node per STEP (start, check, big, small) and the three "
    "transitions between them.",
    tool=TOOL,
    order=40,
)
def graph_explorer(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    name = f"{fixtures.prefix} branch"
    wanted = {
        f"graph-node-step-{fixtures.prefix}-br-{step}" for step in ("start", "check", "big", "small")
    }
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_sequence(name)
        drawn = ui.graph_testids()
        ctx.attach(ui.shot("graph-branch-sequence"))
        nodes = {t for t in drawn if t.startswith("graph-node-")}
        rels = [t for t in drawn if t.startswith("graph-rel-")]
        ctx.check(nodes == wanted, f"graph nodes drawn: {sorted(nodes)}; expected {sorted(wanted)}")
        ctx.check(len(rels) == 3, f"{len(rels)} relationships drawn, expected 3")
        _clean(ctx, ui, "graph explorer")
    return f"4 STEP nodes and {len(rels)} transitions drawn for {name!r}"


@scenario(
    id="smoke.ui.run",
    category="UI / Run a sequence",
    description="Run a sequence with a required parameter from the workbench and answer the prompt.",
    expected="The run pauses and asks for the title, continues once it is filled in, and the record "
    "exists in Neo4j exactly once.",
    tool=TOOL,
    order=50,
)
def run_from_ui(ctx):
    space_id = smoke_space(ctx)
    fixtures = runtime_fixtures(ctx, space_id)
    name = f"{fixtures.prefix}_create ticket"
    title = f"ui ticket {ctx.run_id[-13:]}"
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_sequence(name)
        pending = ui.run_open_sequence({})
        ctx.attach(ui.shot("run-paused-for-title"))
        ctx.check(pending == ["title"], f"running without the required title paused on {pending}, expected ['title']")
        ctx.check(ui.page.locator("#param-title").count() == 1, "the prompt has no field for the title parameter")
        still = ui.run_open_sequence({"title": title})
        ctx.check(not still, f"after filling the title the run is still paused on {still}")
        ui.page.wait_for_timeout(1500)
        ctx.attach(ui.shot("run-finished"))
        _clean(ctx, ui, "running a sequence")
    ctx.step(f"count INSTANCE nodes titled {title!r} in Neo4j")
    count = ctx.graph.scalar(
        "MATCH (n:INSTANCE {attributive_label: $label, title: $title}) RETURN count(n) AS c",
        label=fixtures.ticket_schema,
        title=title,
    )
    ctx.check(count == 1, f"Neo4j holds {count} record(s) titled {title!r} after the UI run, expected 1")
    return f"prompted for title, resumed, and {title!r} is in Neo4j once"


@scenario(
    id="smoke.ui.guide",
    category="UI / Landing",
    description="Open the public guide page (/guide.html), the conversational landing shell.",
    expected="The page renders its greeting and the get-started entry without script errors. "
    "(Its chat talks to the hosted control plane, which is out of scope, so nothing is sent.)",
    tool=TOOL,
    order=60,
)
def guide_shell(ctx):
    with ctx.browser() as ui:
        ui.goto("/guide.html")
        ui.page.wait_for_timeout(1000)
        text = ui.text().lower()
        ctx.attach(ui.shot("guide"))
        ctx.check("pona" in text, f"the guide page does not mention pona: {text[:200]!r}")
        ctx.check("get started" in text, "the guide page has no get-started entry")
        ctx.check(not ui.page_errors, f"uncaught script errors on the guide page: {ui.page_errors[:3]}")
        buttons = [b["text"] for b in ui.inventory()["buttons"] if b["text"]]
    return f"guide shell rendered with actions {buttons[:6]}"
