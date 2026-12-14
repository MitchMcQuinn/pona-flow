#!/usr/bin/env python3
"""
QA tracking ledger for Pona Flow launch QA.

Source of truth
---------------
Every logged run, scenario, defect and verdict is one JSON line appended to a
per-persona journal, ``qa-harness/journal/<persona>.jsonl``. ``qa_ledger.db`` and
``QA_REPORT.md`` are derived from the journals and can be regenerated at any time with
``track.py rebuild``. A persona only ever appends to its own journal, so three persona
runs on three forks merge without conflicts, and the binary database never has to be
merged: whoever pulls runs ``rebuild``.

Usage (standard library only, any Python 3.10+)
-----------------------------------------------
    python3 qa-harness/track.py init
    python3 qa-harness/track.py run start --persona agency-owner --suite agency-owner
    python3 qa-harness/track.py scenario --run-id RUN-... --id ao.join.early \\
        --category "State machine/JOIN" --description "..." --expected "..." \\
        --actual "..." --result FAIL
    python3 qa-harness/track.py defect log --persona agency-owner --severity P1 \\
        --component runtime --title "..." --repro "1. ...\\n2. ..." --hypothesis "..." \\
        --stack-file /tmp/trace.txt
    python3 qa-harness/track.py defect update --id DEF-agency-owner-001 --status fixed --note "..."
    python3 qa-harness/track.py run end --run-id RUN-...
    python3 qa-harness/track.py verdict --persona agency-owner --recommendation no-go --summary "..."
    python3 qa-harness/track.py rebuild      # journals -> qa_ledger.db + QA_REPORT.md
    python3 qa-harness/track.py report       # same, then print the report path
    python3 qa-harness/track.py status
    python3 qa-harness/track.py secrets check          # do journals/artifacts hold a secret value?
    python3 qa-harness/track.py secrets scrub --persona agency-owner   # mask them in place

The scenario runner (``qa-harness/run.py``) uses the ``Ledger`` class below directly.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

HARNESS_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_DIR.parent
SCHEMA_PATH = HARNESS_DIR / "schema.sql"
# QA_LEDGER_DIR redirects the journals, the database and the report (used by the
# ledger's own self-test so it never touches the real journals).
DATA_DIR = Path(os.environ.get("QA_LEDGER_DIR") or HARNESS_DIR).resolve()
JOURNAL_DIR = DATA_DIR / "journal"
DB_PATH = DATA_DIR / "qa_ledger.db"
REPORT_PATH = DATA_DIR / "QA_REPORT.md"

JOURNAL_VERSION = 1

SEVERITIES = ("P0-Blocker", "P1-Critical", "P2-UX/Friction", "P3-Polish")
COMPONENTS = ("UI", "Graph/Neo4j", "Runtime/SQLite", "MCP", "Auth/Space-Isolation")
DEFECT_STATUSES = (
    "open",
    "fix-in-progress",
    "fixed",
    "verified",
    "wontfix",
    "duplicate",
    "cannot-reproduce",
)
# A defect stops counting against launch once it is in one of these.
CLOSED_STATUSES = ("verified", "wontfix", "duplicate", "cannot-reproduce")
RESULTS = ("PASS", "FAIL", "ERROR", "SKIP", "BLOCKED")
RUN_STATUSES = ("RUNNING", "PASS", "FAIL", "ERROR", "ABORTED")
RECOMMENDATIONS = ("GO", "CONDITIONAL-GO", "NO-GO")

# The three launch personas from the QA brief. `harness` is the infrastructure smoke run.
TARGET_PERSONAS = ("agency-owner", "ai-developer", "game-designer")
PERSONA_TITLES = {
    "agency-owner": "The Agency Owner",
    "ai-developer": "The AI Developer / Context Engineer",
    "game-designer": "The Game Designer",
    "harness": "Harness (shared suites and full runs)",
}

_SEVERITY_ALIASES = {s.split("-")[0].lower(): s for s in SEVERITIES}
_COMPONENT_ALIASES = {
    "ui": "UI",
    "graph": "Graph/Neo4j",
    "neo4j": "Graph/Neo4j",
    "graph/neo4j": "Graph/Neo4j",
    "runtime": "Runtime/SQLite",
    "sqlite": "Runtime/SQLite",
    "runtime/sqlite": "Runtime/SQLite",
    "mcp": "MCP",
    "auth": "Auth/Space-Isolation",
    "isolation": "Auth/Space-Isolation",
    "space-isolation": "Auth/Space-Isolation",
    "auth/space-isolation": "Auth/Space-Isolation",
}
_PERSONA_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
# Cross-persona triage (merges, severity review, the written report sections) is logged
# under this name, in its own journal, so no persona's journal is ever edited.
TRIAGE_PERSONA = "triage"
SECTION_PLACEMENTS = ("scorecard", "defects")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def git_sha() -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        sha = out.stdout.strip()
        return sha or "unknown"
    except Exception:
        return "unknown"


def normalize_persona(raw: str | None) -> str:
    persona = (raw or os.environ.get("QA_PERSONA") or "").strip().lower().replace("_", "-")
    if not persona:
        raise SystemExit("persona is required: pass --persona or export QA_PERSONA")
    if not _PERSONA_RE.match(persona):
        raise SystemExit(f"invalid persona {raw!r}: use lowercase letters, digits and dashes")
    return persona


def normalize_severity(raw: str) -> str:
    value = (raw or "").strip()
    if value in SEVERITIES:
        return value
    alias = _SEVERITY_ALIASES.get(value.lower().split("-")[0])
    if alias:
        return alias
    raise SystemExit(f"invalid severity {raw!r}: one of {', '.join(SEVERITIES)} (or P0..P3)")


def normalize_component(raw: str) -> str:
    value = (raw or "").strip()
    if value in COMPONENTS:
        return value
    alias = _COMPONENT_ALIASES.get(value.lower())
    if alias:
        return alias
    raise SystemExit(f"invalid component {raw!r}: one of {', '.join(COMPONENTS)}")


def normalize_choice(raw: str, choices: Iterable[str], what: str) -> str:
    value = (raw or "").strip()
    for choice in choices:
        if value.lower() == choice.lower():
            return choice
    raise SystemExit(f"invalid {what} {raw!r}: one of {', '.join(choices)}")


# ---------------------------------------------------------------------------
# Secret masking
# ---------------------------------------------------------------------------
#
# The environment refuses any commit whose added lines contain the value of a secret it
# injected, compared case-insensitively and as a plain substring. Everything the harness
# writes to disk therefore goes through sanitize(), which matches the same way.

_TOKEN_RE = re.compile(r"\b(stg|pfs)_[A-Za-z0-9_\-]{6,}")
# The environment names the secrets it injected in these variables (comma separated).
_SECRET_NAMES_VAR_RE = re.compile(r"^CLOUD_AGENT_\w*SECRET_NAMES$")
# On a machine without that list, fall back to variables whose name says "credential".
_SENSITIVE_ENV_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL)", re.I)
_NOT_A_SECRET_RE = re.compile(r"(_NAMES$|^GIT_CONFIG_)")
MIN_LISTED_SECRET = 4  # the commit hook skips shorter values, so masking them buys nothing
MIN_GUESSED_SECRET = 8
MIN_SECRET_PIECE = 16  # a "scheme token,token" value is also masked token by token
SECRETS_FOUND_EXIT = 3


class SecretMask:
    """One spelling of one secret value, and the placeholder that replaces it."""

    __slots__ = ("name", "placeholder", "pattern", "length")

    def __init__(self, name: str, form: str) -> None:
        self.name = name
        self.placeholder = f"[{name}]"
        self.length = len(form)
        # A multi-line value matches whatever line endings the text uses.
        self.pattern = re.compile(
            r"(?:\r\n|\r|\n)".join(re.escape(line) for line in form.split("\n")), re.IGNORECASE
        )


_MASK_CACHE: tuple[Any, list[SecretMask], re.Pattern[str] | None, list[str]] | None = None


def _secret_candidates() -> dict[str, int]:
    """Environment variable name -> shortest value of it that is masked."""
    found: dict[str, int] = {}
    for var, raw in os.environ.items():
        if _SECRET_NAMES_VAR_RE.match(var):
            for name in raw.split(","):
                if name.strip():
                    found[name.strip()] = MIN_LISTED_SECRET
    for var in os.environ:
        if var not in found and _SENSITIVE_ENV_RE.search(var) and not _NOT_A_SECRET_RE.search(var):
            found[var] = MIN_GUESSED_SECRET
    return found


def secret_masks() -> list[SecretMask]:
    """Masks for every secret in the environment, longest spelling first."""
    global _MASK_CACHE
    signature = tuple(sorted((name, least, os.environ.get(name, "")) for name, least in _secret_candidates().items()))
    if _MASK_CACHE is not None and _MASK_CACHE[0] == signature:
        return _MASK_CACHE[1]

    owners: dict[str, tuple[str, str]] = {}  # lowercased spelling -> (variable name, spelling)
    covered: list[str] = []
    for name, least, raw in signature:  # sorted by name: a value shared by several names takes the first
        value = raw.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if len(raw) < least or len(value) < least:
            continue
        covered.append(name)
        forms = {value}
        if len(value.strip()) >= least:
            forms.add(value.strip())
        forms.update(piece for piece in re.split(r"[\s,]+", value) if len(piece) >= MIN_SECRET_PIECE)
        for form in list(forms):  # the same value as it looks inside JSON text
            forms.add(json.dumps(form)[1:-1])
            forms.add(json.dumps(form, ensure_ascii=False)[1:-1])
        for form in sorted(forms):
            owners.setdefault(form.lower(), (name, form))

    masks = [SecretMask(name, form) for name, form in owners.values()]
    masks.sort(key=lambda mask: (-mask.length, mask.name))
    for mask in masks:
        # A placeholder must not itself contain a secret value (a value such as "chat"
        # would otherwise survive inside "[PONA_FLOW_CHAT_PROVIDER]").
        for candidate in (mask.placeholder, "[REDACTED]", "[***]"):
            mask.placeholder = candidate
            if not any(other.pattern.search(candidate) for other in masks):
                break
    combined = re.compile("|".join(mask.pattern.pattern for mask in masks), re.IGNORECASE) if masks else None
    _MASK_CACHE = (signature, masks, combined, covered)
    return masks


def masked_secret_names() -> list[str]:
    """Every variable whose value is masked. Two that hold the same value share one placeholder."""
    secret_masks()
    return list(_MASK_CACHE[3]) if _MASK_CACHE is not None else []


def sanitize(text: Any) -> str:
    """Mask credentials before anything is written to a journal, the ledger, the report or an artifact.

    The value of every secret the environment injected (the names come from the
    ``CLOUD_AGENT_*_SECRET_NAMES`` variables) is replaced by ``[NAME_OF_THE_VARIABLE]``,
    in any letter case and also inside a longer word, because that is how the commit-time
    secret scan matches. Naming the variable keeps the evidence readable: the reader sees
    which configured value stood there. Product session tokens (``pfs_``) and agent keys
    (``stg_``) are reduced to their prefix.
    """
    out = "" if text is None else str(text)
    masks = secret_masks()
    if masks and _MASK_CACHE is not None and _MASK_CACHE[2] is not None and _MASK_CACHE[2].search(out):
        for _ in range(3):  # a replacement can only expose a new match in contrived cases
            before = out
            for mask in masks:
                out = mask.pattern.sub(lambda _m, text=mask.placeholder: text, out)
            if out == before:
                break
    return _TOKEN_RE.sub(lambda m: f"{m.group(1)}_[REDACTED]", out)


class _MaskedStream:
    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._stream.write(sanitize(text))
        return len(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def mask_output() -> None:
    """Send stdout and stderr through sanitize(): console output gets redirected into files."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if not isinstance(stream, _MaskedStream):
            setattr(sys, name, _MaskedStream(stream))


