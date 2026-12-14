"""Fixtures the suites share: the smoke space and the runtime fuzzer's sequences."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import config

if TYPE_CHECKING:  # pragma: no cover
    from .scenario import Context

SMOKE_SPACE_NAME = "QA Smoke"
SMOKE_SPACE_ID = "QA_SMOKE"


def smoke_space(ctx: "Context") -> str:
    """The space the smoke suite works in (created through the API when missing)."""
    if "smoke_space" not in ctx.shared:
        ctx.shared["smoke_space"] = ctx.space(SMOKE_SPACE_NAME, "QA harness smoke suite")
    return ctx.shared["smoke_space"]


def runtime_fixtures(ctx: "Context", space_id: str | None = None) -> Any:
    """The fuzzer's fixture sequences in ``space_id``, authored once per instance.

    The ids are remembered in ``qa-harness/.state/`` and reused while the instance still
    lists every one of them, so repeated runs do not pile up duplicate sequences.
    """
    from fuzz_runtime import Fixtures, build_fixtures  # tools/ is on sys.path in the runner

    space_id = space_id or smoke_space(ctx)
    cache_key = f"fixtures:{space_id}"
    if cache_key in ctx.shared:
        cached = ctx.shared[cache_key]
        ctx.step(
            f"use the runtime fixtures {cached.prefix}_* in {space_id} "
            "(authored by build_fixtures() in qa-harness/tools/fuzz_runtime.py)"
        )
        return cached

    state_name = f"fixtures-{space_id}.json"
    saved = config.load_state(state_name)
    if saved.get("sequences"):
        listed = {str(s.get("id")) for s in ctx.admin.list_sequences(space_id)}
        if set(saved["sequences"].values()) <= listed:
            ctx.step(
                f"use the runtime fixtures {saved['prefix']}_* in {space_id} "
                "(authored by build_fixtures() in qa-harness/tools/fuzz_runtime.py)"
            )
            ctx.shared[cache_key] = Fixtures(**saved)
            return ctx.shared[cache_key]

    ctx.step(
        f"author the runtime fixtures in {space_id} through the authoring MCP "
        "(build_fixtures() in qa-harness/tools/fuzz_runtime.py)"
    )
    fixtures = build_fixtures(ctx.builder(space_id))
    config.save_state(state_name, fixtures.to_dict())
    ctx.shared[cache_key] = fixtures
    return fixtures
