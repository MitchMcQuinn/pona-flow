-- Catalog table: persisted EXECUTION packages (data.db).
-- package column stores JSON matching Docs/Example JSON schema/EXECUTION-package.schema.json.

CREATE TABLE IF NOT EXISTS state (
    id TEXT PRIMARY KEY NOT NULL,
    package TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(package)),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('active', 'pending', 'waiting', 'cancelled', 'inactive')),
    run_start_date TEXT,
    -- Executor resume state: remaining step queue + resolved values + visited steps.
    progress TEXT,
    -- Completion payload for the UI to poll after a background wait resume.
    result TEXT,
    -- 0 until a caller reads a finished result (status poll or a retry of its
    -- state_id). Unread finished runs are kept; read ones collapse to the latest
    -- per sequence. See catalog.purge_finished_state_packages.
    result_read INTEGER NOT NULL DEFAULT 0
);
