"""Harness self-tests: the ledger rebuilds identically from the journals, and never stores a secret value."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from qalib import config, scenario

TRACK = config.HARNESS_DIR / "track.py"


def _track(data_dir: str, *args: str, env: dict | None = None) -> str:
    env = {**os.environ, **(env or {}), "QA_LEDGER_DIR": data_dir}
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


# Made-up secrets for the self-test, registered the way the environment registers real
# ones. The provider is a short word that also occurs inside the model name and in prose.
FAKE_SECRETS = {
    "QA_FAKE_PROVIDER": "zorbix",
    "QA_FAKE_MODEL": "zorbix/embed-9",
    "QA_FAKE_TOKEN": "Zk1 tok_0123456789abcdefXYZ\n",
}


def _leaks(text: str) -> list[str]:
    lowered = text.lower()
    return [name for name, value in FAKE_SECRETS.items() if value.strip().lower() in lowered or "tok_0123456789" in lowered]


@scenario(
    id="smoke.ledger.secret-masking",
    category="Harness",
    description="In a scratch directory, with three made-up secrets registered in "
    "CLOUD_AGENT_INJECTED_SECRET_NAMES: log a defect whose title, steps and stack trace contain "
    "their values in mixed case; plant an unmasked journal row and artifact; run the secret "
    "check and the scrub.",
    expected="Journal, ledger and report hold [VARIABLE_NAME] placeholders and no value; the "
    "check exits 3 naming each file and variable without printing a value; after the scrub the "
    "check is clean and the rebuilt ledger still holds the defect.",
    tool="track",
    order=910,
)
def ledger_secret_masking(ctx):
    scratch = tempfile.mkdtemp(prefix="qa-ledger-secrets-")
    names = ",".join(filter(None, [os.environ.get("CLOUD_AGENT_INJECTED_SECRET_NAMES", ""), *FAKE_SECRETS]))
    env = {**FAKE_SECRETS, "CLOUD_AGENT_INJECTED_SECRET_NAMES": names}
    root = Path(scratch)
    try:
        ctx.step("log a defect whose text contains the made-up provider, model and token")
        run_id = _track(scratch, "run", "start", "--persona", "alpha", "--suite", "selftest", env=env).split()[-1]
        _track(scratch, "defect", "log", "--persona", "alpha", "--severity", "P2", "--component", "ui",
               "--title", "Zorbix chat fails", "--repro", "1. ask the ZORBIX model zorbix/embed-9\n2. read the error",
               "--stack", "401 from api.zorbix.test with Zk1 tok_0123456789abcdefXYZ", "--key", "zorbix:auth",
               "--run-id", run_id, env=env)
        _track(scratch, "defect", "log", "--persona", "alpha", "--severity", "P2", "--component", "ui",
               "--title", "Zorbix chat fails", "--repro", "1. again", "--key", "zorbix:auth", "--run-id", run_id, env=env)
        journal = (root / "journal" / "alpha.jsonl").read_text(encoding="utf-8")
        report = (root / "QA_REPORT.md").read_text(encoding="utf-8")
        database = (root / "qa_ledger.db").read_bytes().decode("utf-8", "replace")
        for label, text in (("journal", journal), ("report", report), ("ledger", database)):
            ctx.check(not _leaks(text), f"the {label} contains the value of {_leaks(text)}")
        ctx.check("[QA_FAKE_PROVIDER] chat fails" in report, "the title should read '[QA_FAKE_PROVIDER] chat fails'")
        ctx.check("[QA_FAKE_MODEL]" in journal and "[QA_FAKE_TOKEN]" in journal, "the model or token placeholder is missing")
        ctx.check(journal.count('"event": "defect"') == 1, "logging the same masked key twice should re-observe, not duplicate")

        ctx.step("plant an unmasked journal row and an unmasked artifact, as an older harness would have written them")
        with open(root / "journal" / "alpha.jsonl", "a", encoding="utf-8") as handle:
            handle.write('{"v": 1, "ts": "2099-01-01T00:00:00.000000Z", "persona": "alpha", "event": "run_end", '
                         f'"run_id": "{run_id}", "status": "FAIL", "notes": "provider Zorbix answered 500"}}\n')
        evidence = root / "artifacts" / "alpha" / "run" / "zorbix-reply.txt"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("HTTP 500 from zorbix/embed-9\n", encoding="utf-8")

        ctx.step("run track.py secrets check, then secrets scrub --persona alpha, then the check again")
        run_env = {**os.environ, **env, "QA_LEDGER_DIR": scratch}
        check = subprocess.run([sys.executable, str(TRACK), "secrets", "check"], env=run_env, capture_output=True, text=True)
        said = check.stdout + check.stderr
        ctx.check(check.returncode == 3, f"the check should exit 3 on planted values, it exited {check.returncode}")
        ctx.check("alpha.jsonl" in said and "QA_FAKE_PROVIDER" in said and "QA_FAKE_MODEL" in said,
                  "the check should name the journal and the variables")
        ctx.check(not _leaks(said), "the check printed a secret value")
        _track(scratch, "secrets", "scrub", "--persona", "alpha", env=env)
        _track(scratch, "secrets", "check", env=env)
        renamed = root / "artifacts" / "alpha" / "run" / "[QA_FAKE_PROVIDER]-reply.txt"
        ctx.check(renamed.is_file() and not evidence.exists(), "the artifact should be renamed with the placeholder")
        ctx.check(not _leaks(renamed.read_text(encoding="utf-8")), "the artifact still contains a value")
        _track(scratch, "rebuild", env=env)
        report = (root / "QA_REPORT.md").read_text(encoding="utf-8")
        ctx.check(not _leaks(report) and "[QA_FAKE_PROVIDER] chat fails" in report, "the rebuilt report is wrong")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return "values masked in journal, ledger and report; check names files without values; scrub cleans older rows"