def find_secrets(text: str) -> list[tuple[str, int]]:
    """``(variable name, line number)`` of each secret whose value occurs in ``text``. Never the value."""
    masks = secret_masks()
    if not masks or _MASK_CACHE is None or _MASK_CACHE[2] is None or not _MASK_CACHE[2].search(text):
        return []
    hits: dict[str, int] = {}
    work = text
    for mask in masks:  # longest first, blanking each match, so a value inside a longer one is not reported twice
        match = mask.pattern.search(work)
        if match is None:
            continue
        line = work.count("\n", 0, match.start()) + 1
        hits[mask.name] = min(line, hits.get(mask.name, line))
        work = mask.pattern.sub(lambda m: re.sub(r"[^\r\n]", "\0", m.group(0)), work)
    return sorted(hits.items(), key=lambda item: (item[1], item[0]))


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def journal_path(persona: str) -> Path:
    return JOURNAL_DIR / f"{persona}.jsonl"


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / ".lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def read_journals() -> list[dict[str, Any]]:
    """Every event from every journal, in a stable global order."""
    events: list[tuple[str, str, int, dict[str, Any]]] = []
    if not JOURNAL_DIR.is_dir():
        return []
    for path in sorted(JOURNAL_DIR.glob("*.jsonl")):
        with open(path, "r", encoding="utf-8") as handle:
            for lineno, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError as err:
                    raise SystemExit(f"{path.name}:{lineno}: not valid JSON ({err})")
                if not isinstance(event, dict) or "event" not in event:
                    raise SystemExit(f"{path.name}:{lineno}: not a journal event")
                # Masked again on read: a row written before a secret was registered, or by
                # hand, must not reach the ledger or the report.
                events.append((str(event.get("ts") or ""), path.stem, lineno, _clean(event)))
    events.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in events]


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


def _primary(conn: sqlite3.Connection, defect_id: str) -> str:
    """The defect that carries ``defect_id`` after merges (itself when it was never merged)."""
    seen: set[str] = set()
    while defect_id not in seen:
        seen.add(defect_id)
        row = conn.execute("SELECT status, duplicate_of FROM defects WHERE defect_id = ?", (defect_id,)).fetchone()
        if row is None or row[0] != "duplicate" or not row[1]:
            break
        defect_id = row[1]
    return defect_id


def _defect_for_key(conn: sqlite3.Connection, key: str, exclude: str = "") -> str | None:
    """The tracked defect for a dedupe key, following merges; ``None`` when there is none."""
    if not key:
        return None
    row = conn.execute(
        "SELECT defect_id FROM defects WHERE dedupe_key = ? AND defect_id <> ? "
        "ORDER BY (status = 'duplicate'), created_at, defect_id LIMIT 1",
        (key, exclude),
    ).fetchone()
    if row is None:
        return None
    primary = _primary(conn, row[0])
    status = conn.execute("SELECT status FROM defects WHERE defect_id = ?", (primary,)).fetchone()
    return primary if status is not None and status[0] != "duplicate" and primary != exclude else None


def _history(conn: sqlite3.Connection, defect_id: str, ts: str, persona: str, status: str, note: str, run_id: str = "") -> None:
    conn.execute(
        "INSERT INTO defect_history (defect_id, timestamp, persona, status, note, run_id) VALUES (?, ?, ?, ?, ?, ?)",
        (defect_id, ts, persona, status, note, run_id),
    )


