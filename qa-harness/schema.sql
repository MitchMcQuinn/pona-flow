-- QA ledger schema (qa_ledger.db).
--
-- The database is a derived artifact: `track.py rebuild` regenerates it from the
-- append-only journals in qa-harness/journal/*.jsonl. Do not hand-edit it.

CREATE TABLE IF NOT EXISTS test_runs (
    run_id      TEXT PRIMARY KEY,
    timestamp   TEXT NOT NULL,              -- UTC ISO-8601, when the run started
    git_sha     TEXT NOT NULL,
    persona     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('RUNNING', 'PASS', 'FAIL', 'ERROR', 'ABORTED')),
    suite       TEXT NOT NULL DEFAULT '',
    ended_at    TEXT,
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS scenarios (
    run_id            TEXT NOT NULL REFERENCES test_runs(run_id),
    scenario_id       TEXT NOT NULL,
    category          TEXT NOT NULL,
    description       TEXT NOT NULL,
    expected_outcome  TEXT NOT NULL,
    actual_outcome    TEXT NOT NULL,
    pass_fail         TEXT NOT NULL CHECK (pass_fail IN ('PASS', 'FAIL', 'ERROR', 'SKIP', 'BLOCKED')),
    persona           TEXT NOT NULL,
    timestamp         TEXT NOT NULL,
    tool              TEXT NOT NULL DEFAULT '',
    duration_ms       INTEGER,
    evidence          TEXT NOT NULL DEFAULT '',  -- repo-relative artifact paths, newline separated
    defect_id         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, scenario_id)
);

CREATE TABLE IF NOT EXISTS defects (
    defect_id              TEXT PRIMARY KEY,
    severity               TEXT NOT NULL CHECK (severity IN
                               ('P0-Blocker', 'P1-Critical', 'P2-UX/Friction', 'P3-Polish')),
    component              TEXT NOT NULL CHECK (component IN
                               ('UI', 'Graph/Neo4j', 'Runtime/SQLite', 'MCP', 'Auth/Space-Isolation')),
    repro_steps            TEXT NOT NULL,
    root_cause_hypothesis  TEXT NOT NULL DEFAULT '',
    status                 TEXT NOT NULL CHECK (status IN
                               ('open', 'fix-in-progress', 'fixed', 'verified',
                                'wontfix', 'duplicate', 'cannot-reproduce')),
    title                  TEXT NOT NULL,
    area                   TEXT NOT NULL DEFAULT '',  -- free-text sub-area (Docs, Onboarding, Webhooks, ...)
    stack_trace            TEXT NOT NULL DEFAULT '',
    proposed_fix           TEXT NOT NULL DEFAULT '',
    leverage               INTEGER NOT NULL DEFAULT 3 CHECK (leverage BETWEEN 1 AND 5),
    dedupe_key             TEXT NOT NULL DEFAULT '',
    persona                TEXT NOT NULL,
    run_id                 TEXT NOT NULL DEFAULT '',
    scenario_id            TEXT NOT NULL DEFAULT '',
    git_sha                TEXT NOT NULL DEFAULT '',
    evidence               TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    occurrences            INTEGER NOT NULL DEFAULT 1,
    duplicate_of           TEXT NOT NULL DEFAULT ''   -- set when status is 'duplicate': the defect that carries it
);

CREATE TABLE IF NOT EXISTS defect_history (
    defect_id  TEXT NOT NULL REFERENCES defects(defect_id),
    timestamp  TEXT NOT NULL,
    persona    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',
    run_id     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS verdicts (
    persona         TEXT PRIMARY KEY,            -- a persona slug, or 'overall'
    timestamp       TEXT NOT NULL,
    recommendation  TEXT NOT NULL CHECK (recommendation IN ('GO', 'CONDITIONAL-GO', 'NO-GO')),
    summary         TEXT NOT NULL DEFAULT '',
    top_fixes       TEXT NOT NULL DEFAULT ''     -- newline separated, highest leverage first
);

-- Written parts of the report (severity rubric, first-workflow audit, what was not tested).
CREATE TABLE IF NOT EXISTS report_sections (
    section_id  TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,              -- Markdown
    placement   TEXT NOT NULL DEFAULT 'scorecard' CHECK (placement IN ('scorecard', 'defects')),
    position    INTEGER NOT NULL DEFAULT 100,
    timestamp   TEXT NOT NULL,
    persona     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scenarios_result ON scenarios(pass_fail);
CREATE INDEX IF NOT EXISTS idx_defects_status ON defects(status, severity);
