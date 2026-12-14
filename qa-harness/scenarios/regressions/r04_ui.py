"""UI defects found while building the harness."""

from qalib import scenario
from qalib.fixtures import runtime_fixtures, smoke_space


@scenario(
    id="reg.ui.nav-key-warning",
    category="UI / Workbench",
    description="Open the workbench of a space that has sequences in a group and read the browser console.",
    expected="No React warnings.",
    tool="ui_driver",
    order=600,
    defect={
        "key": "ui:groupednav-missing-key-warning",
        "severity": "P3",
        "component": "ui",
        "title": "Workbench navigation logs React 'Each child in a list should have a unique key' (GroupedNav)",
        "area": "Workbench navigation",
        "hypothesis": "GroupedNav renders a list of group or item elements without a key prop. Harmless to "
        "look at, but list items can keep stale state when groups are reordered or deleted.",
        "fix": "Give the mapped elements in GroupedNav a stable key (the group title / the item id).",
        "leverage": 1,
    },
)
def nav_key_warning(ctx):
    space_id = smoke_space(ctx)
    runtime_fixtures(ctx, space_id)
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_workbench()
        ui.page.wait_for_timeout(1500)
        warnings = [e for e in ui.console_errors() if "unique \"key\" prop" in e]
        ctx.check(not warnings, f"console: {warnings[0][:240] if warnings else ''}", "\n".join(warnings))
    return "no React key warnings in the workbench"
