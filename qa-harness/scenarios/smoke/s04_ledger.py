"""Harness self-test: the ledger must rebuild identically from the journals alone."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from qalib import config, scenario

TRACK = config.HARNESS_DIR / "track.py"


def _track(data_dir: str, *args: str) -> str:
    env = {**os.environ, "QA_LEDGER_DIR": data_dir}
    done = subprocess.run([sys.executable, str(TRACK), *args], env=env, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError(f"track.py {' '.join(args)} exited {done.returncode}: {done.stderr[-600:]}")
    return done.stdout.strip()


@scenario(
    id="smoke.ledger.rebuild",
    category="Harness",
    description="In a scratch directory: two personas log runs, scenarios and a defect through "
    "track.py; then qa_ledger.db and QA_REPORT.md are deleted and rebuilt from the journals.",
    expected="The rebuilt database has the same rows and the rebuilt report is byte-identical, "
    "with both personas' entries and the defect in the scorecard.",
    tool="track",
    order=900,
)
def ledger_rebuild(ctx):
    scratch = tempfile.mkdtemp(prefix="qa-ledger-selftest-")
    try:
        ctx.step("log a passing run as persona alpha and a failing run with a defect as persona beta")
        run_a = _track(scratch, "run", "start", "--persona", "alpha", "--suite", "selftest").split()[-1]
        _track(scratch, "scenario", "--run-id", run_a, "--id", "a.one", "--category", "Self", "--description", "d",
               "--expected", "e", "--actual", "a", "--result", "PASS")
        _track(scratch, "run", "end", "--run-id", run_a)
        run_b = _track(scratch, "run", "start", "--persona", "beta", "--suite", "selftest").split()[-1]
        _track(scratch, "defect", "log", "--persona", "beta", "--severity", "P1", "--component", "mcp",
               "--title", "selftest defect", "--repro", "1. do the thing", "--hypothesis", "because",
               "--key", "selftest:one", "--run-id", run_b, "--scenario", "b.one")
        _track(scratch, "scenario", "--run-id", run_b, "--id", "b.one", "--category", "Self", "--description", "d",
               "--expected", "e", "--actual", "broke", "--result", "FAIL")
        _track(scratch, "run", "end", "--run-id", run_b)

        def snapshot() -> tuple[str, list]:
            report = (Path(scratch) / "QA_REPORT.md").read_text(encoding="utf-8")
            conn = sqlite3.connect(Path(scratch) / "qa_ledger.db")
            rows = []
            for table in ("test_runs", "scenarios", "defects"):
                rows.append((table, conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()))
            conn.close()
            return report, rows

        before_report, before_rows = snapshot()
        ctx.step("delete qa_ledger.db and QA_REPORT.md, then run track.py rebuild")
        (Path(scratch) / "qa_ledger.db").unlink()
        (Path(scratch) / "QA_REPORT.md").unlink()
        _track(scratch, "rebuild")
        after_report, after_rows = snapshot()

        ctx.check(sorted(p.name for p in (Path(scratch) / "journal").glob("*.jsonl")) == ["alpha.jsonl", "beta.jsonl"],
                  "each persona should have written only its own journal file")
        ctx.check(before_rows == after_rows, "the rebuilt qa_ledger.db differs from the original")
        ctx.check(before_report == after_report, "the rebuilt QA_REPORT.md differs from the original")
        ctx.check("selftest defect" in after_report and "P1-Critical" in after_report, "the defect is missing from the report")
        ctx.check("Launch Readiness Scorecard" in after_report, "the report has no Launch Readiness Scorecard")
        counts = {table: len(rows) for table, rows in after_rows}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return f"rebuilt identically from 2 journals: {counts}"
