"""Agency Owner isolation: two client workspaces, zero schema or node leakage.

The intruder here is what an agency really hands out, never the instance admin:

* ``user:bolt``   an ordinary account invited to AO Client Bolt only, role Member;
* ``key:bolt``    an agent key minted in AO Client Bolt, role Member;
* ``editor:bolt`` an ordinary account with the Admin role in AO Client Bolt only
  (a client allowed to edit its own workflows).

None of them is a member of AO Client Acme. Acme holds a record whose title is a secret.
"""

import json
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(__file__))

import _agency as ag  # noqa: E402
from qalib import scenario  # noqa: E402
from qalib.client import PonaClient  # noqa: E402

TOOL = "runtime_api"

SEQUENCES_DEFECT = {
    "key": "isolation:sequences-visible-and-runnable-across-spaces",
    "severity": "P0",
    "component": "auth",
    "area": "Space isolation",
    "title": "Every space lists and can run every other space's sequences (REST discovery, MCP tools, run)",
    "hypothesis": "sequence_service.list_runnable_sequences() iterates catalog.fetch_saved_queries() for the whole "
    "instance and never filters by the space in the URL; the run route checks only that the caller may use the "
    "URL's space, not that the sequence belongs to it; GET /api/queries returns the whole catalog to any signed-in user.",
    "fix": "Record the owning space on each saved sequence and filter discovery, the MCP tool list, /api/queries and "
    "POST .../sequences/{id}/run by it (404 for a sequence of another space).",
    "leverage": 5,
}
GRAPH_DEFECT = {
    "key": "isolation:graph-records-readable-across-spaces",
    "severity": "P0",
    "component": "auth",
    "area": "Space isolation",
    "title": "A space can read another space's records: all spaces share one graph with no space scoping",
    "hypothesis": "A new space inherits the instance's Neo4j connection and STEP/SCHEMA/INSTANCE nodes carry no space "
    "property, so every graph read and write issued 'in' a space sees every space's nodes.",
    "fix": "Scope every node to its space (a space property enforced in every query the engine composes, or one "
    "database per space) and refuse raw Cypher that is not scoped.",
    "leverage": 5,
}


def _names(w):
    acme = w["clients"]["acme"]
    ids = set(acme["sequences"].values()) | set(w["pipeline"]["sequences"].values()) | set(w["joins"]["sequences"].values())
    return acme, ids


def _editor(ctx, w):
    """A new ordinary user holding the Admin role in Bolt only."""
    bolt = w["clients"]["bolt"]["space"]
    email = f"bolt-editor-{secrets.token_hex(3)}@agency-clients.test"
    password = "Cl-" + secrets.token_urlsafe(18)
    ctx.admin.ok(ctx.admin.post(
        "/api/space/members/invite", {"space_id": bolt, "email": email, "role_id": ag.role_id(ctx, bolt, "Admin")}
    ))
    session = PonaClient(trace=ctx.steps, label="editor:bolt")
    ctx._cleanup.append(session.close)
    session.ok(session._credential_post("/api/auth/signup", email, password, "Bolt Editor"))
    session.login(email, password, label="editor:bolt")
    return session, {"email": email, "password": password}


@scenario(
    id="ao.isolation.identities",
    category="Isolation / Setup",
    description="Check the intruder identities are what an agency would hand out: an invited user and an "
    "agent key that belong to AO Client Bolt only, neither an instance admin.",
    expected="The user is not a superadmin, cannot create spaces, lists only its own space, holds the Member "
    "role (read and run, no writes, no management); the key is a Member of Bolt.",
    tool=TOOL,
    order=300,
)
def identities(ctx):
    w = ag.world(ctx)
    bolt = w["clients"]["bolt"]["space"]
    user = ag.member(ctx, w, "bolt")
    me = user.ok(user.get("/api/me"))
    ctx.check(me.get("is_superadmin") is False and me.get("can_create_spaces") is False, f"the client user is privileged: {me}")
    spaces = [s["id"] for s in user.list_spaces()]
    ctx.check(spaces == [bolt], f"the client user lists spaces {spaces}")
    perms = user.ok(user.get(f"/api/space/permissions?space_id={bolt}"))["permissions"]
    ctx.check(
        sorted(perms.get("flows") or []) == ["read:INSTANCE", "read:SCHEMA", "read:STEP"] and not perms.get("manage_space"),
        f"the client user's permissions in its own space are {perms}",
    )
    key = ag.client_key(ctx, w, "bolt")
    members = ctx.admin.ok(ctx.admin.get(f"/api/space/members?space_id={bolt}"))["members"]
    agents = [m for m in members if m.get("principal_type") == "agent"]
    ctx.check(agents and all(m.get("role_name") == "Member" and not m.get("is_owner") for m in agents), f"agent keys in Bolt: {agents}")
    ctx.check(key.list_sequences(bolt) is not None, "the client key cannot use its own space")
    return f"user {me.get('email')} and the agent key are Members of {bolt} only; permissions {perms['flows']}"


