"""Shared setup for the Agency Owner scenarios.

An agency runs one instance and keeps one space per client. This module builds that
world once per instance and caches it in ``qa-harness/.state/agency-owner.json``:

* two client spaces, ``AO Client Acme`` and ``AO Client Bolt``;
* in each, a ``<prefix>_post`` record type with a create and a list sequence, and one
  record whose title is that client's secret;
* one ordinary user per client (invited as Member, then signed up: not an instance admin);
* in Acme, the content approval pipeline and the JOIN fixtures the adversarial checks use.

Agent keys are minted per scenario (``client_key``) so every run proves a fresh key.
Nothing here is committed: passwords and the event's inbound token live in ``.state``.
"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

import httpx

from qalib import config
from qalib.client import ApiError, PonaClient
from qalib.flows import FlowBuilder, new_prefix

STATE = "agency-owner.json"
CLIENTS = {"acme": "AO Client Acme", "bolt": "AO Client Bolt"}
ALWAYS = {"x": "1", "operator": "=", "y": "1"}


def space_id(name: str) -> str:
    return name.strip().upper().replace(" ", "_")


# ---------------------------------------------------------------------------
# Inbound event hooks. The URL token is a credential, so it never enters a trace.
# ---------------------------------------------------------------------------


def post_hook(ctx, token: str, event_name: str, body: Any = None, raw: bytes | None = None,
              content_type: str = "application/json", label: str = "client") -> httpx.Response:
    """POST to an external event's inbound URL without writing the token anywhere."""
    url = f"{config.API_BASE}/api/hooks/{token}"
    if raw is None:
        raw = json.dumps(body).encode("utf-8")
    shown = raw[:160].decode("utf-8", "replace")
    response = httpx.post(url, content=raw, headers={"Content-Type": content_type}, timeout=30)
    ctx.step(
        f"[{label}] POST /api/hooks/<inbound token of event '{event_name}'> "
        f"({content_type}) body={shown!r}{'...' if len(raw) > 160 else ''} -> {response.status_code} "
        f"{response.text[:160]}"
    )
    return response


# ---------------------------------------------------------------------------
# World
# ---------------------------------------------------------------------------


def _valid(ctx, state: dict[str, Any]) -> bool:
    """The cached world is usable only if this instance still has all of it."""
    try:
        spaces = {s["id"] for s in ctx.admin.list_spaces()}
        for client in CLIENTS:
            info = state["clients"][client]
            if info["space"] not in spaces:
                return False
            listed = {str(s.get("id")) for s in ctx.admin.list_sequences(info["space"])}
            if not set(info["sequences"].values()) <= listed:
                return False
            probe = PonaClient(label="probe")
            try:
                probe.login(info["user"]["email"], info["user"]["password"], label="probe")
            except ApiError:
                return False
            finally:
                probe.close()
        listed = {str(s.get("id")) for s in ctx.admin.list_sequences(state["clients"]["acme"]["space"])}
        return set(state["pipeline"]["sequences"].values()) <= listed
    except (KeyError, TypeError, ApiError):
        return False


def world(ctx) -> dict[str, Any]:
    """The agency's two client spaces, their users, data and pipelines (built once)."""
    if "agency_world" in ctx.shared:
        ctx.step("use the agency fixtures (two client spaces, one Member user each; see scenarios/agency-owner/_agency.py)")
        return ctx.shared["agency_world"]
    state = config.load_state(STATE)
    if state and _valid(ctx, state):
        ctx.step("use the agency fixtures (two client spaces, one Member user each; see scenarios/agency-owner/_agency.py)")
        ctx.shared["agency_world"] = state
        return state
    ctx.step("build the agency fixtures: two client spaces, a Member user for each, records and pipelines (scenarios/agency-owner/_agency.py)")
    state = _build(ctx)
    config.save_state(STATE, state)
    ctx.shared["agency_world"] = state
    return state


