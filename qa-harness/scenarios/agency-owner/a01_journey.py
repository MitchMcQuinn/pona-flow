"""Agency Owner journey: the content approval pipeline, as a repeatable run.

The first-time buyer walk-through (landing page, tour, chat, building by hand) was done once
in a real browser and is recorded in the ledger as run ``buyer-journey`` with its screenshots.
These scenarios keep the outcome honest on every run: the same pipeline, built through the
authoring tools, must gate on the client's sign-off and branch on the answer, and the snags
the buyer hit that can be checked without a human stay under watch.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import _agency as ag  # noqa: E402
from qalib import scenario  # noqa: E402

TOOL = "runtime_api"


def _start(ctx, w, client=None, params=None):
    """Start the approval pipeline in Acme and return the parked run."""
    acme = w["clients"]["acme"]["space"]
    runner = client or ctx.admin
    run = runner.run_sequence(acme, w["pipeline"]["sequences"]["approval"], params or {})
    ctx.check(
        run.get("status") == "waiting" and run.get("reason") == "event",
        f"the pipeline did not park at the sign-off gate: {run}",
    )
    ctx.check(run.get("event_id") == w["pipeline"]["event"]["id"], f"the run waits on another event: {run}")
    return run


def _sign_off(ctx, w, body):
    event = w["pipeline"]["event"]
    return ag.post_hook(ctx, event["token"], event["name"], body)


@scenario(
    id="ao.journey.approve",
    category="Journey / Approval pipeline",
    description="Run the content approval pipeline (draft, copy and design checks, JOIN, WAIT for the "
    "client's sign-off, decision) and sign off as the client with 'approved'.",
    expected="The run parks at the gate with status waiting/event and nothing after the gate has run; "
    "the client's POST is accepted; the run then finishes on the publish branch, once, with both checks "
    "merged before the gate.",
    tool=TOOL,
    order=10,
)
def approve(ctx):
    w = ag.world(ctx)
    run = _start(ctx, w)
    parked = ag.status(ctx.admin, run["state_id"])
    ctx.check(parked.get("status") == "waiting", f"status while parked is {parked}")
    response = _sign_off(ctx, w, {"decision": "approved", "reviewer": "client@acme.test"})
    ctx.check(response.status_code == 200 and response.json().get("status") == "accepted", f"sign-off not accepted: {response.status_code} {response.text[:200]}")
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    ctx.check(done.get("status") == "inactive", f"the run did not finish after the sign-off: {done}")
    trail = ag.trail(done)
    resolved = done.get("resolved") or {}
    ctx.check(trail.startswith("draft."), f"the draft step did not run first: {trail!r}")
    ctx.check("copy." in trail and "design." in trail, f"a check arm is missing before the merge: {trail!r}")
    ctx.check(trail.endswith("decide.publish."), f"an approved post did not end on the publish branch: {trail!r}")
    ctx.check("revise." not in trail, f"an approved post also ran the revise branch: {trail!r}")
    ctx.check(trail.count("publish.") == 1, f"publish ran {trail.count('publish.')} times: {trail!r}")
    ctx.check(resolved.get("approved") is True and resolved.get("reviewer") == "client@acme.test", f"the sign-off fields did not reach the run: {resolved}")
    return f"parked at the gate, sign-off accepted, trail {trail!r}"


@scenario(
    id="ao.journey.reject",
    category="Journey / Approval pipeline",
    description="Run the same pipeline and answer the sign-off with 'rejected'.",
    expected="The run takes the revise branch and never the publish branch.",
    tool=TOOL,
    order=20,
)
def reject(ctx):
    w = ag.world(ctx)
    run = _start(ctx, w)
    response = _sign_off(ctx, w, {"decision": "rejected", "reviewer": "client@acme.test"})
    ctx.check(response.status_code == 200, f"sign-off POST answered {response.status_code} {response.text[:200]}")
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    trail = ag.trail(done)
    ctx.check(done.get("status") == "inactive", f"the run did not finish after the rejection: {done}")
    ctx.check(trail.endswith("decide.revise."), f"a rejected post did not end on the revise branch: {trail!r}")
    ctx.check("publish." not in trail, f"a rejected post was published: {trail!r}")
    return f"rejection routed to revise, trail {trail!r}"


@scenario(
    id="ao.journey.client-key-runs-pipeline",
    category="Journey / Approval pipeline",
    description="The agency hands Acme an agent key for its own space (role Member). The client's "
    "automation starts the pipeline with that key, reads the run's status and gets the result.",
    expected="The key can list and run the sequences of its own space and follow the run; "
    "it cannot manage the space (no agent keys, no members).",
    tool=TOOL,
    order=30,
)
def client_key_runs_pipeline(ctx):
    w = ag.world(ctx)
    acme = w["clients"]["acme"]["space"]
    key = ag.client_key(ctx, w, "acme")
    listed = {str(s.get("id")) for s in key.list_sequences(acme)}
    ctx.check(w["pipeline"]["sequences"]["approval"] in listed, "the client's key does not list the approval pipeline of its own space")
    run = _start(ctx, w, client=key)
    again = key.post(f"/api/spaces/{acme}/sequences/{w['pipeline']['sequences']['approval']}/run", {"state_id": run["state_id"], "params": {}})
    ctx.check(again.status_code == 200 and again.json().get("status") == "waiting", f"the key cannot follow its own parked run: {again.status_code} {again.text[:200]}")
    _sign_off(ctx, w, {"decision": "approved"})
    done = ag.wait_until(ctx.admin, run["state_id"], ("inactive", "error"))
    ctx.check(ag.trail(done).endswith("publish."), f"the client's run did not publish: {done}")
    for path in (f"/api/spaces/{acme}/agent-keys", f"/api/space/members?space_id={acme}"):
        response = key.get(path)
        ctx.check(response.status_code in (401, 403), f"a Member key can read {path}: {response.status_code}")
    return "a Member key runs and follows the pipeline in its own space and cannot manage it"


@scenario(
    id="ao.journey.invite-default-role",
    category="Journey / Team",
    description="Invite a colleague to a client space the way the Users panel does when the role menu "
    "is left on 'default role' (POST /api/space/members/invite with no role), then sign in as them.",
    expected="The invited user gets the space's default role (Member: read and run), so they can see "
    "the space's sequences and run them.",
    tool=TOOL,
    order=40,
    defect={
        "key": "rbac:default-role-invite-grants-no-permissions",
        "severity": "P2",
        "component": "auth",
        "area": "Team / Invites",
        "title": "Inviting a user with 'default role' gives them no role: they sign in to an empty space and can run nothing",
        "hypothesis": "rbac.invite_member() stores role_id NULL when none is sent, and resolve_effective_permissions() "
        "gives a role-less member empty permissions. The role flagged is_default (Member) is never applied, "
        "although the Users panel labels the empty choice 'default role'.",
        "fix": "When no role is sent, attach the space's is_default role (or make the menu default to Member and "
        "drop the empty option).",
        "leverage": 4,
    },
)
def invite_default_role(ctx):
    import secrets

    from qalib.client import PonaClient

    w = ag.world(ctx)
    acme = w["clients"]["acme"]["space"]
    email = f"colleague-{secrets.token_hex(3)}@agency-clients.test"
    password = "Cl-" + secrets.token_urlsafe(18)
    ctx.admin.ok(ctx.admin.post("/api/space/members/invite", {"space_id": acme, "email": email, "role_id": None}))
    fresh = PonaClient(trace=ctx.steps, label="colleague")
    ctx._cleanup.append(fresh.close)
    fresh.ok(fresh._credential_post("/api/auth/signup", email, password, "Colleague"))
    fresh.login(email, password, label="colleague")
    roles = ctx.admin.ok(ctx.admin.get(f"/api/space/roles?space_id={acme}"))["roles"]
    default = next((r["name"] for r in roles if r.get("is_default")), "")
    members = ctx.admin.ok(ctx.admin.get(f"/api/space/members?space_id={acme}"))["members"]
    mine = next(m for m in members if m.get("email") == email)
    listed = fresh.list_sequences(acme)
    perms = fresh.ok(fresh.get(f"/api/space/permissions?space_id={acme}")).get("permissions")
    detail = f"member row: role_name={mine.get('role_name')!r}; effective permissions: {perms}; sequences listed: {len(listed)}; the space's default role is {default!r}"
    ctx.check(mine.get("role_name") == default and default, f"the invited user has role {mine.get('role_name')!r}, the space's default role is {default!r}", detail)
    ctx.check(listed, "the invited user sees no sequences in the space they were invited to", detail)
    return f"invited user got role {mine.get('role_name')!r} and sees {len(listed)} sequences"


@scenario(
    id="ao.journey.join-step-alone",
    category="Journey / Builder",
    description="Save a new JOIN step the way the builder does for every new step: published as a "
    "one-step sequence, then composed (POST /api/sequence/compose).",
    expected="Either the join is saved without being offered as a runnable sequence, or composing it "
    "answers 4xx with a sentence the builder can show. Never HTTP 500.",
    tool=TOOL,
    order=50,
    defect={
        "key": "ui:join-step-published-as-broken-one-step-sequence",
        "severity": "P2",
        "component": "Runtime",
        "area": "Builder / Join",
        "title": "Creating a JOIN step in the builder answers HTTP 500 behind a success toast and leaves a broken one-step sequence in the list",
        "hypothesis": "Every new step is published as a one-step sequence; compose() rejects a join with no inbound arm "
        "and the route turns that ValueError into a 500.",
        "fix": "Do not publish join (and wait) steps as sequences; map the validation error to 4xx and show it.",
        "leverage": 3,
    },
)
def join_step_alone(ctx):
    w = ag.world(ctx)
    acme = w["clients"]["acme"]["space"]
    builder = ctx.builder(acme)
    label = builder.label("lonely_join")
    builder._call(
        "create_operation", name=label, operation="create", node_label="STEP", attributive_label=label,
        add_as_sequence=True, join_step={},
    )
    listed = [s for s in ctx.admin.list_sequences(acme) if str(s.get("name")) == label]
    if not listed:
        return "a lone join step is not offered as a sequence"
    sequence_id = str(listed[0]["id"])
    response = ctx.admin.post("/api/sequence/compose", {"space_id": acme, "query_id": sequence_id})
    run = ctx.admin.post(f"/api/spaces/{acme}/sequences/{sequence_id}/run", {"params": {}})
    detail = (
        f"POST /api/sequence/compose -> {response.status_code} {response.text[:300]}\n"
        f"POST /api/spaces/{acme}/sequences/{sequence_id}/run -> {run.status_code} {run.text[:300]}"
    )
    ctx.check(response.status_code < 500, f"composing a lone join step answered HTTP {response.status_code}", detail)
    ctx.check(run.status_code < 500, f"running a lone join step answered HTTP {run.status_code}", detail)
    return f"lone join: compose {response.status_code}, run {run.status_code}"


@scenario(
    id="ao.journey.second-client-space-ui",
    category="Journey / Spaces",
    description="Signed in as the agency's admin with one space already created, look for the control "
    "the getting-started guide promises: 'Use the + or create space control in the navigation panel', "
    "and a way to pick another space.",
    expected="The app shows a control to create a second space and one to switch between spaces.",
    tool="ui_driver",
    order=60,
    defect={
        "key": "ui:no-way-to-create-or-switch-space-after-first-run",
        "severity": "P1",
        "component": "UI",
        "area": "Spaces",
        "title": "After the first space there is no control in the app to create a second space or to switch spaces",
        "hypothesis": "useSpacesLifecycle only opens the create-space dialog when the instance has no space "
        "(bootstrapCreateSpace); TopBar renders the space name as a plain span, not a picker.",
        "fix": "Add a space picker with a 'new space' entry to the top bar or navigation, as the guide describes.",
        "leverage": 5,
    },
)
def second_client_space_ui(ctx):
    import re

    w = ag.world(ctx)
    acme = w["clients"]["acme"]["space"]
    with ctx.browser(acme) as ui:
        ui.goto("/")
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_workbench()
        ctx.attach(ui.shot("spaces-controls"))
        found = ui.page.evaluate(
            """() => {
              const rx = /(create|new|add|switch|change|pick|select)[^a-z]{0,3}(a |another )?(space|workspace)/i;
              const hits = [];
              for (const el of document.querySelectorAll('button, a, select, [role=button], [role=combobox], [role=menuitem], [role=option]')) {
                const name = [el.getAttribute('aria-label'), el.getAttribute('title'), el.textContent].filter(Boolean).join(' ').trim();
                if (rx.test(name)) hits.push(name.slice(0, 80));
              }
              const picker = document.querySelector('#space-selector');
              return {hits, picker: picker ? picker.tagName.toLowerCase() : '', options: document.querySelectorAll('#space-selector option').length};
            }"""
        )
        spaces = [s["id"] for s in ctx.admin.list_spaces()]
        detail = f"spaces on the instance: {len(spaces)}; controls matching create/switch space: {found['hits']}; #space-selector is a <{found['picker']}> with {found['options']} options"
        interactive = found["picker"] in ("select", "button") or bool(found["hits"])
        ctx.check(interactive, "the app has no control to create a second space or to switch spaces", detail)
        ctx.check(re.search(r"\S", ui.current_space_name() or ""), "the top bar shows no space name")
    return detail
