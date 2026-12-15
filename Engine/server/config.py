"""
Configuration, environment, and low-level database utilities for the dev server.

Purpose in the project
----------------------
Every other server module depends on this file for:

- **Project layout**: ``ROOT`` (repository root) and ``APP_DIR`` (``App/`` static files).
- **Secrets and paths**: loading ``.env``, resolving *indirect* paths (catalog DB and
  per-space DBs are referenced by *key names* stored in SQLite, not literal paths in code).
- **SQLite connections**: a single ``connect_sqlite`` helper with ``sqlite3.Row`` factory.
- **Entity IDs**: re-export of ``id_generator.generate_id`` for ``ID_<uuid>`` strings used
  by the QUERY form and catalog row editor.

Importance
----------
This is the foundation layer. It has no business rules about graph nodes or query
packages—only "where is the project?" and "how do we read config and open SQLite?".

The catalog database path is controlled by ``PONA_FLOW_CATALOG_SQLITE_KEY`` (default
``SQLITE_DATABASE_PATH``), which typically points at ``data.db``. That file holds the
``spaces`` registry, saved ``queries``, ``regex`` patterns, and other catalog tables.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

from . import id_generator

# Repository root (parent of Engine/) and browser UI directory.
ROOT = Path(__file__).resolve().parent.parent.parent
APP_DIR = ROOT / "App"

# Default .env key whose value is the catalog SQLite file path.
DEFAULT_CATALOG_SQLITE_ENV_KEY = "SQLITE_DATABASE_PATH"
# File name used for the catalog when SQLITE_DATABASE_PATH is not set at all.
DEFAULT_CATALOG_SQLITE_FILENAME = "data.db"


def data_dir() -> Path:
    """Directory holding runtime state: catalog ``data.db``, per-space SQLite, and the
    writable ``.env`` used by the ``local`` credential backend.

    ``PONA_FLOW_DATA_DIR`` (the container image sets ``/data``); defaults to the
    repository root so a source checkout behaves exactly as before. Created on demand.
    """
    raw = (os.environ.get("PONA_FLOW_DATA_DIR") or "").strip()
    path = Path(raw).expanduser() if raw else ROOT
    if not path.is_absolute():
        path = ROOT / path
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def load_env_files() -> None:
    """Load the project ``.env`` and then the data-directory ``.env`` (setdefault only).

    Real environment variables always win; the project file is for source checkouts, the
    data-directory file is where the ``local`` credential backend persists values inside
    a container volume.
    """
    load_env_file(ROOT / ".env")
    dd = data_dir()
    if dd != ROOT:
        load_env_file(dd / ".env")

# Credential store backend selector (see Engine/server/credentials.py).
#   passthrough -> read-only os.environ (default; today's behavior, never writes .env)
#   local       -> read/write the project .env file (local development)
#   hosted       -> reserved for a future provider adapter (treated as passthrough here)
DEFAULT_CREDENTIAL_BACKEND = "passthrough"

# Serializes concurrent .env writes from the credential API (single-writer guard).
_ENV_FILE_LOCK = threading.Lock()

def generate_entity_id() -> str:
    """Return a new ``ID_<uuid>`` string (see ``server.id_generator``)."""
    return id_generator.generate_id()


def load_env_file(path: Path) -> None:
    """
    Load KEY=value pairs from a .env file into os.environ (setdefault only).

    Used at server startup so Neo4j and SQLite paths resolve without exporting
    variables manually in the shell.
    """
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def env_file_path() -> Path:
    """Absolute path to the writable ``.env`` file (it may not exist yet).

    This is the file the ``local`` credential backend edits: ``<data_dir>/.env``. For a
    plain source checkout that is the project ``.env``; in the container it lives on the
    ``/data`` volume so credentials survive image upgrades.
    """
    return data_dir() / ".env"


def _format_env_line(key: str, value: str) -> str:
    """Render a ``KEY=value`` line, quoting when the value has whitespace or ``#``."""
    needs_quote = value != value.strip() or "#" in value or "'" in value
    if needs_quote:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'{key}="{escaped}"'
    return f"{key}={value}"


def set_env_value(key: str, value: str) -> None:
    """
    Persist ``KEY=value`` to the project ``.env`` file and update ``os.environ``.

    Unlike :func:`load_env_file` (which uses ``setdefault`` for startup bootstrap), this
    overwrites an existing value both on disk and in the live process so credential updates
    take effect without a restart. Existing lines/comments are preserved; the matching key
    is rewritten in place, otherwise the pair is appended.
    """
    name = (key or "").strip()
    if not name:
        raise ValueError("Empty .env key name")
    val = "" if value is None else str(value)
    path = env_file_path()
    with _ENV_FILE_LOCK:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        new_line = _format_env_line(name, val)
        replaced = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            existing_key = stripped.partition("=")[0].strip()
            if existing_key == name:
                lines[i] = new_line
                replaced = True
                break
        if not replaced:
            lines.append(new_line)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[name] = val