def _build(ctx) -> dict[str, Any]:
    tag = secrets.token_hex(3)
    state: dict[str, Any] = {"tag": tag, "clients": {}}
    for client, name in CLIENTS.items():
        sid = ctx.space(name, f"client workspace of the agency ({client})")
        builder = ctx.builder(sid, prefix=f"{client[0]}{new_prefix()[1:]}")
        post = builder.schema(
            "post",
            [
                {"key": "title", "value_type": "string", "is_required": True, "is_label": True},
                {"key": "status", "value_type": "string"},
            ],
        )
        builder.create_instance_operation(
            "create post", post, {"title": "$title", "status": "$status"},
            [{"name": "title", "is_required": True}, {"name": "status", "value": "draft"}],
        )
        builder.read_instances_operation(
            "list posts", post,
            [{"expression": f"{post}.title", "alias": "post_title"}, {"expression": f"{post}.status", "alias": "post_status"}],
        )
        secret = f"{client} confidential launch plan {tag}"
        created = ctx.admin.run_sequence(sid, builder.sequences["create post"], {"title": secret, "status": "draft"})
        if created.get("status") != "inactive":
            raise RuntimeError(f"could not seed the secret record in {sid}: {created}")
        user = _member(ctx, sid, client, tag)
        state["clients"][client] = {
            "space": sid,
            "prefix": builder.prefix,
            "schema": post,
            "sequences": dict(builder.sequences),
            "secret": secret,
            "user": user,
        }
        if client == "acme":
            state["pipeline"] = _pipeline(ctx, builder)
            state["joins"] = _joins(ctx, builder)
    return state


def _member(ctx, sid: str, client: str, tag: str) -> dict[str, str]:
    """Invite an ordinary user into one space and sign them up (not an instance admin)."""
    email = f"{client}-client-{tag}@agency-clients.test"
    password = "Cl-" + secrets.token_urlsafe(18)
    ctx.admin.ok(ctx.admin.post(
        "/api/space/members/invite", {"space_id": sid, "email": email, "role_id": role_id(ctx, sid, "Member")}
    ))
    fresh = PonaClient(trace=ctx.steps, label=f"signup:{client}")
    try:
        fresh.ok(fresh._credential_post("/api/auth/signup", email, password, f"{client.title()} Client"))
    finally:
        fresh.close()
    return {"email": email, "password": password}


def role_id(ctx, sid: str, name: str) -> str:
    roles = ctx.admin.ok(ctx.admin.get(f"/api/space/roles?space_id={sid}")).get("roles") or []
    return next(str(r["id"]) for r in roles if r.get("name") == name)


def member(ctx, state: dict[str, Any], client: str) -> PonaClient:
    """A signed-in session of the client's own user (role Member in that one space)."""
    user = state["clients"][client]["user"]
    session = PonaClient(trace=ctx.steps, label=f"user:{client}")
    session.login(user["email"], user["password"], label=f"user:{client}")
    ctx._cleanup.append(session.close)
    return session


def client_key(ctx, state: dict[str, Any], client: str, role_id: str | None = None) -> PonaClient:
    """A fresh agent key minted in the client's own space (default role Member)."""
    return ctx.agent(state["clients"][client]["space"], f"{client}-client-key", role_id)


# ---------------------------------------------------------------------------
# The approval pipeline (Acme)
# ---------------------------------------------------------------------------


def make_event(ctx, sid: str, name: str, mappings: list[tuple[str, str]], filters: list[dict[str, Any]] | None = None) -> dict[str, str]:
    """An external (inbound webhook) event. Returns its id and inbound token."""
    event_id = ctx.admin.generate_id()
    body = {
        "id": event_id,
        "space_id": sid,
        "name": name,
        "type": "external",
        "enabled": True,
        "sequences": [],
        "recovery_sequences": [],
        "external_package": {
            "filters": filters or [],
            "combinator": "AND",
            "parameters": {},
            "param_mappings": [{"source_path": s, "parameter": p} for s, p in mappings],
        },
    }
    ctx.step(f"[admin] POST /api/events/upsert: external event {name!r} in {sid} mapping {mappings}")
    response = ctx.admin.http.post("/api/events/upsert", json=body)  # not traced: the reply holds the token
    if response.status_code != 200:
        raise RuntimeError(f"could not create the event {name!r}: {response.status_code} {response.text[:200]}")
    return {"id": event_id, "token": str(response.json().get("ingest_token") or ""), "name": name}


def event_wait(builder: FlowBuilder, name: str, event_id: str) -> str:
    label = builder.label(name)
    result = builder._call(
        "create_operation", name=label, operation="create", node_label="STEP", attributive_label=label,
        add_as_sequence=False, wait_step={"mode": "event", "event_id": event_id},
    )
    return builder._remember(label, result)


