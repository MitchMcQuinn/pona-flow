#!/usr/bin/env python3
"""
Scenario runner: one command runs the harness end to end and updates the ledger.

    qa-harness/run.sh                               # smoke + regressions, persona "harness"
    qa-harness/run.sh --persona agency-owner        # smoke + regressions + scenarios/agency-owner
    qa-harness/run.sh --suite smoke                 # one suite
    qa-harness/run.sh --only 'smoke.fuzz.*'         # scenarios by id glob
    qa-harness/run.sh --list                        # what would run

Each invocation is one ``test_runs`` row. Every scenario becomes a ``scenarios`` row, a
failing scenario with a ``defect=`` spec files or re-observes its defect, and
``QA_REPORT.md`` is regenerated at the end.

Exit code: 0 when nothing failed unexpectedly (a failure linked to a logged defect is a
known failure), 1 otherwise. ``--strict`` makes every failure count.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(HARNESS_DIR))
sys.path.insert(0, str(HARNESS_DIR / "tools"))

import track  # noqa: E402
from qalib import config  # noqa: E402
from qalib.client import PonaClient  # noqa: E402

# ``qalib.scenario`` the module (the package also exports the ``scenario`` decorator under that name).
framework = importlib.import_module("qalib.scenario")

DEFAULT_SUITES = ("smoke", "regressions")
COLORS = {"PASS": "\033[32m", "FAIL": "\033[31m", "ERROR": "\033[35m", "SKIP": "\033[33m", "BLOCKED": "\033[31m"}


def paint(result: str) -> str:
    if not sys.stdout.isatty():
        return result
    return f"{COLORS.get(result, '')}{result}\033[0m"


def available_suites() -> list[str]:
    return sorted(
        path.name
        for path in config.SCENARIOS_DIR.iterdir()
        if path.is_dir() and not path.name.startswith((".", "_"))
    )


def load_suites(suites: list[str]) -> list[framework.Scenario]:
    framework.REGISTRY.clear()
    for suite in suites:
        directory = config.SCENARIOS_DIR / suite
        if not directory.is_dir():
            raise SystemExit(f"unknown suite {suite!r}: no directory {directory.relative_to(config.REPO_ROOT)}")
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            framework.set_loading(suite, str(path.relative_to(config.REPO_ROOT)))
            module_name = f"qa_scenarios_{suite.replace('-', '_')}_{path.stem}"
            spec = importlib.util.spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise SystemExit(f"cannot import {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
    order = {suite: index for index, suite in enumerate(suites)}
    indexed = list(enumerate(framework.REGISTRY))
    indexed.sort(key=lambda item: (order[item[1].suite], item[1].order, item[0]))
    return [item[1] for item in indexed]


def ensure_stack() -> None:
    """Make sure Neo4j, the API and the UI dev server answer; start them if they do not."""

    def healthy() -> tuple[bool, str]:
        probe = PonaClient()
        try:
            response = probe.healthz(deep=True)
            if response.status_code != 200:
                return False, f"/healthz?deep=1 answered {response.status_code}: {response.text[:200]}"
        except Exception as err:
            return False, f"API unreachable: {err!r}"
        finally:
            probe.close()
        try:
            import httpx

            ui = httpx.get(config.UI_BASE + "/", timeout=5)
            if ui.status_code != 200:
                return False, f"UI answered {ui.status_code}"
        except Exception as err:
            return False, f"UI unreachable: {err!r}"
        return True, "ok"

    ok, reason = healthy()
    if ok:
        return
    print(f"stack not ready ({reason}); starting it with tools/stack.sh up")
    subprocess.run([str(HARNESS_DIR / "tools" / "stack.sh"), "up"], check=False)
    ok, reason = healthy()
    if not ok:
        raise SystemExit(f"the local stack is not healthy: {reason}")


def run_one(session: framework.Session, spec: framework.Scenario) -> tuple[str, str, int]:
    """Execute one scenario and log it. Returns (result, actual, duration_ms)."""
    ctx = framework.Context(session, spec)
    ledger = session.ledger
    started = time.monotonic()
    result, actual, stack = "PASS", "", ""
    try:
        outcome = spec.func(ctx)
        actual = str(outcome) if outcome not in (None, "") else "as expected"
    except framework.Skip as skip:
        result, actual = "SKIP", f"skipped: {skip}"
    except framework.ScenarioFailure as failure:
        result, actual = "FAIL", str(failure)
        stack = failure.detail  # the product's own output; a harness traceback would be noise
    except Exception as err:  # harness or environment problem, not a verdict on the product
        result, actual = "ERROR", f"{type(err).__name__}: {err}"
        stack = framework.format_exception(err)
    finally:
        ctx.close()
    duration_ms = int((time.monotonic() - started) * 1000)

    if result in ("FAIL", "ERROR"):
        ctx.write_artifact(
            "trace.txt",
            track.sanitize(
                f"{spec.id}: {result}\n{actual}\n\n{ctx.repro_text()}\n\n--- detail ---\n{stack}\n"
            ),
        )
        ctx.keep_artifacts = True

    defect_id = ctx.defect_id
    if spec.defect:
        key = spec.defect["key"]
        if result == "FAIL":
            defect_id = ctx.log_defect(
                spec.defect["severity"],
                spec.defect["component"],
                spec.defect["title"],
                hypothesis=spec.defect.get("hypothesis", ""),
                key=key,
                stack_trace=f"{actual}\n\n{stack}".strip(),
                fix=spec.defect.get("fix", ""),
                leverage=int(spec.defect.get("leverage", 3)),
                area=spec.defect.get("area", ""),
            )
        elif result == "PASS":
            existing = ledger.find_defect_by_key(key)
            if existing is not None and existing["status"] not in track.CLOSED_STATUSES:
                defect_id = existing["defect_id"]
                if existing["status"] == "fixed":
                    ledger.update_defect(
                        session.persona,
                        defect_id,
                        status="verified",
                        note=f"regression scenario {spec.id} passed in {session.run_id}",
                        run_id=session.run_id,
                    )
                else:
                    ledger.update_defect(
                        session.persona,
                        defect_id,
                        note=f"not reproduced: scenario {spec.id} passed in {session.run_id}",
                        run_id=session.run_id,
                    )

    if session.keep_artifacts:
        ctx.keep_artifacts = True
    if not ctx.keep_artifacts:
        shutil.rmtree(ctx.artifacts_dir, ignore_errors=True)
        ctx.evidence = []
        for parent in (ctx.artifacts_dir.parent, ctx.artifacts_dir.parent.parent):
            try:
                parent.rmdir()  # only succeeds when the run left nothing behind
            except OSError:
                break

    ledger.log_scenario(
        session.run_id,
        spec.id,
        spec.category,
        spec.description,
        spec.expected,
        actual,
        result,
        tool=spec.tool,
        duration_ms=duration_ms,
        evidence="\n".join(ctx.evidence),
        defect_id=defect_id,
    )
    return result, actual, duration_ms


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pona Flow QA scenario runner")
    parser.add_argument("--persona", default=os.environ.get("QA_PERSONA") or "harness")
    parser.add_argument(
        "--suite",
        action="append",
        default=[],
        help="suite directory under qa-harness/scenarios (repeatable), or 'all'. "
        "Default: smoke, regressions and the persona's own suite.",
    )
    parser.add_argument("--only", action="append", default=[], help="scenario id glob (repeatable)")
    parser.add_argument("--tag", action="append", default=[], help="only scenarios carrying this tag")
    parser.add_argument("--list", action="store_true", help="list the selected scenarios and exit")
    parser.add_argument("--strict", action="store_true", help="exit 1 on any failure, known defect or not")
    parser.add_argument("--headed", action="store_true", help="show the browser (needs a display)")
    parser.add_argument(
        "--keep-artifacts",
        action="store_true",
        help="keep screenshots of passing scenarios too (failures always keep theirs)",
    )
    parser.add_argument("--notes", default="")
    args = parser.parse_args(argv)
    track.mask_output()

    persona = track.normalize_persona(args.persona)
    suites = list(args.suite)
    if "all" in suites:
        # Smoke first: its onboarding scenario needs to be the first thing a fresh instance sees.
        every = available_suites()
        suites = [s for s in DEFAULT_SUITES if s in every] + [s for s in every if s not in DEFAULT_SUITES]
    if not suites:
        suites = [s for s in DEFAULT_SUITES if (config.SCENARIOS_DIR / s).is_dir()]
        if persona not in suites and (config.SCENARIOS_DIR / persona).is_dir():
            suites.append(persona)

    scenarios = load_suites(suites)
    if args.only:
        scenarios = [s for s in scenarios if any(fnmatch.fnmatch(s.id, pattern) for pattern in args.only)]
    if args.tag:
        scenarios = [s for s in scenarios if set(args.tag) & set(s.tags)]

    if args.list:
        for spec in scenarios:
            flag = f"  [defect: {spec.defect['key']}]" if spec.defect else ""
            print(f"{spec.suite:<14} {spec.id:<44} {spec.category:<26} {spec.tool}{flag}")
        print(f"{len(scenarios)} scenario(s) in suites: {', '.join(suites)}")
        return 0
    if not scenarios:
        raise SystemExit("no scenarios selected")

    ensure_stack()

    ledger = track.Ledger()
    run_id = ledger.start_run(persona, suite=",".join(suites), notes=args.notes)
    session = framework.Session(
        persona=persona, run_id=run_id, ledger=ledger, headed=args.headed, keep_artifacts=args.keep_artifacts
    )
    print(f"run {run_id}  persona={persona}  suites={','.join(suites)}  scenarios={len(scenarios)}")

    tally = {result: 0 for result in track.RESULTS}
    unexpected: list[str] = []
    status = "ABORTED"
    try:
        for spec in scenarios:
            result, actual, duration_ms = run_one(session, spec)
            tally[result] += 1
            known = ""
            if result in ("FAIL", "ERROR", "BLOCKED"):
                row = ledger.conn.execute(
                    "SELECT defect_id FROM scenarios WHERE run_id = ? AND scenario_id = ?", (run_id, spec.id)
                ).fetchone()
                if result == "FAIL" and row and row["defect_id"]:
                    known = f" [{row['defect_id']}]"
                if not known or args.strict:
                    unexpected.append(spec.id)
            line = f"  {paint(result):<5} {spec.id}  ({duration_ms} ms){known}"
            if result != "PASS":
                line += f"\n        {track.sanitize(actual)[:400]}"
            print(line, flush=True)
        status = ledger.end_run(run_id)
    except KeyboardInterrupt:
        ledger.end_run(run_id, status="ABORTED", notes="interrupted")
        raise
    finally:
        session.close()
        # Backstop for evidence a scenario wrote without ctx.write_artifact().
        swept = track.scrub_tree(config.ARTIFACTS_DIR / persona / run_id)
        for path in swept["binary"]:
            print(f"warning: {path} is binary and contains a secret value; delete it before syncing")
        report = ledger.write_report()
        ledger.close()

    print(
        f"\n{status}: {tally['PASS']} pass, {tally['FAIL'] + tally['BLOCKED']} fail, "
        f"{tally['ERROR']} error, {tally['SKIP']} skip"
    )
    if unexpected:
        print("unexpected failures: " + ", ".join(unexpected))
    print(f"report: {track._display(report)}")
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