class Ledger:
    """Journal-backed ledger. Opening it rebuilds ``qa_ledger.db`` from the journals."""

    def __init__(self) -> None:
        self.conn = self._rebuild()

    # -- database ---------------------------------------------------------

    def _rebuild(self) -> sqlite3.Connection:
        JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
        with _locked(JOURNAL_DIR / "x"):
            tmp_path = DB_PATH.with_suffix(".db.tmp")
            if tmp_path.exists():
                tmp_path.unlink()
            conn = sqlite3.connect(tmp_path)
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            for event in read_journals():
                self._apply(conn, event)
            conn.commit()
            conn.close()
            os.replace(tmp_path, DB_PATH)
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _apply(conn: sqlite3.Connection, ev: dict[str, Any]) -> None:
        kind = ev.get("event")
        ts = str(ev.get("ts") or "")
        persona = str(ev.get("persona") or "")
        if kind == "run_start":
            conn.execute(
                "INSERT OR REPLACE INTO test_runs "
                "(run_id, timestamp, git_sha, persona, status, suite, notes) "
                "VALUES (?, ?, ?, ?, 'RUNNING', ?, ?)",
                (ev["run_id"], ts, ev.get("git_sha", ""), persona, ev.get("suite", ""), ev.get("notes", "")),
            )
        elif kind == "run_end":
            conn.execute(
                "UPDATE test_runs SET status = ?, ended_at = ?, "
                "notes = CASE WHEN ? = '' THEN notes ELSE ? END WHERE run_id = ?",
                (ev["status"], ts, ev.get("notes", ""), ev.get("notes", ""), ev["run_id"]),
            )
        elif kind == "scenario":
            conn.execute(
                "INSERT OR REPLACE INTO scenarios "
                "(run_id, scenario_id, category, description, expected_outcome, actual_outcome, "
                " pass_fail, persona, timestamp, tool, duration_ms, evidence, defect_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ev["run_id"],
                    ev["scenario_id"],
                    ev.get("category", ""),
                    ev.get("description", ""),
                    ev.get("expected_outcome", ""),
                    ev.get("actual_outcome", ""),
                    ev["pass_fail"],
                    persona,
                    ts,
                    ev.get("tool", ""),
                    ev.get("duration_ms"),
                    ev.get("evidence", ""),
                    ev.get("defect_id", ""),
                ),
            )
        elif kind == "defect":
            # Two personas working in parallel can log the same bug (same dedupe key) before
            # they see each other's journal. The earlier one stays; the later one is kept as
            # a duplicate that points at it, and counts as one more observation.
            key = ev.get("dedupe_key", "")
            original = _defect_for_key(conn, key, exclude=ev["defect_id"])
            status = "duplicate" if original else ev.get("status", "open")
            conn.execute(
                "INSERT OR IGNORE INTO defects "
                "(defect_id, severity, component, repro_steps, root_cause_hypothesis, status, title, "
                " area, stack_trace, proposed_fix, leverage, dedupe_key, persona, run_id, scenario_id, "
                " git_sha, evidence, created_at, updated_at, duplicate_of) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ev["defect_id"],
                    ev["severity"],
                    ev["component"],
                    ev.get("repro_steps", ""),
                    ev.get("root_cause_hypothesis", ""),
                    status,
                    ev.get("title", ""),
                    ev.get("area", ""),
                    ev.get("stack_trace", ""),
                    ev.get("proposed_fix", ""),
                    int(ev.get("leverage") or 3),
                    key,
                    persona,
                    ev.get("run_id", ""),
                    ev.get("scenario_id", ""),
                    ev.get("git_sha", ""),
                    ev.get("evidence", ""),
                    ts,
                    ts,
                    original or "",
                ),
            )
            conn.execute(
                "INSERT INTO defect_history (defect_id, timestamp, persona, status, note, run_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ev["defect_id"],
                    ts,
                    persona,
                    status,
                    f"duplicate of {original} (same key, logged in parallel)" if original else "logged",
                    ev.get("run_id", ""),
                ),
            )
            if original:
                conn.execute(
                    "UPDATE defects SET occurrences = occurrences + 1, updated_at = ? WHERE defect_id = ?",
                    (ts, original),
                )
                conn.execute(
                    "INSERT INTO defect_history (defect_id, timestamp, persona, status, note, run_id) "
                    "VALUES (?, ?, ?, '', ?, ?)",
                    (original, ts, persona, f"also found by {persona} (logged as {ev['defect_id']})", ev.get("run_id", "")),
                )
        elif kind == "defect_update":
            # Updates aimed at a duplicate belong to the defect it was merged into.
            ev = {**ev, "defect_id": _primary(conn, ev["defect_id"])}
            current = conn.execute("SELECT severity FROM defects WHERE defect_id = ?", (ev["defect_id"],)).fetchone()
            if current is not None and ev.get("severity") and ev["severity"] != current[0]:
                ev["note"] = f"severity {current[0]} → {ev['severity']}. {ev.get('note', '')}".strip()
            fields = {
                key: ev[key]
                for key in (
                    "status",
                    "severity",
                    "component",
                    "title",
                    "area",
                    "repro_steps",
                    "root_cause_hypothesis",
                    "stack_trace",
                    "proposed_fix",
                    "leverage",
                )
                if ev.get(key) not in (None, "")
            }
            sets = [f"{key} = ?" for key in fields]
            values: list[Any] = list(fields.values())
            sets.append("updated_at = ?")
            values.append(ts)
            if ev.get("occurrence"):
                sets.append("occurrences = occurrences + 1")
            values.append(ev["defect_id"])
            conn.execute(f"UPDATE defects SET {', '.join(sets)} WHERE defect_id = ?", values)
            conn.execute(
                "INSERT INTO defect_history (defect_id, timestamp, persona, status, note, run_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ev["defect_id"],
                    ts,
                    persona,
                    ev.get("status", ""),
                    ev.get("note", ""),
                    ev.get("run_id", ""),
                ),
            )
        elif kind == "defect_merge":
            source, note = ev["defect_id"], ev.get("note", "")
            target = _primary(conn, ev.get("into", ""))
            row = conn.execute("SELECT status, occurrences, persona FROM defects WHERE defect_id = ?", (source,)).fetchone()
            exists = conn.execute("SELECT 1 FROM defects WHERE defect_id = ?", (target,)).fetchone()
            if row is not None and exists is not None and target != source and row[0] != "duplicate":
                conn.execute(
                    "UPDATE defects SET status = 'duplicate', duplicate_of = ?, updated_at = ? WHERE defect_id = ?",
                    (target, ts, source),
                )
                conn.execute("UPDATE defects SET duplicate_of = ? WHERE duplicate_of = ?", (target, source))
                conn.execute(
                    "UPDATE defects SET occurrences = occurrences + ?, updated_at = ? WHERE defect_id = ?",
                    (row[1], ts, target),
                )
                _history(conn, source, ts, persona, "duplicate", f"merged into {target}. {note}".strip())
                _history(conn, target, ts, persona, "", f"merged {source} (found by {row[2]}) into this defect. {note}".strip())
        elif kind == "defect_unmerge":
            row = conn.execute(
                "SELECT status, occurrences, duplicate_of FROM defects WHERE defect_id = ?", (ev["defect_id"],)
            ).fetchone()
            if row is not None and row[0] == "duplicate" and row[2]:
                conn.execute(
                    "UPDATE defects SET status = 'open', duplicate_of = '', updated_at = ? WHERE defect_id = ?",
                    (ts, ev["defect_id"]),
                )
                conn.execute(
                    "UPDATE defects SET occurrences = MAX(1, occurrences - ?), updated_at = ? WHERE defect_id = ?",
                    (row[1], ts, row[2]),
                )
                _history(conn, ev["defect_id"], ts, persona, "open", f"separated from {row[2]} again. {ev.get('note', '')}".strip())
                _history(conn, row[2], ts, persona, "", f"{ev['defect_id']} separated from this defect again. {ev.get('note', '')}".strip())
        elif kind == "section":
            if not str(ev.get("body") or "").strip():
                conn.execute("DELETE FROM report_sections WHERE section_id = ?", (ev["section_id"],))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO report_sections (section_id, title, body, placement, position, timestamp, persona) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        ev["section_id"],
                        ev.get("title") or ev["section_id"],
                        ev["body"],
                        ev.get("placement") if ev.get("placement") in SECTION_PLACEMENTS else "scorecard",
                        int(ev.get("position") or 100),
                        ts,
                        persona,
                    ),
                )
        elif kind == "verdict":
            conn.execute(
                "INSERT OR REPLACE INTO verdicts (persona, timestamp, recommendation, summary, top_fixes) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    ev.get("scope") or persona,
                    ts,
                    ev["recommendation"],
                    ev.get("summary", ""),
                    "\n".join(ev.get("top_fixes") or []),
                ),
            )
        # Unknown event kinds are ignored so an older checkout can read a newer journal.

    # -- journal ----------------------------------------------------------

    def append(self, persona: str, event: dict[str, Any]) -> dict[str, Any]:
        """Append one event to the persona's journal and apply it to the open database."""
        record = {"v": JOURNAL_VERSION, "ts": utc_now(), "persona": persona}
        record.update(_clean(event))
        path = journal_path(persona)
        with _locked(path):
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, sort_keys=False, ensure_ascii=False) + "\n")
            self._apply(self.conn, record)
            self.conn.commit()
        return record

    # -- runs -------------------------------------------------------------

    def start_run(self, persona: str, suite: str = "", notes: str = "") -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = hashlib.sha1(os.urandom(16)).hexdigest()[:4]
        run_id = f"RUN-{persona}-{stamp}-{suffix}"
        self.append(
            persona,
            {"event": "run_start", "run_id": run_id, "git_sha": git_sha(), "suite": suite, "notes": notes},
        )
        return run_id

    def run_row(self, run_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM test_runs WHERE run_id = ?", (sanitize(run_id),)).fetchone()
        if row is None:
            raise SystemExit(f"unknown run_id {run_id!r}")
        return row

    def end_run(self, run_id: str, status: str | None = None, notes: str = "") -> str:
        run = self.run_row(run_id)
        if not status:
            counts = dict(
                self.conn.execute(
                    "SELECT pass_fail, COUNT(*) FROM scenarios WHERE run_id = ? GROUP BY pass_fail",
                    (run["run_id"],),
                ).fetchall()
            )
            if counts.get("ERROR"):
                status = "ERROR" if not counts.get("FAIL") else "FAIL"
            elif counts.get("FAIL") or counts.get("BLOCKED"):
                status = "FAIL"
            else:
                status = "PASS"
        self.append(run["persona"], {"event": "run_end", "run_id": run_id, "status": status, "notes": notes})
        return status

    # -- scenarios --------------------------------------------------------

    def log_scenario(
        self,
        run_id: str,
        scenario_id: str,
        category: str,
        description: str,
        expected: str,
        actual: str,
        result: str,
        tool: str = "",
        duration_ms: int | None = None,
        evidence: str = "",
        defect_id: str = "",
    ) -> None:
        run = self.run_row(run_id)
        self.append(
            run["persona"],
            {
                "event": "scenario",
                "run_id": run_id,
                "scenario_id": scenario_id,
                "category": category,
                "description": description,
                "expected_outcome": expected,
                "actual_outcome": actual,
                "pass_fail": result,
                "tool": tool,
                "duration_ms": duration_ms,
                "evidence": evidence,
                "defect_id": defect_id,
            },
        )

    # -- defects ----------------------------------------------------------

    def find_defect_by_key(self, key: str) -> sqlite3.Row | None:
        if not key:
            return None
        key = sanitize(key)  # keys are stored masked
        defect_id = _defect_for_key(self.conn, key)  # a merged defect's key leads to the one that carries it
        if defect_id is None:
            return None
        return self.conn.execute("SELECT * FROM defects WHERE defect_id = ?", (defect_id,)).fetchone()

    def log_defect(
        self,
        persona: str,
        severity: str,
        component: str,
        title: str,
        repro_steps: str,
        root_cause_hypothesis: str = "",
        stack_trace: str = "",
        status: str = "open",
        area: str = "",
        proposed_fix: str = "",
        leverage: int = 3,
        key: str = "",
        run_id: str = "",
        scenario_id: str = "",
        evidence: str = "",
    ) -> tuple[str, bool]:
        """Log a defect. Returns ``(defect_id, created)``.

        With ``key`` set, a defect that already carries that key is re-observed (its
        occurrence count goes up, and a closed one is reopened) instead of duplicated.
        """
        existing = self.find_defect_by_key(key)
        if existing is not None:
            update: dict[str, Any] = {
                "event": "defect_update",
                "defect_id": existing["defect_id"],
                "occurrence": True,
                "run_id": run_id,
                "note": f"re-observed in {run_id or 'manual check'}",
            }
            if existing["status"] in ("fixed", "verified", "cannot-reproduce"):
                update["status"] = "open"
                update["note"] = f"REGRESSION: re-observed in {run_id or 'manual check'} after {existing['status']}"
            if stack_trace:
                update["stack_trace"] = stack_trace
            self.append(persona, update)
            return existing["defect_id"], False

        own = journal_path(persona)
        count = 0
        if own.is_file():
            with open(own, "r", encoding="utf-8") as handle:
                count = sum(1 for line in handle if '"event": "defect"' in line)
        defect_id = f"DEF-{persona}-{count + 1:03d}"
        self.append(
            persona,
            {
                "event": "defect",
                "defect_id": defect_id,
                "severity": severity,
                "component": component,
                "title": title,
                "area": area,
                "repro_steps": repro_steps,
                "root_cause_hypothesis": root_cause_hypothesis,
                "stack_trace": stack_trace,
                "status": status,
                "proposed_fix": proposed_fix,
                "leverage": leverage,
                "dedupe_key": key,
                "run_id": run_id,
                "scenario_id": scenario_id,
                "git_sha": git_sha(),
                "evidence": evidence,
            },
        )
        return defect_id, True

    def update_defect(self, persona: str, defect_id: str, **fields: Any) -> None:
        row = self.conn.execute("SELECT 1 FROM defects WHERE defect_id = ?", (sanitize(defect_id),)).fetchone()
        if row is None:
            raise SystemExit(f"unknown defect {defect_id!r}")
        event = {"event": "defect_update", "defect_id": defect_id}
        event.update({k: v for k, v in fields.items() if v not in (None, "")})
        self.append(persona, event)

    def merge_defect(self, persona: str, defect_id: str, into: str, note: str) -> str:
        """Mark ``defect_id`` a duplicate of ``into``. Its evidence stays in the ledger and the report."""
        for candidate in (defect_id, into):
            if self.conn.execute("SELECT 1 FROM defects WHERE defect_id = ?", (candidate,)).fetchone() is None:
                raise SystemExit(f"unknown defect {candidate!r}")
        target = _primary(self.conn, into)
        if target == defect_id or _primary(self.conn, defect_id) != defect_id:
            raise SystemExit(f"{defect_id} is already merged, or is the defect that carries {into}")
        self.append(persona, {"event": "defect_merge", "defect_id": defect_id, "into": target, "note": note})
        return target

    def unmerge_defect(self, persona: str, defect_id: str, note: str = "") -> None:
        self.append(persona, {"event": "defect_unmerge", "defect_id": defect_id, "note": note})

    def set_section(
        self, persona: str, section_id: str, title: str, body: str, placement: str = "scorecard", position: int = 100
    ) -> None:
        """Add, replace or (with an empty body) remove a written section of the report."""
        self.append(
            persona,
            {
                "event": "section",
                "section_id": section_id,
                "title": title,
                "body": body,
                "placement": placement,
                "position": position,
            },
        )

    def set_verdict(
        self,
        persona: str,
        recommendation: str,
        summary: str,
        top_fixes: list[str] | None = None,
        scope: str = "",
    ) -> None:
        self.append(
            persona,
            {
                "event": "verdict",
                "scope": scope or persona,
                "recommendation": recommendation,
                "summary": summary,
                "top_fixes": top_fixes or [],
            },
        )

    # -- report -----------------------------------------------------------

    def write_report(self) -> Path:
        REPORT_PATH.write_text(sanitize(render_report(self.conn)), encoding="utf-8")
        return REPORT_PATH


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _cell(text: Any, limit: int = 0) -> str:
    out = "" if text is None else str(text)
    if limit and len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out.replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def _fence(text: str, limit: int = 4000) -> str:
    body = text.strip("\n")
    if len(body) > limit:
        body = body[:limit] + "\n… (truncated; full text in the journal)"
    return "```text\n" + body.replace("```", "'''") + "\n```"


def _latest_runs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The most recent finished run per persona and suite (falling back to a running one)."""
    rows = conn.execute("SELECT * FROM test_runs ORDER BY timestamp DESC").fetchall()
    seen: dict[tuple[str, str], sqlite3.Row] = {}
    for row in rows:
        key = (row["persona"], row["suite"])
        current = seen.get(key)
        if current is None or (current["status"] == "RUNNING" and row["status"] != "RUNNING"):
            seen[key] = row
    return sorted(seen.values(), key=lambda r: (r["persona"], r["suite"]))


def _counts(conn: sqlite3.Connection, run_id: str) -> dict[str, int]:
    counts = {result: 0 for result in RESULTS}
    for result, number in conn.execute(
        "SELECT pass_fail, COUNT(*) FROM scenarios WHERE run_id = ? GROUP BY pass_fail", (run_id,)
    ):
        counts[result] = number
    return counts


def render_report(conn: sqlite3.Connection) -> str:
    severity_rank = {sev: index for index, sev in enumerate(SEVERITIES)}
    defects = conn.execute("SELECT * FROM defects").fetchall()
    active = [d for d in defects if d["status"] not in CLOSED_STATUSES]
    active.sort(key=lambda d: (severity_rank[d["severity"]], -d["leverage"], -d["occurrences"], d["created_at"]))
    closed = [d for d in defects if d["status"] in CLOSED_STATUSES]
    merged_into: dict[str, list[sqlite3.Row]] = {}
    for d in sorted(closed, key=lambda d: d["defect_id"]):
        if d["status"] == "duplicate" and d["duplicate_of"]:
            merged_into.setdefault(d["duplicate_of"], []).append(d)
    sections = conn.execute("SELECT * FROM report_sections ORDER BY position, section_id").fetchall()

    def add_sections(placement: str) -> None:
        for row in sections:
            if row["placement"] == placement:
                out.append(f"### {row['title']}")
                out.append("")
                out.append(row["body"].strip())
                out.append("")
    blockers = [d for d in active if d["severity"] in ("P0-Blocker", "P1-Critical")]
    latest = _latest_runs(conn)
    verdicts = {row["persona"]: row for row in conn.execute("SELECT * FROM verdicts")}
    last_event = conn.execute(
        "SELECT MAX(ts) FROM (SELECT MAX(timestamp) AS ts FROM scenarios UNION ALL "
        "SELECT MAX(COALESCE(ended_at, timestamp)) FROM test_runs UNION ALL "
        "SELECT MAX(updated_at) FROM defects UNION ALL SELECT MAX(timestamp) FROM verdicts)"
    ).fetchone()[0]

    persona_runs: dict[str, list[sqlite3.Row]] = {}
    for run in latest:
        persona_runs.setdefault(run["persona"], []).append(run)
    pending = [p for p in TARGET_PERSONAS if not any(r["status"] != "RUNNING" for r in persona_runs.get(p, []))]

    failing_latest = 0
    for run in latest:
        c = _counts(conn, run["run_id"])
        failing_latest += c["FAIL"] + c["ERROR"] + c["BLOCKED"]

    p0 = sum(1 for d in blockers if d["severity"] == "P0-Blocker")
    p1 = sum(1 for d in blockers if d["severity"] == "P1-Critical")
    if blockers:
        auto = "NO-GO"
        auto_reason = f"{len(blockers)} unresolved P0/P1 defect(s)."
    elif pending:
        auto = "NOT ASSESSED"
        auto_reason = "persona simulation has not completed for: " + ", ".join(pending) + "."
    elif failing_latest or any(d["severity"] == "P2-UX/Friction" for d in active):
        auto = "CONDITIONAL-GO"
        auto_reason = "no P0/P1 defects, but P2 friction or failing scenarios remain."
    else:
        auto = "GO"
        auto_reason = "no unresolved P0/P1 defects and every persona suite passes."

    out: list[str] = []
    out.append("# Pona Flow launch QA report")
    out.append("")
    out.append(
        "Generated by `qa-harness/track.py` from `qa-harness/journal/*.jsonl`. "
        "Do not edit by hand: run `python3 qa-harness/track.py rebuild`."
    )
    out.append("")
    out.append(
        "Where evidence contained the value of a configured secret (an API key, but also a "
        "provider or model name held as a secret), the value is replaced by the name of its "
        "environment variable in square brackets, such as `[PONA_FLOW_CHAT_PROVIDER]`."
    )
    out.append("")
    out.append(f"Last ledger event: `{last_event or 'none'}`")
    out.append("")

    # --- scorecard -------------------------------------------------------
    out.append("## Launch Readiness Scorecard")
    out.append("")
    overall = verdicts.get("overall")
    if overall is not None:
        out.append(f"**Recommendation: {overall['recommendation']}** (signed off {overall['timestamp'][:19]}Z)")
        out.append("")
        if overall["summary"]:
            out.append(overall["summary"])
            out.append("")
        out.append(f"Computed from the ledger: **{auto}**, because {auto_reason}")
        if overall["recommendation"] == "GO" and blockers:
            out.append("")
            out.append("> Warning: the sign-off says GO while unresolved P0/P1 defects remain.")
    else:
        out.append(f"**Recommendation: {auto}** (computed; no overall sign-off recorded yet)")
        out.append("")
        out.append(f"Reason: {auto_reason}")
    out.append("")
    out.append("| Measure | Value |")
    out.append("| --- | --- |")
    out.append(f"| Unresolved P0 blockers | {p0} |")
    out.append(f"| Unresolved P1 critical | {p1} |")
    out.append(f"| **P0/P1 blocker count** | **{len(blockers)}** |")
    out.append(f"| Unresolved P2 UX/friction | {sum(1 for d in active if d['severity'] == 'P2-UX/Friction')} |")
    out.append(f"| Unresolved P3 polish | {sum(1 for d in active if d['severity'] == 'P3-Polish')} |")
    out.append(f"| Fixed, awaiting regression proof | {sum(1 for d in active if d['status'] == 'fixed')} |")
    out.append(f"| Distinct unresolved defects | {len(active)} |")
    out.append(f"| Reports merged into another defect as duplicates | {sum(len(v) for v in merged_into.values())} |")
    full = conn.execute(
        "SELECT * FROM test_runs WHERE persona = 'harness' AND status <> 'RUNNING' ORDER BY timestamp DESC LIMIT 1"
    ).fetchone()
    if full is not None:
        c = _counts(conn, full["run_id"])
        out.append(
            f"| Latest harness run `{full['run_id']}` (suites {full['suite']}) | {sum(c.values())} scenarios: "
            f"{c['PASS']} pass, {c['FAIL'] + c['BLOCKED']} fail, {c['ERROR']} error, {c['SKIP']} skip |"
        )
    out.append("")

    out.append("### Persona coverage")
    out.append("")
    out.append("| Persona | Latest run | Result | Pass | Fail | Error | Skip | Persona verdict |")
    out.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for persona in list(TARGET_PERSONAS) + sorted(p for p in persona_runs if p not in TARGET_PERSONAS):
        runs = persona_runs.get(persona, [])
        verdict = verdicts.get(persona)
        verdict_text = f"{verdict['recommendation']}: {_cell(verdict['summary'], 140)}" if verdict else ""
        title = PERSONA_TITLES.get(persona, persona)
        if not runs:
            out.append(f"| {title} | not run yet | | | | | | {verdict_text} |")
            continue
        for run in runs:
            c = _counts(conn, run["run_id"])
            out.append(
                f"| {title} | `{run['run_id']}` ({run['suite'] or 'ad hoc'}) | {run['status']} | "
                f"{c['PASS']} | {c['FAIL'] + c['BLOCKED']} | {c['ERROR']} | {c['SKIP']} | {verdict_text} |"
            )
    out.append("")

    out.append("### Top 5 highest-leverage fixes")
    out.append("")
    manual_fixes = [line for line in (overall["top_fixes"] if overall else "").splitlines() if line.strip()]
    if manual_fixes:
        for index, line in enumerate(manual_fixes[:5], start=1):
            out.append(f"{index}. {line.strip()}")
    elif active:
        out.append("Ranked by severity, then leverage (1 to 5), then how often the defect was observed.")
        out.append("")
        for index, d in enumerate(active[:5], start=1):
            fix = f" Fix: {d['proposed_fix']}" if d["proposed_fix"] else ""
            out.append(
                f"{index}. **{d['defect_id']}** [{d['severity']} · {d['component']}] {d['title']}.{_cell(fix)}"
            )
    else:
        out.append("No unresolved defects are logged.")
    out.append("")
    add_sections("scorecard")

    # --- defects ---------------------------------------------------------
    out.append("## Defects")
    out.append("")
    add_sections("defects")
    triage = conn.execute(
        "SELECT * FROM defect_history WHERE persona = ? AND note <> '' AND status <> 'duplicate' "
        "ORDER BY timestamp, defect_id",
        (TRIAGE_PERSONA,),
    ).fetchall()
    if triage:
        out.append("### Triage decisions")
        out.append("")
        out.append("Every merge and severity decision made when the three persona ledgers were combined.")
        out.append("")
        out.append("| Defect | Decision and reason |")
        out.append("| --- | --- |")
        for h in triage:
            out.append(f"| {h['defect_id']} | {_cell(h['note'])} |")
        out.append("")
        out.append("### All defects")
        out.append("")
    if not defects:
        out.append("None logged.")
        out.append("")
    else:
        out.append("| ID | Severity | Component | Status | Seen | Title | Found by |")
        out.append("| --- | --- | --- | --- | --- | --- | --- |")
        for d in active + sorted(closed, key=lambda d: d["defect_id"]):
            area = f" ({d['area']})" if d["area"] else ""
            status = f"duplicate of {d['duplicate_of']}" if d["status"] == "duplicate" and d["duplicate_of"] else d["status"]
            out.append(
                f"| {d['defect_id']} | {d['severity']} | {d['component']}{_cell(area)} | {status} | "
                f"{d['occurrences']}× | {_cell(d['title'], 160)} | {d['persona']} |"
            )
        out.append("")
        for d in active:
            out.append(f"### {d['defect_id']}: {d['title']}")
            out.append("")
            out.append(
                f"- Severity: **{d['severity']}** · Component: **{d['component']}**"
                + (f" · Area: {d['area']}" if d["area"] else "")
                + f" · Status: **{d['status']}**"
            )
            out.append(
                f"- Found by `{d['persona']}` at `{d['git_sha']}` on {d['created_at'][:19]}Z"
                + (f", run `{d['run_id']}`" if d["run_id"] else "")
                + (f", scenario `{d['scenario_id']}`" if d["scenario_id"] else "")
            )
            if d["evidence"]:
                out.append("- Evidence: " + ", ".join(f"`{p}`" for p in d["evidence"].splitlines() if p))
            out.append("")
            out.append("Repro steps:")
            out.append("")
            out.append(_fence(d["repro_steps"]))
            out.append("")
            if d["root_cause_hypothesis"]:
                out.append(f"Root cause hypothesis: {d['root_cause_hypothesis']}")
                out.append("")
            if d["proposed_fix"]:
                out.append(f"Proposed fix: {d['proposed_fix']}")
                out.append("")
            if d["stack_trace"]:
                out.append("Stack trace / raw output:")
                out.append("")
                out.append(_fence(d["stack_trace"], 3000))
                out.append("")
            history = conn.execute(
                "SELECT * FROM defect_history WHERE defect_id = ? ORDER BY timestamp", (d["defect_id"],)
            ).fetchall()
            if len(history) > 1:
                out.append("History:")
                out.append("")
                for h in history:
                    status = f" → {h['status']}" if h["status"] else ""
                    limit = 0 if h["persona"] == TRIAGE_PERSONA else 200
                    out.append(f"- {h['timestamp'][:19]}Z `{h['persona']}`{status}: {_cell(h['note'], limit)}")
                out.append("")
            for dup in merged_into.get(d["defect_id"], []):
                out.append(f"#### Merged report {dup['defect_id']}: {dup['title']}")
                out.append("")
                out.append(
                    f"- Logged as **{dup['severity']}** by `{dup['persona']}` on {dup['created_at'][:19]}Z"
                    + (f", run `{dup['run_id']}`" if dup["run_id"] else "")
                    + (f", scenario `{dup['scenario_id']}`" if dup["scenario_id"] else "")
                    + f", seen {dup['occurrences']}×. Same defect as {d['defect_id']}; kept here as evidence."
                )
                if dup["evidence"]:
                    out.append("- Evidence: " + ", ".join(f"`{p}`" for p in dup["evidence"].splitlines() if p))
                out.append("")
                out.append("Repro steps:")
                out.append("")
                out.append(_fence(dup["repro_steps"], 3000))
                out.append("")
                if dup["root_cause_hypothesis"]:
                    out.append(f"Root cause hypothesis: {dup['root_cause_hypothesis']}")
                    out.append("")
                if dup["proposed_fix"]:
                    out.append(f"Proposed fix: {dup['proposed_fix']}")
                    out.append("")
                if dup["stack_trace"]:
                    out.append("Stack trace / raw output:")
                    out.append("")
                    out.append(_fence(dup["stack_trace"], 2000))
                    out.append("")

    # --- latest scenario results -----------------------------------------
    out.append("## Scenario results (latest run per persona and suite)")
    out.append("")
    if not latest:
        out.append("No runs logged.")
        out.append("")
    for run in latest:
        c = _counts(conn, run["run_id"])
        out.append(f"### {PERSONA_TITLES.get(run['persona'], run['persona'])}: `{run['run_id']}`")
        out.append("")
        out.append(
            f"Suite `{run['suite'] or 'ad hoc'}` at `{run['git_sha']}`, started {run['timestamp'][:19]}Z, "
            f"status **{run['status']}**: {c['PASS']} pass, {c['FAIL'] + c['BLOCKED']} fail, "
            f"{c['ERROR']} error, {c['SKIP']} skip."
        )
        out.append("")
        rows = conn.execute(
            "SELECT * FROM scenarios WHERE run_id = ? ORDER BY "
            "CASE pass_fail WHEN 'FAIL' THEN 0 WHEN 'ERROR' THEN 1 WHEN 'BLOCKED' THEN 2 "
            "WHEN 'SKIP' THEN 4 ELSE 3 END, category, scenario_id",
            (run["run_id"],),
        ).fetchall()
        if not rows:
            out.append("No scenarios logged.")
            out.append("")
            continue
        out.append("| Result | Scenario | Category | Expected | Actual | Defect |")
        out.append("| --- | --- | --- | --- | --- | --- |")
        for s in rows:
            out.append(
                f"| {s['pass_fail']} | `{s['scenario_id']}`<br>{_cell(s['description'], 200)} | "
                f"{_cell(s['category'])} | {_cell(s['expected_outcome'], 260)} | "
                f"{_cell(s['actual_outcome'], 400)} | {s['defect_id']} |"
            )
        out.append("")

    # --- history ---------------------------------------------------------
    out.append("## Run history (most recent 20)")
    out.append("")
    runs = conn.execute("SELECT * FROM test_runs ORDER BY timestamp DESC LIMIT 20").fetchall()
    if not runs:
        out.append("No runs logged.")
    else:
        out.append("| Run | Persona | Suite | Git SHA | Started (UTC) | Status | Pass | Fail | Error | Skip |")
        out.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for run in runs:
            c = _counts(conn, run["run_id"])
            out.append(
                f"| `{run['run_id']}` | {run['persona']} | {run['suite']} | `{run['git_sha']}` | "
                f"{run['timestamp'][:19]} | {run['status']} | {c['PASS']} | {c['FAIL'] + c['BLOCKED']} | "
                f"{c['ERROR']} | {c['SKIP']} |"
            )
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Secret scan and scrub (what sync.sh runs before it commits)
# ---------------------------------------------------------------------------


def _git(*args: str) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "--literal-pathspecs", *args], capture_output=True, timeout=120
    )
    if done.returncode != 0:
        raise SystemExit(f"git {' '.join(args[:3])} failed: {sanitize(done.stderr.decode('utf-8', 'replace'))[-400:]}")
    return done.stdout


def _is_binary(data: bytes) -> bool:
    if b"\0" in data[:8192]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def scan_staged(paths: list[str]) -> list[tuple[str, str, str]]:
    """Secret values in what is staged for commit under ``paths``.

    Looks where the commit hook looks, the lines a commit would add, and also at the
    whole of a staged binary file and at the name of a new file, which the hook does not
    read. Returns ``(masked path, variable name, where)``.
    """
    spec = ["--", *paths] if paths else []
    listing = _git("diff", "--cached", "--no-renames", "--diff-filter=d", "--name-status", "-z", *spec)
    fields = listing.decode("utf-8", "surrogateescape").split("\0")
    findings: list[tuple[str, str, str]] = []
    for status, path in zip(fields[0::2], fields[1::2]):
        shown = sanitize(path)
        if status.startswith("A"):
            findings += [(shown, name, "file name") for name, _ in find_secrets(path)]
        blob = _git("show", f":{path}")
        if _is_binary(blob):
            hits = find_secrets(blob.decode("utf-8", "replace"))
            findings += [(shown, name, "binary file") for name, _ in hits]
            continue
        patch = _git(
            "diff", "--cached", "--no-renames", "--no-ext-diff", "--no-color", "--no-textconv", "-U0", "--", path
        ).decode("utf-8", "replace")
        number, run_start, run = 0, 0, []
        hits: dict[str, int] = {}

        def flush() -> None:
            for name, line in find_secrets("\n".join(run)):
                hits.setdefault(name, run_start + line - 1)
            run.clear()

        for line in patch.split("\n"):
            if line.startswith("@@"):
                flush()
                number = int(re.search(r"\+(\d+)", line).group(1))  # type: ignore[union-attr]
                run_start = number
            elif line.startswith("+") and not line.startswith("+++ ") and number:
                run.append(line[1:].rstrip("\r"))
                number += 1
        flush()
        findings += [(shown, name, f"line {line}") for name, line in sorted(hits.items(), key=lambda i: i[1])]
    return findings


def scan_files(paths: list[Path]) -> list[tuple[str, str, str]]:
    """Secret values anywhere in the given files or directories of the working tree."""
    findings: list[tuple[str, str, str]] = []
    files: list[Path] = []
    for root in paths:
        files += sorted(f for f in root.rglob("*") if f.is_file()) if root.is_dir() else [root]
    for path in files:
        if not path.is_file() or path.name == ".lock":
            continue
        shown = sanitize(_display(path.resolve()))
        findings += [(shown, name, "file name") for name, _ in find_secrets(_display(path.resolve()))]
        data = path.read_bytes()
        binary = _is_binary(data)
        for name, line in find_secrets(data.decode("utf-8", "replace")):
            findings.append((shown, name, "binary file" if binary else f"line {line}"))
    return findings


def scrub_tree(root: Path) -> dict[str, list[str]]:
    """Mask secret values in place in the text files under ``root``, and in their names.

    A journal is rewritten event by event. A file is renamed exactly the way sanitize()
    rewrites its path, so a journal row that points at it still does. A binary file
    cannot be masked; it is reported under ``binary`` for the caller to delete or redo.
    """
    result: dict[str, list[str]] = {"rewritten": [], "renamed": [], "binary": []}
    if not root.exists():
        return result
    files = sorted(f for f in root.rglob("*") if f.is_file()) if root.is_dir() else [root]
    for path in files:
        if path.name == ".lock":
            continue
        data = path.read_bytes()
        if _is_binary(data):
            if find_secrets(data.decode("utf-8", "replace")):
                result["binary"].append(sanitize(_display(path)))
        else:
            text = data.decode("utf-8")
            if find_secrets(text):
                if path.suffix == ".jsonl":
                    lines = []
                    for line in text.split("\n"):
                        if find_secrets(line):
                            try:
                                line = json.dumps(_clean(json.loads(line)), sort_keys=False, ensure_ascii=False)
                            except ValueError:
                                pass
                            line = sanitize(line)  # also covers a value used as a JSON key
                        lines.append(line)
                    text = "\n".join(lines)
                else:
                    text = sanitize(text)
                path.write_text(text, encoding="utf-8")
                result["rewritten"].append(sanitize(_display(path)))
        base = root if root.is_dir() else root.parent
        relative = str(path.relative_to(base))
        if sanitize(relative) != relative:
            target = base / sanitize(relative)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                path.rename(target)
                result["renamed"].append(sanitize(_display(target)))
    if root.is_dir():
        for directory in sorted((d for d in root.rglob("*") if d.is_dir()), reverse=True):
            try:
                directory.rmdir()  # only the directories a rename emptied
            except OSError:
                pass
    return result


def _secrets_command(args: argparse.Namespace) -> int:
    if args.secrets_command == "list":
        names = masked_secret_names()
        print("\n".join(names) if names else "no secret values are set in this environment")
        return 0

    if args.secrets_command == "check":
        if args.staged:
            findings = scan_staged(args.paths)
        else:
            findings = scan_files([Path(p) for p in args.paths] or [JOURNAL_DIR, DATA_DIR / "artifacts", REPORT_PATH])
        if not findings:
            print("secret check: clean")
            return 0
        print("secret check: these files contain the value of a configured secret:", file=sys.stderr)
        for path, name, where in findings:
            print(f"  {path}  ({where}): value of {name}", file=sys.stderr)
        return SECRETS_FOUND_EXIT

    persona = normalize_persona(args.persona)
    with _locked(journal_path(persona)):
        totals: dict[str, list[str]] = {"rewritten": [], "renamed": [], "binary": []}
        for root in (journal_path(persona), DATA_DIR / "artifacts" / persona):
            for kind, items in scrub_tree(root).items():
                totals[kind] += items
    for kind in ("rewritten", "renamed"):
        for item in totals[kind]:
            print(f"{kind}: {item}")
    if not totals["rewritten"] and not totals["renamed"]:
        print("nothing to mask")
    for item in totals["binary"]:
        print(f"cannot mask a binary file, delete or regenerate it: {item}", file=sys.stderr)
    return SECRETS_FOUND_EXIT if totals["binary"] else 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_text_arg(inline: str | None, file_arg: str | None) -> str:
    if file_arg:
        if file_arg == "-":
            return sys.stdin.read()
        return Path(file_arg).read_text(encoding="utf-8", errors="replace")
    return (inline or "").replace("\\n", "\n")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="track.py", description="Pona Flow QA ledger")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the journal directory, the ledger and the report")
    sub.add_parser("rebuild", help="regenerate qa_ledger.db and QA_REPORT.md from all journals")
    sub.add_parser("report", help="regenerate the report and print its path")
    sub.add_parser("status", help="print a one-screen summary")

    run = sub.add_parser("run", help="start or end a test run")
    run_sub = run.add_subparsers(dest="run_command", required=True)
    start = run_sub.add_parser("start")
    start.add_argument("--persona")
    start.add_argument("--suite", default="")
    start.add_argument("--notes", default="")
    end = run_sub.add_parser("end")
    end.add_argument("--run-id", required=True)
    end.add_argument("--status", help="PASS, FAIL, ERROR or ABORTED; derived from the scenarios when omitted")
    end.add_argument("--notes", default="")

    scenario = sub.add_parser("scenario", help="log one scenario outcome")
    scenario.add_argument("--run-id", required=True)
    scenario.add_argument("--id", required=True, dest="scenario_id")
    scenario.add_argument("--category", required=True)
    scenario.add_argument("--description", required=True)
    scenario.add_argument("--expected", required=True)
    scenario.add_argument("--actual", required=True)
    scenario.add_argument("--result", required=True, help="PASS, FAIL, ERROR, SKIP or BLOCKED")
    scenario.add_argument("--tool", default="")
    scenario.add_argument("--duration-ms", type=int)
    scenario.add_argument("--evidence", default="")
    scenario.add_argument("--defect", default="", dest="defect_id")

    defect = sub.add_parser("defect", help="log, update, list or show defects")
    defect_sub = defect.add_subparsers(dest="defect_command", required=True)
    log = defect_sub.add_parser("log")
    log.add_argument("--persona")
    log.add_argument("--severity", required=True, help="P0..P3 or the full name")
    log.add_argument("--component", required=True, help="ui, graph, runtime, mcp or auth (or the full name)")
    log.add_argument("--title", required=True)
    log.add_argument("--repro", help="exact reproduction steps (use \\n between steps)")
    log.add_argument("--repro-file", help="read the steps from a file, or - for stdin")
    log.add_argument("--hypothesis", default="")
    log.add_argument("--stack", help="stack trace or raw output")
    log.add_argument("--stack-file")
    log.add_argument("--area", default="", help="free-text sub-area such as Docs or Onboarding")
    log.add_argument("--fix", default="", dest="proposed_fix")
    log.add_argument("--leverage", type=int, default=3, choices=range(1, 6))
    log.add_argument("--key", default="", help="stable dedupe key; logging it again counts a re-observation")
    log.add_argument("--run-id", default="")
    log.add_argument("--scenario", default="", dest="scenario_id")
    log.add_argument("--evidence", default="")
    log.add_argument("--status", default="open")
    update = defect_sub.add_parser("update")
    update.add_argument("--persona")
    update.add_argument("--id", required=True, dest="defect_id")
    update.add_argument("--status")
    update.add_argument("--severity")
    update.add_argument("--component")
    update.add_argument("--title")
    update.add_argument("--hypothesis")
    update.add_argument("--fix", dest="proposed_fix")
    update.add_argument("--leverage", type=int, choices=range(1, 6))
    update.add_argument("--note", default="")
    update.add_argument("--run-id", default="")
    merge = defect_sub.add_parser("merge", help="mark a defect as a duplicate of another; its evidence is kept")
    merge.add_argument("--persona", default=TRIAGE_PERSONA, help="whose journal records the decision (default: triage)")
    merge.add_argument("--id", dest="defect_id", required=True, help="the duplicate")
    merge.add_argument("--into", required=True, help="the defect that stays")
    merge.add_argument("--note", required=True, help="why they are the same defect")
    unmerge = defect_sub.add_parser("unmerge", help="undo a merge")
    unmerge.add_argument("--persona", default=TRIAGE_PERSONA)
    unmerge.add_argument("--id", dest="defect_id", required=True)
    unmerge.add_argument("--note", default="")
    listing = defect_sub.add_parser("list")
    listing.add_argument("--all", action="store_true", help="include closed defects")
    show = defect_sub.add_parser("show")
    show.add_argument("defect_id")

    section = sub.add_parser("section", help="add, replace, remove or list written sections of the report")
    section_sub = section.add_subparsers(dest="section_command", required=True)
    section_set = section_sub.add_parser("set", help="add or replace a section (Markdown body)")
    section_set.add_argument("--persona", default=TRIAGE_PERSONA)
    section_set.add_argument("--id", dest="section_id", required=True)
    section_set.add_argument("--title", required=True)
    section_set.add_argument("--under", choices=SECTION_PLACEMENTS, default="scorecard", help="which part of the report")
    section_set.add_argument("--position", type=int, default=100, help="lower comes first")
    section_set.add_argument("--body")
    section_set.add_argument("--file", help="read the body from a file, or - for stdin")
    section_remove = section_sub.add_parser("remove")
    section_remove.add_argument("--persona", default=TRIAGE_PERSONA)
    section_remove.add_argument("--id", dest="section_id", required=True)
    section_sub.add_parser("list")
    section_show = section_sub.add_parser("show", help="print a section's Markdown, to edit and set again")
    section_show.add_argument("--id", dest="section_id", required=True)

    secrets = sub.add_parser("secrets", help="find or mask values of configured secrets (never prints one)")
    secrets_sub = secrets.add_subparsers(dest="secrets_command", required=True)
    secrets_sub.add_parser("list", help="names of the variables whose values are masked")
    check = secrets_sub.add_parser("check", help=f"exit {SECRETS_FOUND_EXIT} when a file contains a secret value")
    check.add_argument("--staged", action="store_true", help="look at what is staged for commit, as the commit hook does")
    check.add_argument("paths", nargs="*", help="files or directories (default: journals, artifacts, report)")
    scrub = secrets_sub.add_parser("scrub", help="mask secret values in a persona's journal and artifacts, in place")
    scrub.add_argument("--persona", required=True)

    verdict = sub.add_parser("verdict", help="record a persona verdict or the overall sign-off")
    verdict.add_argument("--persona")
    verdict.add_argument("--overall", action="store_true", help="record the overall launch recommendation")
    verdict.add_argument("--scope", help="record the verdict for this persona from another journal (triage)")
    verdict.add_argument("--recommendation", required=True, help="go, conditional-go or no-go")
    verdict.add_argument("--summary", required=True)
    verdict.add_argument("--fix", action="append", default=[], help="a top fix, highest leverage first (repeat)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    mask_output()
    if args.command == "secrets":  # must not open (and so rebuild) the ledger
        return _secrets_command(args)
    ledger = Ledger()
    try:
        if args.command in ("init", "rebuild", "report"):
            path = ledger.write_report()
            events = len(read_journals())
            print(f"ledger: {_display(DB_PATH)} ({events} journal events)")
            print(f"report: {_display(path)}")
            return 0

        if args.command == "status":
            runs = ledger.conn.execute("SELECT COUNT(*) FROM test_runs").fetchone()[0]
            print(f"runs: {runs}")
            for run in _latest_runs(ledger.conn):
                c = _counts(ledger.conn, run["run_id"])
                print(
                    f"  {run['persona']:<14} {run['suite']:<14} {run['status']:<8} "
                    f"pass={c['PASS']} fail={c['FAIL'] + c['BLOCKED']} error={c['ERROR']} skip={c['SKIP']}  {run['run_id']}"
                )
            rows = ledger.conn.execute(
                "SELECT severity, COUNT(*) FROM defects WHERE status NOT IN (?, ?, ?, ?) GROUP BY severity",
                CLOSED_STATUSES,
            ).fetchall()
            print("unresolved defects: " + (", ".join(f"{s}={n}" for s, n in sorted(tuple(r) for r in rows)) or "none"))
            return 0

        if args.command == "run":
            if args.run_command == "start":
                persona = normalize_persona(args.persona)
                run_id = ledger.start_run(persona, suite=args.suite, notes=args.notes)
                ledger.write_report()
                print(run_id)
                return 0
            status = normalize_choice(args.status, RUN_STATUSES[1:], "status") if args.status else None
            final = ledger.end_run(args.run_id, status=status, notes=args.notes)
            ledger.write_report()
            print(f"{args.run_id} {final}")
            return 0

        if args.command == "scenario":
            ledger.log_scenario(
                args.run_id,
                args.scenario_id,
                args.category,
                args.description,
                args.expected,
                args.actual,
                normalize_choice(args.result, RESULTS, "result"),
                tool=args.tool,
                duration_ms=args.duration_ms,
                evidence=args.evidence,
                defect_id=args.defect_id,
            )
            ledger.write_report()
            return 0

        if args.command == "defect":
            if args.defect_command == "log":
                repro = _read_text_arg(args.repro, args.repro_file).strip()
                if not repro:
                    raise SystemExit("exact repro steps are required: --repro or --repro-file")
                defect_id, created = ledger.log_defect(
                    normalize_persona(args.persona),
                    normalize_severity(args.severity),
                    normalize_component(args.component),
                    args.title.strip(),
                    repro,
                    root_cause_hypothesis=args.hypothesis,
                    stack_trace=_read_text_arg(args.stack, args.stack_file),
                    status=normalize_choice(args.status, DEFECT_STATUSES, "status"),
                    area=args.area,
                    proposed_fix=args.proposed_fix,
                    leverage=args.leverage,
                    key=args.key,
                    run_id=args.run_id,
                    scenario_id=args.scenario_id,
                    evidence=args.evidence,
                )
                ledger.write_report()
                print(f"{defect_id} {'logged' if created else 're-observed'}")
                return 0
            if args.defect_command == "update":
                ledger.update_defect(
                    normalize_persona(args.persona),
                    args.defect_id,
                    status=normalize_choice(args.status, DEFECT_STATUSES, "status") if args.status else None,
                    severity=normalize_severity(args.severity) if args.severity else None,
                    component=normalize_component(args.component) if args.component else None,
                    title=args.title,
                    root_cause_hypothesis=args.hypothesis,
                    proposed_fix=args.proposed_fix,
                    leverage=args.leverage,
                    note=args.note,
                    run_id=args.run_id,
                )
                ledger.write_report()
                print(f"{args.defect_id} updated")
                return 0
            if args.defect_command == "merge":
                target = ledger.merge_defect(normalize_persona(args.persona), args.defect_id, args.into, args.note.strip())
                ledger.write_report()
                print(f"{args.defect_id} merged into {target}")
                return 0
            if args.defect_command == "unmerge":
                ledger.unmerge_defect(normalize_persona(args.persona), args.defect_id, args.note.strip())
                ledger.write_report()
                print(f"{args.defect_id} separated again")
                return 0
            if args.defect_command == "list":
                query = "SELECT * FROM defects"
                if not args.all:
                    query += " WHERE status NOT IN ('verified', 'wontfix', 'duplicate', 'cannot-reproduce')"
                for d in ledger.conn.execute(query + " ORDER BY severity, defect_id"):
                    print(f"{d['defect_id']:<24} {d['severity']:<15} {d['component']:<21} {d['status']:<16} {d['title']}")
                return 0
            row = ledger.conn.execute("SELECT * FROM defects WHERE defect_id = ?", (args.defect_id,)).fetchone()
            if row is None:
                raise SystemExit(f"unknown defect {args.defect_id!r}")
            for key in row.keys():
                print(f"{key}: {row[key]}")
            return 0

        if args.command == "section":
            if args.section_command == "list":
                for row in ledger.conn.execute("SELECT * FROM report_sections ORDER BY placement DESC, position, section_id"):
                    print(f"{row['placement']:<10} {row['position']:>4}  {row['section_id']:<24} {row['title']}")
                return 0
            if args.section_command == "show":
                row = ledger.conn.execute(
                    "SELECT body FROM report_sections WHERE section_id = ?", (args.section_id,)
                ).fetchone()
                if row is None:
                    raise SystemExit(f"unknown section {args.section_id!r}")
                print(row["body"])
                return 0
            persona = normalize_persona(args.persona)
            if args.section_command == "remove":
                ledger.set_section(persona, args.section_id, "", "")
            else:
                body = _read_text_arg(args.body, args.file).strip()
                if not body:
                    raise SystemExit("a section needs a body: --body or --file")
                ledger.set_section(persona, args.section_id, args.title.strip(), body, args.under, args.position)
            ledger.write_report()
            print(f"section {args.section_id} {'removed' if args.section_command == 'remove' else 'saved'}")
            return 0

        if args.command == "verdict":
            persona = normalize_persona(args.persona)
            recommendation = normalize_choice(args.recommendation, RECOMMENDATIONS, "recommendation")
            ledger.set_verdict(
                persona,
                recommendation,
                args.summary,
                top_fixes=args.fix,
                scope="overall" if args.overall else normalize_persona(args.scope or persona),
            )
            ledger.write_report()
            print(f"verdict recorded for {'overall' if args.overall else (args.scope or persona)}: {recommendation}")
            return 0
    finally:
        ledger.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