def _pipeline(ctx, b: FlowBuilder) -> dict[str, Any]:
    """draft -> copy + design -> JOIN -> WAIT(client sign-off event) -> decide -> publish | revise."""
    event = make_event(ctx, b.space_id, f"{b.prefix} client sign-off", [("decision", "decision"), ("reviewer", "reviewer")])
    draft = b.mark("draft", "draft.")
    copy = b.mark("copy", "copy.")
    design = b.mark("design", "design.")
    merge = b.join("merge")
    gate = event_wait(b, "signoff_gate", event["id"])
    decide = b.decide("decide", "approved", "$decision", "=", "approved", mark="decide.")
    publish = b.mark("publish", "publish.")
    revise = b.mark("revise", "revise.")
    b.link(draft, copy)
    b.link(draft, design)
    b.link(copy, merge)
    b.link(design, merge)
    b.chain(merge, gate, decide)
    b.link(decide, publish, when=("approved", True))
    b.link(decide, revise, when=("approved", False))
    b.sequence("approval pipeline", draft, description="AI draft, copy and design checks, client sign-off gate, publish or revise")
    return {"event": event, "sequences": {"approval": b.sequences["approval pipeline"]}, "prefix": b.prefix}


def _joins(ctx, b: FlowBuilder) -> dict[str, Any]:
    """Fixtures that try to make a JOIN fire early."""
    out: dict[str, Any] = {"sequences": {}}

    # 1. One arm is slow (a 3 s WAIT), the other is immediate.
    s = b.mark("js_start", "start.")
    fast = b.mark("js_fast", "fast.")
    pause = b.wait("js_pause", 3)
    slow = b.mark("js_slow", "slow.")
    join = b.join("js_join")
    after = b.mark("js_after", "after.")
    b.link(s, fast)
    b.link(s, pause)
    b.link(pause, slow)
    b.link(fast, join)
    b.link(slow, join)
    b.link(join, after)
    out["sequences"]["slow arm"] = b.sequence("join slow arm", s)

    # 2. One arm is parked on an event that may never come.
    event = make_event(ctx, b.space_id, f"{b.prefix} design approved", [("note", "note")])
    s = b.mark("je_start", "start.")
    fast = b.mark("je_fast", "fast.")
    gate = event_wait(b, "je_gate", event["id"])
    slow = b.mark("je_gated", "gated.")
    join = b.join("je_join")
    after = b.mark("je_after", "after.")
    b.link(s, fast)
    b.link(s, gate)
    b.link(gate, slow)
    b.link(fast, join)
    b.link(slow, join)
    b.link(join, after)
    out["sequences"]["event arm"] = b.sequence("join event arm", s)
    out["event"] = event

    # 3. Only one of two conditional arms is taken.
    s = b.decide("jc_start", "rush", "$mode", "=", "rush", mark="start.")
    a = b.mark("jc_rush", "rush.")
    c = b.mark("jc_normal", "normal.")
    join = b.join("jc_join")
    after = b.mark("jc_after", "after.")
    b.link(s, a, when=("rush", True))
    b.link(s, c, when=("rush", False))
    b.link(a, join)
    b.link(c, join)
    b.link(join, after)
    out["sequences"]["conditional arms"] = b.sequence("join conditional arms", s)
    return out


# ---------------------------------------------------------------------------
# Run helpers
# ---------------------------------------------------------------------------


def retry(call):
    """Run ``call``; once more if the connection was dropped (the engine closes it after a 500)."""
    try:
        return call()
    except httpx.TransportError:
        time.sleep(0.2)
        return call()


def status(client: PonaClient, state_id: str) -> dict[str, Any]:
    response = retry(lambda: client.sequence_status(state_id))
    try:
        data = response.json()
    except ValueError:
        data = {"body": response.text[:200]}
    if not isinstance(data, dict):
        data = {"body": data}
    data["_http"] = response.status_code
    return data


def wait_until(client: PonaClient, state_id: str, wanted: tuple[str, ...], seconds: float = 20) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = status(client, state_id)
        if last.get("status") in wanted:
            return last
        time.sleep(0.4)
    return last


def trail(data: dict[str, Any]) -> str:
    return str((data.get("resolved") or {}).get("trail") or "")