def delete_env_value(key: str) -> None:
    """Remove ``KEY`` from the project ``.env`` file and from ``os.environ`` (idempotent)."""
    name = (key or "").strip()
    if not name:
        raise ValueError("Empty .env key name")
    path = env_file_path()
    with _ENV_FILE_LOCK:
        if path.is_file():
            kept: list[str] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    if stripped.partition("=")[0].strip() == name:
                        continue
                kept.append(line)
            path.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
    os.environ.pop(name, None)


def ollama_url() -> str:
    """Base URL of the local Ollama service (``PONA_FLOW_OLLAMA_URL``).

    Ollama is a trusted engine-owned localhost service: the server calls it
    directly for embeddings, and sequence STEPs never reach it.
    """
    return (
        os.environ.get("PONA_FLOW_OLLAMA_URL") or "http://127.0.0.1:11434"
    ).strip().rstrip("/")


def ollama_embed_model() -> str:
    """Embedding model name for vector search (``PONA_FLOW_OLLAMA_EMBED_MODEL``).

    Intentionally has no default: an embedding model must be pulled in Ollama and named
    explicitly, since its dimensions are baked into the Neo4j vector index.
    """
    return (os.environ.get("PONA_FLOW_OLLAMA_EMBED_MODEL") or "").strip()


# Gemini's public embedContent API. A space may point at another host that speaks the
# same contract; this is only the instance default.
GEMINI_EMBED_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


def embed_provider() -> str:
    """Instance embedding provider (``PONA_FLOW_EMBED_PROVIDER``).

    ``ollama`` when unset or unrecognized, so a deployment that only set the Ollama
    variables keeps the local default.
    """
    raw = (os.environ.get("PONA_FLOW_EMBED_PROVIDER") or "").strip().lower()
    if raw in ("ollama", "gemini"):
        return raw
    return "ollama"


def embed_base_url() -> str:
    """Gemini-compatible API root (``PONA_FLOW_EMBED_BASE_URL``).

    The embeddings client appends ``/models/{model}:embedContent``.
    """
    return (
        os.environ.get("PONA_FLOW_EMBED_BASE_URL") or GEMINI_EMBED_BASE_URL
    ).strip().rstrip("/")


def embed_model() -> str:
    """Cloud (or override) embedding model (``PONA_FLOW_EMBED_MODEL``).

    Empty when unset. The Ollama provider falls back to ``ollama_embed_model``; the
    Gemini provider does not, because an Ollama model name is not a Gemini model id.
    """
    return (os.environ.get("PONA_FLOW_EMBED_MODEL") or "").strip()


def embed_api_key() -> str:
    """Instance API key for an inherited cloud embedding config (``PONA_FLOW_EMBED_API_KEY``).

    Used only when a space has never saved its own settings. A saved space names a
    credential instead, and this value is never written into the catalog.
    """
    return (os.environ.get("PONA_FLOW_EMBED_API_KEY") or "").strip()


def embedding_reindex_seconds() -> int:
    """How often the engine sweeps stale records back into the vector index.

    ``PONA_FLOW_EMBEDDING_REINDEX_SECONDS``; ``0`` (or anything unparseable) turns the
    periodic sweep off entirely, leaving the Reindex button as the only trigger. Defaults
    to five minutes: an embed round trip per changed record is real work, so this trails
    writes rather than racing them.
    """
    raw = (os.environ.get("PONA_FLOW_EMBEDDING_REINDEX_SECONDS") or "").strip()
    if not raw:
        return 300
    try:
        seconds = int(raw)
    except ValueError:
        return 0
    return max(0, seconds)