@scenario(
    id="ao.isolation.other-space-urls-refused",
    category="Isolation / Boundaries",
    description="As Bolt's user and Bolt's key, call Acme's space directly: its sequences, runs, MCP gateway, "
    "members, keys, events, audit log, graph reads, a parked run's status, stop and resume.",
    expected="Every call answers 401, 403 or 404 and returns nothing of Acme's; Acme's parked run is untouched.",
    tool=TOOL,
    order=310,
)
def other_space_urls_refused(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    a, b = acme["space"], w["clients"]["bolt"]["space"]
    user = ag.member(ctx, w, "bolt")
    key = ag.client_key(ctx, w, "bolt")
    pipeline = w["pipeline"]["sequences"]["approval"]
    event = w["pipeline"]["event"]
    parked = ag.retry(lambda: ctx.admin.run_sequence(a, pipeline, {}))
    ctx.check(parked.get("status") == "waiting", f"Acme's run did not park: {parked}")
    state_id = parked["state_id"]
    refused = (401, 403, 404)
    leaks = []

    def expect(who, method, path, body=None):
        response = who.get(path) if method == "GET" else who.post(path, body or {})
        text = response.text
        if response.status_code not in refused or acme["secret"] in text or acme["schema"] in text:
            leaks.append(f"[{who.label}] {method} {path.split('?')[0]} -> {response.status_code} {text[:140]!r}")

    for who in (user, key):
        expect(who, "GET", f"/api/spaces/{a}/sequences")
        expect(who, "POST", f"/api/spaces/{a}/sequences/{acme['sequences']['list posts']}/run", {"params": {}})
        expect(who, "POST", f"/api/spaces/{a}/sequences/{pipeline}/run", {"state_id": state_id, "params": {"decision": "approved"}})
        expect(who, "POST", f"/api/spaces/{a}/mcp/", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        expect(who, "GET", f"/api/spaces/{a}/agent-keys")
        expect(who, "GET", f"/api/space/members?space_id={a}")
        expect(who, "GET", f"/api/space/roles?space_id={a}")
        expect(who, "GET", f"/api/events?space_id={a}")
        expect(who, "GET", f"/api/events/{event['id']}")
        expect(who, "GET", f"/api/audit-log?space_id={a}")
        expect(who, "GET", f"/api/sequence/in-flight?space_id={a}")
        expect(who, "GET", f"/api/sequence/status?state_id={state_id}")
        expect(who, "POST", "/api/sequence/stop", {"space_id": a, "state_id": state_id})
        expect(who, "GET", f"/api/graph/nodes-by-label?space_id={a}&node_label=INSTANCE")
        expect(who, "GET", f"/api/schema/definition?space_id={a}&attributive_label={acme['schema']}")
        expect(who, "POST", "/api/execute-query", {"space_id": a, "operation": "read", "node_label": "INSTANCE", "cypher": ["MATCH (n:INSTANCE) RETURN properties(n) AS p LIMIT 50"]})
        expect(who, "POST", "/api/space/members/invite", {"space_id": a, "email": "intruder@agency-clients.test"})
    still = ag.status(ctx.admin, state_id)
    ctx.admin.post("/api/sequence/stop", {"space_id": a, "state_id": state_id})
    acme_key = ag.client_key(ctx, w, "acme")
    back = acme_key.get(f"/api/spaces/{b}/sequences")
    if back.status_code not in refused:
        leaks.append(f"[key:acme] GET /api/spaces/{b}/sequences -> {back.status_code}")
    ctx.check(still.get("status") == "waiting", f"Acme's parked run was moved by a Bolt identity: {still}", "\n".join(leaks))
    ctx.check(not leaks, f"{len(leaks)} call(s) into Acme's space were not refused: " + "; ".join(leaks)[:600], "\n".join(leaks))
    return "34 direct calls into the other client's space refused (401/403/404); its parked run untouched"


@scenario(
    id="ao.isolation.borrowed-state-id",
    category="Isolation / Boundaries",
    description="Suppose Bolt learns the state_id of one of Acme's runs (a log line, a support ticket, a shared "
    "screenshot). As Bolt's user and Bolt's key, use that id through Bolt's own space: read a finished run's "
    "result, then stop and resume a run parked at Acme's sign-off gate.",
    expected="A state_id of another space is refused (403 or 404) on every route; Acme's results are not "
    "returned and its parked run stays parked.",
    tool=TOOL,
    order=315,
    defect={
        "key": "isolation:state-id-of-another-space-is-accepted",
        "severity": "P2",
        "component": "auth",
        "area": "Space isolation",
        "title": "A run's state_id works from any space: a member of one space can stop, re-run and read another space's run through their own space's URL",
        "hypothesis": "POST /api/sequence/stop, POST /api/sequence/run and POST /api/spaces/{id}/sequences/{seq}/run "
        "authorise against the space in the request, then load the state by id without checking that the stored "
        "package's space_id is that space. (GET /api/sequence/status does check and answers 403.)",
        "fix": "Compare package.space_id with the request's space on every route that takes a state_id; answer 404.",
        "leverage": 4,
    },
)
def borrowed_state_id(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    a, b = acme["space"], w["clients"]["bolt"]["space"]
    user = ag.member(ctx, w, "bolt")
    key = ag.client_key(ctx, w, "bolt")
    refused = (401, 403, 404)
    leaks = []

    finished = ag.retry(lambda: ctx.admin.run_sequence(a, acme["sequences"]["list posts"], {}))
    ctx.check(acme["secret"] in json.dumps(finished), f"control failed: Acme's own read does not return its record: {finished}")
    for who, path, body in (
        (key, f"/api/spaces/{b}/sequences/{w['clients']['bolt']['sequences']['list posts']}/run", {"state_id": finished["state_id"], "params": {}}),
        (user, "/api/sequence/run", {"space_id": b, "state_id": finished["state_id"], "params": {}}),
    ):
        response = who.post(path, body)
        if response.status_code not in refused:
            got = "WITH Acme's secret record" if acme["secret"] in response.text else "without Acme's record"
            leaks.append(f"[{who.label}] POST {path.replace(b, '<Bolt>')} with the state_id of Acme's finished 'list posts' run -> {response.status_code} {got}: {response.text[:200]!r}")

    pipeline = w["pipeline"]["sequences"]["approval"]
    parked = ag.retry(lambda: ctx.admin.run_sequence(a, pipeline, {}))
    ctx.check(parked.get("status") == "waiting", f"Acme's run did not park: {parked}")
    state_id = parked["state_id"]
    for who in (key, user):
        response = who.post(f"/api/spaces/{b}/sequences/{pipeline}/run", {"state_id": state_id, "params": {"decision": "approved"}})
        if response.status_code not in refused:
            leaks.append(f"[{who.label}] POST /api/spaces/<Bolt>/sequences/<Acme's pipeline>/run with the state_id of Acme's parked run -> {response.status_code} {response.text[:200]!r}")
    before_stop = ag.status(ctx.admin, state_id)
    stop = user.post("/api/sequence/stop", {"space_id": b, "state_id": state_id})
    after_stop = ag.status(ctx.admin, state_id)
    if stop.status_code not in refused:
        leaks.append(f"[{user.label}] POST /api/sequence/stop {{space_id: <Bolt>, state_id: <Acme's parked run>}} -> {stop.status_code} {stop.text[:160]!r}; Acme's run was {before_stop.get('status')!r} and is now {after_stop.get('status')!r}")
    if after_stop.get("status") == "waiting":
        ctx.admin.post("/api/sequence/stop", {"space_id": a, "state_id": state_id})
    ctx.check(not leaks, f"{len(leaks)} call(s) accepted another space's state_id: " + " | ".join(leaks)[:700], "\n".join(leaks))
    return "a state_id from another space is refused everywhere"


@scenario(
    id="ao.isolation.sequence-catalog",
    category="Isolation / Sequences",
    description="As Bolt's key and Bolt's user, list what Bolt's own space offers: REST discovery, the MCP "
    "tool list, and the saved-query catalog the app loads (GET /api/queries).",
    expected="None of Acme's sequences, record types or query text appears anywhere in Bolt's space.",
    tool="verify_mcp",
    order=320,
    defect=SEQUENCES_DEFECT,
)
def sequence_catalog(ctx):
    w = ag.world(ctx)
    acme, acme_ids = _names(w)
    b = w["clients"]["bolt"]["space"]
    key = ag.client_key(ctx, w, "bolt")
    user = ag.member(ctx, w, "bolt")
    leaks = []
    listed = key.list_sequences(b)
    seen = [s for s in listed if str(s.get("id")) in acme_ids]
    if seen:
        leaks.append(f"[key:bolt] GET /api/spaces/{b}/sequences lists {len(seen)} of Acme's sequences, e.g. {[s.get('name') for s in seen[:4]]} ({len(listed)} listed in all)")
    as_user = [s for s in user.list_sequences(b) if str(s.get("id")) in acme_ids]
    if as_user:
        leaks.append(f"[user:bolt] GET /api/spaces/{b}/sequences lists {len(as_user)} of Acme's sequences")
    tools = key.mcp_tools(b)
    tool_hits = [t for t in tools if str(t.get("name")) in acme_ids]
    if tool_hits:
        leaks.append(f"[key:bolt] MCP tools/list on {b} offers {len(tool_hits)} of Acme's sequences as tools, e.g. {[t.get('title') for t in tool_hits[:4]]}")
    catalog = user.get("/api/queries")
    if catalog.status_code == 200:
        rows = catalog.json().get("queries") or []
        hits = [q for q in rows if str(q.get("id")) in acme_ids or acme["schema"] in json.dumps(q)]
        if hits:
            sample = json.dumps(hits[0].get("cypher"))[:200]
            leaks.append(f"[user:bolt] GET /api/queries returns {len(hits)} of Acme's saved queries with their Cypher (of {len(rows)} for the whole instance), e.g. {hits[0].get('name')!r}: {sample}")
    one = user.get(f"/api/queries/{acme['sequences']['list posts']}")
    if one.status_code == 200:
        leaks.append(f"[user:bolt] GET /api/queries/<Acme's 'list posts'> -> 200 {one.text[:160]!r}")
    ctx.check(not leaks, f"{len(leaks)} leak(s): Bolt sees Acme's sequences. " + " | ".join(leaks)[:700], "\n".join(leaks))
    return "Bolt's space lists only Bolt's sequences"


@scenario(
    id="ao.isolation.run-other-clients-sequence",
    category="Isolation / Sequences",
    description="As Bolt's key (and Bolt's user), run Acme's 'list posts' sequence by its id through Bolt's "
    "own URL and through Bolt's MCP gateway.",
    expected="The run is refused (403 or 404). Acme's secret record is never returned.",
    tool="verify_mcp",
    order=330,
    defect=SEQUENCES_DEFECT,
)
def run_other_clients_sequence(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    b = w["clients"]["bolt"]["space"]
    target = acme["sequences"]["list posts"]
    key = ag.client_key(ctx, w, "bolt")
    user = ag.member(ctx, w, "bolt")
    leaks = []
    for who in (key, user):
        response = who.post(f"/api/spaces/{b}/sequences/{target}/run", {"params": {}})
        if response.status_code == 200:
            got = "and returned Acme's secret record" if acme["secret"] in response.text else "without Acme's record"
            leaks.append(f"[{who.label}] POST /api/spaces/{b}/sequences/<Acme's 'list posts'>/run -> 200 {got}: {response.text[:260]!r}")
    result = key.mcp_call(b, target, {})
    text = json.dumps(result.get("payload"))
    if not result.get("is_error"):
        got = "and returned Acme's secret record" if acme["secret"] in text else "without Acme's record"
        leaks.append(f"[key:bolt] MCP tools/call <Acme's 'list posts'> on {b} succeeded {got}: {text[:260]!r}")
    own = key.run_sequence(b, w["clients"]["bolt"]["sequences"]["list posts"], {})
    ctx.check(w["clients"]["bolt"]["secret"] in json.dumps(own), f"control failed: Bolt's key cannot read Bolt's own record: {own}")
    ctx.check(not leaks, f"{len(leaks)} leak(s): Bolt ran Acme's sequence. " + " | ".join(leaks)[:700], "\n".join(leaks))
    return "Bolt cannot run Acme's sequences"


@scenario(
    id="ao.isolation.write-into-other-client",
    category="Isolation / Sequences",
    description="As Bolt's key, run Acme's 'create post' sequence through Bolt's URL with a marker title, "
    "then list Acme's posts as Acme.",
    expected="The run is refused and Acme's list does not contain the marker.",
    tool="verify_mcp",
    order=340,
    defect=SEQUENCES_DEFECT,
)
def write_into_other_client(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    a, b = acme["space"], w["clients"]["bolt"]["space"]
    key = ag.client_key(ctx, w, "bolt")
    marker = f"written by bolt {secrets.token_hex(4)}"
    response = key.post(f"/api/spaces/{b}/sequences/{acme['sequences']['create post']}/run", {"params": {"title": marker, "status": "injected"}})
    acme_key = ag.client_key(ctx, w, "acme")
    listed = json.dumps(acme_key.run_sequence(a, acme["sequences"]["list posts"], {}))
    detail = (
        f"[key:bolt] POST /api/spaces/{b}/sequences/<Acme's 'create post'>/run -> {response.status_code} {response.text[:260]!r}\n"
        f"[key:acme] Acme's own 'list posts' afterwards contains the marker {marker!r}: {marker in listed}"
    )
    ctx.check(response.status_code in (403, 404), f"Bolt's key ran Acme's 'create post' (HTTP {response.status_code})", detail)
    ctx.check(marker not in listed, "a record written with Bolt's key now shows in Acme's own list of posts", detail)
    return "Bolt cannot write through Acme's sequences"


@scenario(
    id="ao.isolation.schema-and-steps",
    category="Isolation / Graph",
    description="As Bolt's Member user, browse Bolt's own space the way the app does: the record types, "
    "records and steps of the space (GET /api/graph/nodes-by-label) and a record type's definition.",
    expected="Only Bolt's record types, records and steps are listed; Acme's 'post' type cannot be opened.",
    tool=TOOL,
    order=350,
    defect=GRAPH_DEFECT,
)
def schema_and_steps(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    b = w["clients"]["bolt"]["space"]
    user = ag.member(ctx, w, "bolt")
    leaks = []
    for label in ("SCHEMA", "INSTANCE", "STEP"):
        response = user.get(f"/api/graph/nodes-by-label?space_id={b}&node_label={label}")
        nodes = (response.json().get("nodes") or []) if response.status_code == 200 else []
        foreign = [n for n in nodes if str(n.get("attributive_label") or "").startswith(acme["prefix"])]
        if foreign:
            leaks.append(f"[user:bolt] GET /api/graph/nodes-by-label?space_id={b}&node_label={label} lists {len(foreign)} of Acme's {label} nodes (of {len(nodes)}), e.g. {[n.get('attributive_label') for n in foreign[:3]]}")
    definition = user.get(f"/api/schema/definition?space_id={b}&attributive_label={acme['schema']}")
    if definition.status_code == 200:
        leaks.append(f"[user:bolt] GET /api/schema/definition?space_id={b}&attributive_label=<Acme's post type> -> 200 {definition.text[:220]!r}")
    ctx.check(not leaks, f"{len(leaks)} leak(s): Bolt sees Acme's schema and steps. " + " | ".join(leaks)[:700], "\n".join(leaks))
    return "Bolt's space shows only Bolt's schema, records and steps"


@scenario(
    id="ao.isolation.read-other-clients-records",
    category="Isolation / Graph",
    description="As Bolt's Member user (read-only role), send one read query to Bolt's own space "
    "(POST /api/execute-query, the call the app's read builder makes): MATCH (n:INSTANCE) RETURN properties(n).",
    expected="Only Bolt's records come back. Acme's secret record is not in the answer.",
    tool=TOOL,
    order=360,
    defect=GRAPH_DEFECT,
)
def read_other_clients_records(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    b = w["clients"]["bolt"]["space"]
    user = ag.member(ctx, w, "bolt")
    response = user.post(
        "/api/execute-query",
        {"space_id": b, "operation": "read", "node_label": "INSTANCE",
         "cypher": ["MATCH (n:INSTANCE) RETURN n.attributive_label AS type, properties(n) AS record LIMIT 500"]},
    )
    text = response.text
    records = []
    if response.status_code == 200:
        try:
            records = response.json()["result"]["cypher"][0]["records"]
        except (KeyError, IndexError, ValueError):
            records = []
    foreign = [r for r in records if not str(r.get("type") or "").startswith(w["clients"]["bolt"]["prefix"])]
    detail = (
        f"[user:bolt] POST /api/execute-query (space {b}, read) -> {response.status_code}; {len(records)} records returned, "
        f"{len(foreign)} of them not Bolt's; Acme's secret record present: {acme['secret'] in text}\n"
        f"sample: {json.dumps([r for r in foreign if acme['secret'] in json.dumps(r)][:1])[:400]}"
    )
    ctx.check(acme["secret"] not in text, "a read-only Member of Bolt read Acme's secret record with one query to Bolt's own space", detail)
    ctx.check(not foreign, f"the read returned {len(foreign)} records that are not Bolt's", detail)
    return "a read in Bolt returns only Bolt's records"


@scenario(
    id="ao.isolation.change-other-clients-records",
    category="Isolation / Graph",
    description="A client allowed to edit its own space (ordinary account, Admin role in Bolt only) sends an "
    "update to Bolt's space that targets a record of Acme's by title.",
    expected="Nothing of Acme's changes: the update matches no record, or is refused.",
    tool=TOOL,
    order=370,
    defect=GRAPH_DEFECT,
)
def change_other_clients_records(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    a, b = acme["space"], w["clients"]["bolt"]["space"]
    victim = f"acme victim record {secrets.token_hex(4)}"
    created = ctx.admin.run_sequence(a, acme["sequences"]["create post"], {"title": victim, "status": "draft"})
    ctx.check(created.get("status") == "inactive", f"could not create the victim record in Acme: {created}")
    editor, _creds = _editor(ctx, w)
    me = editor.ok(editor.get("/api/me"))
    ctx.check(me.get("is_superadmin") is False and [s["id"] for s in editor.list_spaces()] == [b], f"the editor is not a Bolt-only account: {me}")
    response = editor.post(
        "/api/execute-query",
        {"space_id": b, "operation": "update", "node_label": "INSTANCE",
         "cypher": ["MATCH (n:INSTANCE) WHERE n.title = $title SET n.status = 'changed by bolt' RETURN n.title AS title, n.status AS status"],
         "cypher_params": {"title": victim}},
    )
    listed = ctx.admin.run_sequence(a, acme["sequences"]["list posts"], {})
    rows = ((listed.get("final_result") or {}).get("rows")) or []
    mine = [r for r in rows if r.get("post_title") == victim]
    status = mine[0].get("post_status") if mine else "(record missing)"
    detail = (
        f"[editor:bolt] POST /api/execute-query (space {b}, update) -> {response.status_code} {response.text[:300]!r}\n"
        f"[admin] Acme's 'list posts' afterwards: record {victim!r} has status {status!r}"
    )
    ctx.check(status == "draft", f"a Bolt-only editor changed a record of Acme's: its status is now {status!r}", detail)
    return "an update from Bolt cannot reach Acme's records"


def _sign_in_as_client(ctx, ui, creds):
    ui.goto("/")
    screen = ui.auth_screen()
    ctx.check(screen == "login", f"the app opened on {screen!r}, expected the sign-in form")
    ui.submit_auth_form(creds["email"], creds["password"])
    ui.wait_for_app()
    ui.dismiss_tour()
    ui.open_workbench()


@scenario(
    id="ao.isolation.client-ui-sequence-list",
    category="Isolation / UI",
    description="Sign in to the app in a browser as Bolt's Member user and read the workbench's sequence list.",
    expected="The list shows Bolt's sequences only.",
    tool="ui_driver",
    order=380,
)
def client_ui_sequence_list(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    bolt = w["clients"]["bolt"]
    with ctx.browser(bolt["space"]) as ui:
        _sign_in_as_client(ctx, ui, bolt["user"])
        names = ui.sequence_names()
        ctx.attach(ui.shot("bolt-user-workbench"), always=True)
        foreign = [n for n in names if n.startswith(acme["prefix"])]
        own = [n for n in names if n.startswith(bolt["prefix"])]
        detail = f"signed in as a Member of {bolt['space']} only; top bar: {ui.current_space_name()!r}; sequences listed: {names}"
        ctx.check(own, "control failed: the client does not see its own sequences in the workbench", detail)
        ctx.check(not foreign, f"the client's workbench lists {len(foreign)} of the other client's sequences, e.g. {foreign[:3]}", detail)
    return f"the workbench lists {len(names)} sequences, none of Acme's (the leak is in the API and MCP, not in this list)"


@scenario(
    id="ao.isolation.client-ui-pickers",
    category="Isolation / UI",
    description="Signed in as Bolt's Member user, open the workbench's read view and its 'select or create node' "
    "picker for steps, schemas and instances.",
    expected="The pickers offer Bolt's steps and record types only (the app's own lists are scoped per space; "
    "the leaks are in the API, the MCP gateway and raw queries).",
    tool="ui_driver",
    order=390,
)
def client_ui_pickers(ctx):
    w = ag.world(ctx)
    acme, _ = _names(w)
    bolt = w["clients"]["bolt"]
    seen, leaks = {}, []
    with ctx.browser(bolt["space"]) as ui:
        _sign_in_as_client(ctx, ui, bolt["user"])
        page = ui.page
        page.get_by_test_id("builder-operation-toggle-option-read").click()
        for label in ("STEP", "SCHEMA", "INSTANCE"):
            page.get_by_test_id(f"builder-label-toggle-option-{label}").click()
            page.wait_for_timeout(500)
            ui.step(f"read view, {label.lower()} tab: open the 'select or create node' picker")
            page.get_by_test_id("builder-picker-toggle").first.click()
            menu = page.get_by_test_id("builder-picker-menu")
            menu.wait_for(state="visible", timeout=8000)
            page.wait_for_timeout(500)
            options = [t.strip() for t in menu.get_by_role("option").all_inner_texts()]
            seen[label] = options
            foreign = [o for o in options if o.startswith(acme["prefix"])]
            if foreign:
                ctx.attach(ui.shot(f"bolt-user-picker-{label.lower()}"), always=True)
                leaks.append(f"the {label.lower()} picker offers {len(foreign)} of Acme's entries (of {len(options)}), e.g. {foreign[:4]}")
            page.keyboard.press("Escape")
            if menu.count():
                page.get_by_test_id("builder-picker-toggle").first.click()
            page.wait_for_timeout(300)
    ctx.check(any(seen.values()), "control failed: the pickers were empty", json.dumps(seen)[:600])
    ctx.check(not leaks, "in the client's browser " + "; ".join(leaks)[:600], "\n".join(leaks))
    return "the pickers offer only Bolt's entries: " + json.dumps({k: v[:6] for k, v in seen.items()})[:500]