def _bounded_positive_env(name: str, default: int, maximum: int) -> int:
    """Read a positive integer setting, falling back safely and enforcing a ceiling."""
    raw = (os.environ.get(name) or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if value <= 0:
        value = default
    return min(value, maximum)


def sequence_run_timeout_seconds() -> int:
    """Maximum active execution time for one sequence run segment.

    Waiting and pending runs are parked and consume no worker, so a resume starts a
    fresh segment. The ceiling prevents an accidental deployment setting from
    restoring the instance-wide denial of service this budget is intended to stop.
    """
    return _bounded_positive_env("PONA_FLOW_SEQUENCE_RUN_TIMEOUT_SECONDS", 30, 300)


def sequence_executed_trace_limit() -> int:
    """Maximum step entries retained in a run result (the total is still reported)."""
    return _bounded_positive_env("PONA_FLOW_SEQUENCE_EXECUTED_TRACE_LIMIT", 200, 1000)


def sequence_worker_count() -> int:
    """Workers reserved for sequence execution, separate from request/health workers."""
    return _bounded_positive_env("PONA_FLOW_SEQUENCE_WORKERS", 8, 32)


def credential_backend() -> str:
    """Selected credential store backend (``passthrough`` | ``local`` | ``hosted``).

    Read fresh from the environment so deployments can pin it without a code change.
    """
    raw = (os.environ.get("PONA_FLOW_CREDENTIAL_BACKEND") or "").strip().lower()
    return raw or DEFAULT_CREDENTIAL_BACKEND


def env_value(env_key_name: str, fallback_key: str | None = None) -> str:
    """
    Resolve a value from os.environ by key name; raise if missing or empty.

    When ``fallback_key`` is provided and the primary key is unset/empty (or the
    primary key name is blank), resolve ``fallback_key`` instead. This lets a
    space-specific override (e.g. ``NEW_SPACE_NEO4J_URI``) fall back to a shared
    default (e.g. ``NEO4J_URI``) when the override is not set.
    """
    name = (env_key_name or "").strip()
    val = os.environ.get(name) if name else None
    if val is None or not str(val).strip():
        if fallback_key:
            return env_value(fallback_key)
        if not name:
            raise ValueError("Empty .env key name")
        raise KeyError(f".env key {name!r} is not set")
    return str(val).strip()


def sqlite_path_for_env_key(env_key_name: str, fallback_key: str | None = None) -> Path:
    """Resolve a SQLite file path from an .env key (absolute or relative to the data dir).

    When neither a space override nor ``SQLITE_DATABASE_PATH`` is set, use
    ``<data_dir>/data.db`` — the same zero-config default as :func:`catalog_sqlite_path`.
    Without this, Fly/Docker instances that only set Neo4j secrets can sign in and
    create spaces, then fail on SCHEMA/INSTANCE work with
    ``.env key 'SQLITE_DATABASE_PATH' is not set``.
    """
    try:
        raw = env_value(env_key_name, fallback_key=fallback_key)
    except KeyError:
        primary = (env_key_name or "").strip()
        fallback = (fallback_key or "").strip()
        if primary == DEFAULT_CATALOG_SQLITE_ENV_KEY or fallback == DEFAULT_CATALOG_SQLITE_ENV_KEY:
            return data_dir() / DEFAULT_CATALOG_SQLITE_FILENAME
        raise
    p = Path(raw).expanduser()
    return p if p.is_absolute() else data_dir() / p


def catalog_sqlite_env_key() -> str:
    """Return the .env key name used for the catalog database path."""
    return (
        os.environ.get("PONA_FLOW_CATALOG_SQLITE_KEY", DEFAULT_CATALOG_SQLITE_ENV_KEY).strip()
        or DEFAULT_CATALOG_SQLITE_ENV_KEY
    )


def catalog_sqlite_path() -> Path:
    """Path to the DB that holds the spaces registry and catalog tables (e.g. data.db).

    Falls back to ``<data_dir>/data.db`` when the configured key is unset, so a
    zero-configuration start (container, first clone) works without editing ``.env``.
    """
    return sqlite_path_for_env_key(catalog_sqlite_env_key())


def connect_sqlite(path: Path) -> sqlite3.Connection:
    """Open SQLite with Row factory for dict-like column access."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def superadmin_clerk_id() -> str:
    """Clerk user id (JWT ``sub``) of the single server superadmin, if configured."""
    return (os.environ.get("SUPERADMIN_CLERK_ID") or "").strip()


def superadmin_email() -> str:
    """Email of the single server superadmin (fallback to clerk id matching), if set."""
    return (os.environ.get("SUPERADMIN_EMAIL") or "").strip()


def clerk_secret_key() -> str:
    """Clerk Backend API secret key (``sk_...``), used to resolve user profiles server-side.

    Empty/unset disables backend lookups; identities then fall back to whatever the JWT
    carried. Read fresh from the environment so it can be toggled without a restart.
    """
    return (os.environ.get("CLERK_SECRET_KEY") or "").strip()


def clerk_api_base() -> str:
    """Base URL for the Clerk Backend API (override only for testing)."""
    return (os.environ.get("CLERK_API_BASE") or "https://api.clerk.com/v1").strip().rstrip("/")
