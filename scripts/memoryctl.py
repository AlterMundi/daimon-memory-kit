#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import sqlite3
import sys
import time
import unicodedata
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
import native_records
import set_aside

# v3.0: NO hardcoded fallbacks. Cascade resolves from env; if none is set,
# BASE_DIR / DB_PATH / HERMES_HOME remain None and _require_config() hard-fails
# any command that needs them. This prevents silent cross-agent pollution.
#
# Canonical var from v3.0: HMK_AGENT_MEMORY_BASE. HMK_BASE_DIR and
# AGENT_MEMORY_BASE remain accepted for back-compat.


def _resolve_base_dir():
    for k in ("HMK_AGENT_MEMORY_BASE", "AGENT_MEMORY_BASE", "HMK_BASE_DIR"):
        v = os.environ.get(k)
        if v:
            return Path(v).expanduser()
    return None


def _resolve_hermes_home():
    for k in ("HMK_HERMES_HOME", "HERMES_HOME"):
        v = os.environ.get(k)
        if v:
            return Path(v).expanduser()
    return None


BASE_DIR = _resolve_base_dir()
_db_env = os.environ.get("HMK_DB_PATH")
DB_PATH = (
    Path(_db_env).expanduser() if _db_env
    else ((BASE_DIR / "library.db") if BASE_DIR else None)
)
HERMES_HOME = _resolve_hermes_home()
_env_file_env = os.environ.get("HMK_ENV_FILE")
HERMES_ENV_PATH = (
    Path(_env_file_env).expanduser() if _env_file_env
    else ((HERMES_HOME / ".env") if HERMES_HOME else None)
)
WORKSPACE_ROOT = Path(os.environ.get("HMK_WORKSPACE_ROOT", str(Path.cwd()))).expanduser()


def _require_config(purpose: str = "this operation"):
    """Hard-fail if HMK_AGENT_MEMORY_BASE / HMK_DB_PATH cannot be resolved.

    Called by any command that reads/writes the library DB. Prevents silent
    fallback to a shared default path that would clobber another agent.
    """
    if BASE_DIR is None or DB_PATH is None:
        sys.stderr.write(
            f"ERROR: memoryctl needs HMK_AGENT_MEMORY_BASE (canonical) or\n"
            f"       AGENT_MEMORY_BASE / HMK_BASE_DIR / HMK_DB_PATH in the\n"
            f"       environment for {purpose}. Load your agent's .env before\n"
            f"       running — the 'hmk' wrapper does this automatically.\n"
            f"       See hermes-memory-kit v3.0 docs/migration-v3.md.\n"
        )
        sys.exit(2)
LEGACY_ROOT = os.environ.get("HMK_LEGACY_ROOT", "").strip()

# corpus_policy module (v3.9.0) — selective embedding + secret scan
try:
    from corpus_policy import (
        scan_content_for_secrets,
        should_block_file,
        classify_source_kind,
    )
except ImportError:
    scan_content_for_secrets = None  # type: ignore
    should_block_file = None  # type: ignore
    classify_source_kind = None  # type: ignore
DEFAULT_EMBED_PROVIDER = "local"
DEFAULT_EMBED_MODELS = {
    "nvidia": "nvidia/llama-3.2-nemoretriever-300m-embed-v1",
    "google": "gemini-embedding-001",
    "local": "BAAI/bge-m3",
    "model2vec": "minishlab/potion-retrieval-32M",
}
DEFAULT_EMBED_OUTPUT_DIMS = {
    "google": 768,
    "model2vec": 512,
}


class EmbeddingBackendError(RuntimeError):
    """Raised when the selected embedding backend cannot serve a request.

    This is deliberately an Exception, not SystemExit: memoryctl is imported
    as a library by the hmk-memory plugin, and a missing optional backend must
    never terminate the Hermes gateway process.
    """


LOCAL_MODEL_CACHE = {}
MODEL2VEC_CACHE = {}
FLASHRANK_CACHE = {}
_UNSET = object()
PROJECT_QUERY_TERMS = {
    "hermes",
    "openclaw",
    "autoresearchclaw",
    "telegram",
    "roadmap",
    "bitacora",
    "memoria",
    "memory",
    "bibliotecario",
    "wiki",
    "obsidian",
    "skill",
    "agent",
    "agents",
    "agente",
    "soul",
    "codex",
    "gateway",
    "embedding",
    "embeddings",
}
BIBLIOTECA_PREFIX = os.environ.get("HMK_LIBRARY_CORPUS_PREFIX", "").strip()
META_PATH_PREFIXES = [str(WORKSPACE_ROOT / "docs")]
if BASE_DIR is not None:
    META_PATH_PREFIXES.append(str(BASE_DIR))
if HERMES_HOME is not None:
    META_PATH_PREFIXES.append(str(HERMES_HOME))
if LEGACY_ROOT:
    META_PATH_PREFIXES.append(LEGACY_ROOT)
META_EXACT_PATHS = {
    str(WORKSPACE_ROOT / "AGENTS.md"),
    str(WORKSPACE_ROOT / "bitacora.md"),
}

DEFAULT_SHELVES = {
    "identity": "Identity, principles, and highest-priority constraints",
    "state": "Current operating state and live context",
    "plans": "Plans, roadmap, architecture, backlog, and decisions",
    "episodes": "Chronological log and episodic memory",
    "library": "Distilled notes and reusable knowledge",
    "evidence": "Source documents, reports, and raw traces",
    # Minecraft-scoped shelves (v3.5+) — kept disjoint from the general
    # shelves so retrieval can filter by --shelf without contaminating
    # CLI/Telegram conversation memory with in-game noise.
    "mc-episodic": "Minecraft world events: what happened, who did what, when",
    "mc-social": "Minecraft social facts about other players/bots (alliances, conflicts, preferences)",
    "mc-skills": "Minecraft skills, playbooks, recipes, and patterns learned in-game",
    "mc-places": "Minecraft notable locations: base, mine, farm, danger zones, marks",
}


def _parse_csv(value):
    """Parse a CSV string into a list of trimmed non-empty strings.
    Accepts None, empty string, list, or already-parsed list."""
    if not value:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x).strip()]
    return [s.strip() for s in str(value).split(",") if s.strip()]


def _filter_clauses_and_params(shelves=None, exclude_shelves=None,
                               tags=None, exclude_tags=None,
                               engram_types=None, record_uids=None,
                               shelf_table_alias="s", chapter_table_alias="c"):
    """Build SQL WHERE clauses and params for shelf/tag filters.

    Args expected as list/CSV-string. Returns (clauses_list, params_list).
    Empty inputs → empty clauses/params (no filter applied).

    Tag filter uses JSON1 (json_each on tags_json) for exact-match against
    individual tag values — NOT substring LIKE on the JSON blob (which would
    falsely match e.g. 'mc' inside 'mcp')."""
    clauses = []
    params = []
    if record_uids is not None:
        if not isinstance(record_uids, (list, tuple)) or any(not isinstance(uid, str) for uid in record_uids):
            raise ValueError('record_uids must be an explicit list or None')
        clauses.append(f"{chapter_table_alias}.record_uid IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(record_uids))
    sh_in = _parse_csv(shelves)
    sh_out = _parse_csv(exclude_shelves)
    tg_in = _parse_csv(tags)
    tg_out = _parse_csv(exclude_tags)
    if sh_in:
        placeholders = ",".join("?" * len(sh_in))
        clauses.append(f"{shelf_table_alias}.name IN ({placeholders})")
        params.extend(sh_in)
    if sh_out:
        placeholders = ",".join("?" * len(sh_out))
        clauses.append(f"{shelf_table_alias}.name NOT IN ({placeholders})")
        params.extend(sh_out)
    if tg_in:
        placeholders = ",".join("?" * len(tg_in))
        clauses.append(
            f"EXISTS (SELECT 1 FROM json_each({chapter_table_alias}.tags_json) "
            f"WHERE value IN ({placeholders}))"
        )
        params.extend(tg_in)
    if tg_out:
        placeholders = ",".join("?" * len(tg_out))
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM json_each({chapter_table_alias}.tags_json) "
            f"WHERE value IN ({placeholders}))"
        )
        params.extend(tg_out)
    et_in = _parse_csv(engram_types)
    if et_in:
        placeholders = ",".join("?" * len(et_in))
        clauses.append(f"{chapter_table_alias}.engram_type IN ({placeholders})")
        params.extend(et_in)
    return clauses, params

BOOTSTRAP_DOCS_ENV = os.environ.get("HMK_BOOTSTRAP_DOCS_JSON", "").strip()


def now_ts():
    return int(time.time())


def ensure_dirs():
    for name in ["identity", "state", "plans", "episodes", "library", "evidence", "index"]:
        (BASE_DIR / name).mkdir(parents=True, exist_ok=True)


def load_bootstrap_docs():
    if not BOOTSTRAP_DOCS_ENV:
        return []
    path = Path(BOOTSTRAP_DOCS_ENV).expanduser()
    if not path.exists():
        raise SystemExit(f"bootstrap docs json not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    docs = []
    for item in data:
        docs.append(
            (
                item["path"],
                item["shelf"],
                item["title"],
                item.get("tags", []),
            )
        )
    return docs


_READ_CONNECTION = ContextVar('hmk_read_connection', default=None)


class _ReadConnection:
    """Borrow one read transaction across existing helpers that call close()."""
    def __init__(self, connection):
        self.connection = connection

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def close(self):
        pass


def _one_moment(con):
    """What the next reads say is of one moment, also outside a read scope."""
    if not con.in_transaction:
        con.execute('BEGIN')


@contextmanager
def read_scope(database):
    """Read an existing initialized canon consistently, without migration/touches.

    Call non-touching APIs inside this scope. Accidental writes fail in SQLite;
    configuration and callers outside this scope retain their normal connections.
    """
    path = Path(database)
    if path.is_symlink() or not path.is_file():
        raise ValueError('read scope needs an existing regular SQLite file')
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA query_only=ON')
    con.execute('BEGIN')
    token = _READ_CONNECTION.set(_ReadConnection(con))
    try:
        yield
    finally:
        _READ_CONNECTION.reset(token)
        con.close()


def connect():
    if _READ_CONNECTION.get() is not None:
        return _READ_CONNECTION.get()
    _require_config("opening the library DB")
    ensure_dirs()
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def migrate_add_embedding_bin(con):
    """Additive migration: add embedding_bin BLOB column if missing."""
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='chapter_embeddings'"
    ).fetchone()
    if not row:
        return
    columns = con.execute("PRAGMA table_info(chapter_embeddings)").fetchall()
    column_names = {col["name"] for col in columns}
    if "embedding_bin" not in column_names:
        con.execute("ALTER TABLE chapter_embeddings ADD COLUMN embedding_bin BLOB")
        con.commit()


def migrate_add_embed_disabled(con):
    """v3.9.0: add embed_disabled + embed_disable_reason to chapters."""
    columns = {col["name"] for col in con.execute("PRAGMA table_info(chapters)").fetchall()}
    if "embed_disabled" not in columns:
        con.execute("ALTER TABLE chapters ADD COLUMN embed_disabled INTEGER NOT NULL DEFAULT 0")
    if "embed_disable_reason" not in columns:
        con.execute("ALTER TABLE chapters ADD COLUMN embed_disable_reason TEXT")


def migrate_embedding_table(con):
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='chapter_embeddings'"
    ).fetchone()
    if not row:
        return

    columns = con.execute("PRAGMA table_info(chapter_embeddings)").fetchall()
    pk_columns = [col["name"] for col in columns if col["pk"]]
    needs_migration = pk_columns == ["chapter_id"]
    temp_exists = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='chapter_embeddings_new'"
    ).fetchone()
    if not needs_migration:
        if temp_exists:
            con.execute("DROP TABLE chapter_embeddings_new")
        con.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_chapter_embeddings_provider_model
            ON chapter_embeddings(provider, model)
            """
        )
        return

    if temp_exists:
        con.execute("DROP TABLE chapter_embeddings_new")

    con.executescript(
        """
        CREATE TABLE chapter_embeddings_new (
          chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          provider TEXT NOT NULL,
          model TEXT NOT NULL,
          input_text_hash TEXT NOT NULL,
          dims INTEGER NOT NULL,
          embedding_json TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          PRIMARY KEY (chapter_id, provider, model)
        );

        INSERT INTO chapter_embeddings_new(
          chapter_id, provider, model, input_text_hash, dims, embedding_json, created_at, updated_at
        )
        SELECT
          chapter_id, provider, model, input_text_hash, dims, embedding_json, created_at, updated_at
        FROM chapter_embeddings;

        DROP TABLE chapter_embeddings;
        ALTER TABLE chapter_embeddings_new RENAME TO chapter_embeddings;
        CREATE INDEX idx_chapter_embeddings_provider_model
        ON chapter_embeddings(provider, model);
        """
    )


DAIMON_PROJECTION_SCHEMA_VERSION = 1


def migrate_daimon_projection(con, fault_hook=None):
    """Atomically install the disposable Daimon projection schema."""
    existing = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='daimon_projection_schema'"
    ).fetchone()
    if existing:
        row = con.execute(
            "SELECT schema_version FROM daimon_projection_schema WHERE singleton=1"
        ).fetchone()
        if row is not None and row["schema_version"] != DAIMON_PROJECTION_SCHEMA_VERSION:
            raise RuntimeError(
                f"unsupported Daimon projection schema version: {row['schema_version']}"
            )
    statements = (
        """CREATE TABLE IF NOT EXISTS daimon_projection_namespaces (
          namespace_id TEXT PRIMARY KEY, source_instance TEXT NOT NULL,
          subject_me_id TEXT NOT NULL, projector_id TEXT NOT NULL,
          projector_version TEXT NOT NULL, accepted_checkpoint_sequence INTEGER NOT NULL,
          accepted_checkpoint_hash TEXT NOT NULL, generation INTEGER NOT NULL,
          current_manifest_hash TEXT NOT NULL,
          UNIQUE(source_instance, subject_me_id, projector_id, projector_version))""",
        """CREATE TABLE IF NOT EXISTS daimon_projection_schema (
          singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS daimon_projections (
          projection_id TEXT PRIMARY KEY,
          namespace_id TEXT NOT NULL REFERENCES daimon_projection_namespaces(namespace_id),
          memory_id TEXT NOT NULL, author_me_id TEXT NOT NULL, category TEXT NOT NULL,
          head_event_id TEXT NOT NULL, head_event_hash TEXT NOT NULL,
          head_sequence INTEGER NOT NULL, statement_hash TEXT NOT NULL,
          statement_length INTEGER NOT NULL, statement_media_type TEXT NOT NULL,
          classification TEXT NOT NULL, source_checkpoint_sequence INTEGER NOT NULL,
          source_checkpoint_hash TEXT NOT NULL,
          active INTEGER NOT NULL CHECK(active IN (0, 1)),
          chapter_id INTEGER UNIQUE REFERENCES chapters(id) ON DELETE RESTRICT,
          UNIQUE(namespace_id, memory_id))""",
        """CREATE TABLE IF NOT EXISTS daimon_projection_history (
          receipt_id TEXT PRIMARY KEY, projection_id TEXT NOT NULL,
          request_hash TEXT NOT NULL, operation TEXT NOT NULL, receipt_json TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS daimon_projection_idempotency (
          idempotency_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
          receipt_json TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS daimon_projection_rebuilds (
          plan_id TEXT PRIMARY KEY, plan_hash TEXT NOT NULL, receipt_json TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_daimon_projection_namespace ON daimon_projections(namespace_id, memory_id)",
        "CREATE INDEX IF NOT EXISTS idx_daimon_projection_head ON daimon_projections(head_event_id, head_event_hash)",
    )
    try:
        con.execute("BEGIN IMMEDIATE")
        for index, statement in enumerate(statements):
            con.execute(statement)
            if fault_hook is not None:
                fault_hook(index)
        con.execute(
            "INSERT OR IGNORE INTO shelves(name, description) VALUES(?, ?)",
            (
                "daimon-projection",
                "Disposable Matrix-authored personal-memory retrieval projections",
            ),
        )
        con.execute(
            "INSERT OR IGNORE INTO daimon_projection_schema(singleton, schema_version) VALUES(1, ?)",
            (DAIMON_PROJECTION_SCHEMA_VERSION,),
        )
        columns = {
            row["name"] for row in con.execute("PRAGMA table_info(daimon_projections)")
        }
        required = {
            "projection_id", "namespace_id", "memory_id", "author_me_id", "category",
            "head_event_id", "head_event_hash", "head_sequence", "statement_hash",
            "statement_length", "statement_media_type", "classification",
            "source_checkpoint_sequence", "source_checkpoint_hash", "active", "chapter_id",
        }
        if not required.issubset(columns):
            raise RuntimeError("incompatible Daimon projection table")
        con.commit()
    except Exception:
        if con.in_transaction:
            con.rollback()
        raise


def init_db():
    if _READ_CONNECTION.get() is not None:
        return  # Explicit readers require an already initialized schema.
    _require_config("initializing the library DB")
    con = connect()
    columns = {r[1] for r in con.execute('PRAGMA table_info(chapters)')}
    native_columns = {'record_uid', 'revision', 'source_metadata_json', 'engram_type',
                      'event_ts', 'actor', 'location_json', 'embed_disabled', 'embed_disable_reason'}
    embedding_columns = {r[1] for r in con.execute('PRAGMA table_info(chapter_embeddings)')}
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    needs_migration = (not native_columns.issubset(columns)
                       or not {'provider','model','embedding_bin'}.issubset(embedding_columns)
                       or not {'chapter_revisions', 'daimon_projection_schema'}.issubset(tables))
    if columns and needs_migration and con.execute('SELECT 1 FROM chapters LIMIT 1').fetchone():
        from sqlite_snapshot import verified_snapshot
        try:
            verified_snapshot(DB_PATH, f'{DB_PATH}.bak.preupgrade.{time.time_ns()}')
        except BaseException:
            con.close()
            raise
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS shelves (
          id INTEGER PRIMARY KEY,
          name TEXT UNIQUE NOT NULL,
          description TEXT
        );

        CREATE TABLE IF NOT EXISTS books (
          id INTEGER PRIMARY KEY,
          shelf_id INTEGER NOT NULL REFERENCES shelves(id),
          slug TEXT NOT NULL,
          title TEXT NOT NULL,
          source_path TEXT,
          source_kind TEXT NOT NULL DEFAULT 'file',
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          UNIQUE(shelf_id, slug)
        );

        CREATE TABLE IF NOT EXISTS chapters (
          id INTEGER PRIMARY KEY,
          book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
          ordinal INTEGER NOT NULL DEFAULT 1,
          title TEXT,
          spr TEXT NOT NULL,
          raw TEXT NOT NULL,
          tokens INTEGER NOT NULL DEFAULT 0,
          importance REAL NOT NULL DEFAULT 0.5,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          last_access INTEGER,
          access_count INTEGER NOT NULL DEFAULT 0,
          tags_json TEXT NOT NULL DEFAULT '[]'
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS chapters_fts USING fts5(
          title, spr, raw, tags,
          content='',
          tokenize='unicode61'
        );

        CREATE TABLE IF NOT EXISTS chapter_links (
          id INTEGER PRIMARY KEY,
          src_chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          dst_chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          link_type TEXT NOT NULL,
          weight REAL NOT NULL DEFAULT 1.0,
          note TEXT,
          created_at INTEGER NOT NULL,
          UNIQUE(src_chapter_id, dst_chapter_id, link_type)
        );

        CREATE TABLE IF NOT EXISTS queries_log (
          id INTEGER PRIMARY KEY,
          query_text TEXT NOT NULL,
          budget_tokens INTEGER NOT NULL,
          result_count INTEGER NOT NULL,
          null_retrieval INTEGER NOT NULL,
          details_json TEXT NOT NULL,
          created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chapter_embeddings (
          chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          provider TEXT NOT NULL,
          model TEXT NOT NULL,
          input_text_hash TEXT NOT NULL,
          dims INTEGER NOT NULL,
          embedding_json TEXT NOT NULL,
          embedding_bin BLOB,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          PRIMARY KEY (chapter_id, provider, model)
        );

        CREATE TABLE IF NOT EXISTS link_suggestions (
          id INTEGER PRIMARY KEY,
          src_chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          dst_chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
          score REAL NOT NULL,
          status TEXT NOT NULL DEFAULT 'candidate',
          created_at INTEGER NOT NULL,
          reviewed_at INTEGER,
          reviewer_note TEXT,
          UNIQUE(src_chapter_id, dst_chapter_id)
        );

        CREATE INDEX IF NOT EXISTS idx_chapter_embeddings_provider_model
        ON chapter_embeddings(provider, model);
        """
    )
    migrate_embedding_table(con)
    migrate_add_embedding_bin(con)
    migrate_add_embed_disabled(con)
    con.commit()
    try:
        native_records.ensure_schema(con, DB_PATH, snapshot=False)
        migrate_daimon_projection(con)
    except Exception:
        con.close()
        raise
    for name, description in DEFAULT_SHELVES.items():
        con.execute(
            "INSERT OR IGNORE INTO shelves(name, description) VALUES(?, ?)",
            (name, description),
        )
    con.commit()
    con.close()


def slugify(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    slug = re.sub(r"[\W_]+", "-", normalized).strip("-")
    return slug or "item-" + hashlib.sha256(text.encode()).hexdigest()[:16]


def token_estimate(text):
    return max(1, math.ceil(len(text.split()) * 1.35))


def normalize_text(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _attach_daimon_origin(row):
    """Expose projection provenance explicitly and remove join-only columns."""
    fields = {
        "projection_id": "daimon_projection_id",
        "namespace_id": "daimon_namespace_id",
        "source_instance": "daimon_source_instance",
        "subject_me_id": "daimon_subject_me_id",
        "author_me_id": "daimon_author_me_id",
        "memory_id": "daimon_memory_id",
        "category": "daimon_category",
        "head_event_id": "daimon_head_event_id",
        "head_event_hash": "daimon_head_event_hash",
        "head_sequence": "daimon_head_sequence",
        "statement_hash": "daimon_statement_hash",
        "statement_media_type": "daimon_statement_media_type",
        "classification": "daimon_classification",
        "source_checkpoint_sequence": "daimon_source_checkpoint_sequence",
        "source_checkpoint_hash": "daimon_source_checkpoint_hash",
        "projector_id": "daimon_projector_id",
        "projector_version": "daimon_projector_version",
        "active": "daimon_active",
    }
    if row.get("daimon_projection_id") is None:
        row["origin"] = {"kind": row.get("source_kind") or "hmk-native"}
        source_metadata = json.loads(row.get("source_metadata_json") or "{}")
        if source_metadata:
            row["origin"]["source"] = source_metadata
    else:
        values = {output: row.get(source) for output, source in fields.items()}
        values["active"] = bool(values["active"])
        row["origin"] = {
            "kind": "daimon-projection",
            **values,
        }
    for source in fields.values():
        row.pop(source, None)


def simple_spr(text, max_lines=8):
    text = normalize_text(text)
    if not text:
        return "- empty"
    if len(text) <= 1500:
        return text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    bullets = []
    for line in lines:
        if line.startswith("#"):
            bullets.append(f"- heading: {line.lstrip('#').strip()}")
        elif line.startswith("- ") or line.startswith("* "):
            bullets.append(f"- {line[2:].strip()}")
        else:
            bullets.append(f"- {line[:140]}")
        if len(bullets) >= max_lines:
            break
    if not bullets:
        bullets = [f"- {text[:140]}"]
    return "\n".join(bullets) + "\n[Incomplete preview; expand full record or supply an authored summary.]"


def _qualify_support(row):
    """Version currency of known native supports, never factual corroboration."""
    from support_currency import references, check
    source = row.get('origin', {}).get('source', {})
    refs = references(source, row.get('source_kind'))
    if not refs:
        return
    con = connect()
    try:
        checks = check(con, refs)
        row['support_status'] = 'current' if all(check['status'] == 'current' for check in checks) else 'needs_reconciliation'
        row['support_checks'] = checks
    finally:
        con.close()


def shelf_id(con, shelf_name):
    row = con.execute("SELECT id FROM shelves WHERE name=?", (shelf_name,)).fetchone()
    if not row:
        raise SystemExit(f"shelf not found: {shelf_name}")
    return row["id"]


def upsert_book(con, shelf_name, title, source_path=None, source_kind="file", *, update_existing=True):
    if source_kind == "daimon-projection":
        raise SystemExit("Daimon projections require the versioned projection API")
    sid = shelf_id(con, shelf_name)
    slug = slugify(title)
    # Keep existing IDs/slugs when an older ASCII slug represents this title.
    row = con.execute(
        "SELECT id, title, source_kind FROM books WHERE shelf_id=? AND title=?",
        (sid, title),
    ).fetchone()
    if not row:
        row = con.execute(
            "SELECT id, title, source_kind FROM books WHERE shelf_id=? AND slug=?",
            (sid, slug),
        ).fetchone()
        if row and row["title"] != title:
            # Punctuation-equivalent titles can describe distinct records.
            suffix = hashlib.sha256(title.encode()).hexdigest()
            slug += "-" + suffix
            row = con.execute(
                "SELECT id, title, source_kind FROM books WHERE shelf_id=? AND slug=?",
                (sid, slug),
            ).fetchone()
            if row and row["title"] != title:
                raise SystemExit("book slug collision; existing record preserved")
    if row:
        if "daimon-projection" in {row["source_kind"], source_kind}:
            raise SystemExit(
                "projection-managed books cannot be changed through generic ingest"
            )
        if update_existing:
            con.execute(
                "UPDATE books SET title=?, source_path=?, source_kind=?, updated_at=? WHERE id=?",
                (title, source_path, source_kind, now_ts(), row["id"]),
            )
        return row["id"]
    cur = con.execute(
        """
        INSERT INTO books(shelf_id, slug, title, source_path, source_kind, created_at, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (sid, slug, title, source_path, source_kind, now_ts(), now_ts()),
    )
    return cur.lastrowid


def clear_book_chapters(con, book_id):
    protected = con.execute(
        """
        SELECT 1
        FROM books b
        LEFT JOIN chapters c ON c.book_id=b.id
        LEFT JOIN daimon_projections p ON p.chapter_id=c.id
        WHERE b.id=? AND (b.source_kind='daimon-projection' OR p.projection_id IS NOT NULL)
        LIMIT 1
        """,
        (book_id,),
    ).fetchone()
    if protected:
        raise SystemExit(
            "projection-managed chapters cannot be changed through generic ingest"
        )
    rows = con.execute(
        "SELECT id, title, spr, raw, tags_json FROM chapters WHERE book_id=?",
        (book_id,),
    ).fetchall()
    for row in rows:
        delete_chapter_fts(con, row)
    con.execute("DELETE FROM chapters WHERE book_id=?", (book_id,))


def insert_chapter_fts(con, chapter_id, title, spr, raw, tags_json):
    con.execute(
        "INSERT INTO chapters_fts(rowid, title, spr, raw, tags) VALUES (?, ?, ?, ?, ?)",
        (chapter_id, title or "", spr, raw, tags_json),
    )


def delete_chapter_fts(con, row):
    con.execute(
        """
        INSERT INTO chapters_fts(chapters_fts, rowid, title, spr, raw, tags)
        VALUES('delete', ?, ?, ?, ?, ?)
        """,
        (row["id"], row["title"] or "", row["spr"], row["raw"], row["tags_json"] or "[]"),
    )


def add_text(shelf_name, title, raw, tags=None, importance=0.5, source_path=None, source_kind=None, replace=True,
             engram_type=None, event_ts=None, actor=None, location=None, metadata=None, expected_revision=None, summary=None, _con=None, preserve_text=False,
             create_only=False):
    """Add a record to a shelf, or replace the single record of that title.

    With `create_only=True` the record is created only when the shelf holds no
    record of that title: the check and the insert share the writer's
    transaction, so a concurrent create of the same title is refused with a
    native record conflict and the existing record is left untouched."""
    if type(preserve_text) is not bool:
        raise ValueError("preserve_text must be a boolean")
    if type(create_only) is not bool:
        raise ValueError("create_only must be a boolean")
    if create_only and expected_revision is not None:
        raise ValueError("create_only creates a new record; it takes no expected revision")
    if preserve_text and (not isinstance(raw, str) or (summary is not None and not isinstance(summary, str))):
        raise ValueError("preserved memory text must be strings")
    if source_kind == "daimon-projection" or shelf_name == "daimon-projection":
        raise SystemExit("Daimon projections require the versioned projection API")
    own_connection = _con is None
    if own_connection:
        init_db()
    raw = raw if preserve_text else normalize_text(raw)
    tags = tags or []
    spr = (summary if preserve_text else normalize_text(summary)) if summary is not None else simple_spr(raw)
    if not spr and not preserve_text:
        raise ValueError("summary must not be empty")
    kind = engram_type or native_records.SHELF_TYPES.get(shelf_name, "semantic")
    if kind not in {"episodic", "semantic", "procedural"}:
        raise ValueError("invalid memory type")
    source_meta = native_records.metadata(metadata)
    if event_ts is not None and (not isinstance(event_ts, int) or isinstance(event_ts, bool)):
        raise ValueError("event_ts must be an integer timestamp or unknown")
    con = connect() if own_connection else _con
    try:
        if own_connection:
            con.execute("BEGIN IMMEDIATE")
        book_id = upsert_book(con, shelf_name, title, source_path=source_path, source_kind=source_kind or "text", update_existing=False)
        if create_only and con.execute("SELECT 1 FROM chapters WHERE book_id=? LIMIT 1", (book_id,)).fetchone():
            raise SystemExit("native record conflict: a record with this title is already on the shelf; existing record preserved")
        existing = con.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY ordinal,id", (book_id,)).fetchall() if replace else []
        if len(existing) > 1:
            raise SystemExit("multi-chapter replacement requires explicit chapter updates; existing history preserved")
        old = dict(existing[0]) if existing else None
        if expected_revision is not None and (old is None or old['revision'] != expected_revision):
            raise SystemExit("native revision conflict; existing record preserved")
        # Replacing an account preserves its ID, links and historical pre-image.
        if old:
            update_chapter(old['id'], content=raw, tags=tags, importance=importance,
                           engram_type=engram_type, event_ts=event_ts if event_ts is not None else _UNSET,
                           actor=actor if actor is not None else _UNSET,
                           location=location if location is not None else _UNSET,
                           metadata=metadata, expected_revision=old['revision'],
                           source_path=source_path if source_path is not None else _UNSET, source_kind=source_kind, summary=summary, _con=con, preserve_text=preserve_text)
            if own_connection:
                con.commit()
            return old['id']

        # v3.9.0 — determine embed_disabled from content scan + source kind
        embed_disabled = 0
        embed_disable_reason = None
        if source_kind in ("code", "config"):
            embed_disabled = 1
            embed_disable_reason = f"source_kind={source_kind}"
        if embed_disabled == 0 and scan_content_for_secrets:
            secret_reason = scan_content_for_secrets(f'{title}\n{spr}\n{raw}')
            if secret_reason:
                embed_disabled = 1
                embed_disable_reason = secret_reason

        cur = con.execute(
            """
            INSERT INTO chapters(book_id, ordinal, title, spr, raw, tokens, importance, created_at, updated_at, tags_json, embed_disabled, embed_disable_reason,record_uid,engram_type,event_ts,actor,location_json,source_metadata_json)
            VALUES(?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,?,?,?,?,?,?)
            """,
            (
                book_id,
                title,
                spr,
                raw,
                token_estimate(raw),
                float(importance),
                now_ts(),
                now_ts(),
                json.dumps(tags),
                embed_disabled,
                embed_disable_reason,
                str(uuid.uuid4()), kind, event_ts, actor,
                json.dumps(location) if location is not None else None,
                json.dumps(source_meta, ensure_ascii=False),
            ),
        )
        chapter_id = cur.lastrowid
        insert_chapter_fts(con, chapter_id, title, spr, raw, json.dumps(tags))
        if own_connection:
            con.commit()
        return chapter_id

    finally:
        if own_connection:
            con.close()


def create_text(shelf_name, title, raw, **fields):
    """Create-if-absent with a committed receipt.

    One `BEGIN IMMEDIATE` transaction checks that the shelf holds no record of
    `title`, inserts it and reads back its immutable `record_uid` and revision
    before committing, so the receipt names exactly the record this call
    committed. A record of that title already present (including one committed
    by a concurrent writer) raises a native record conflict and changes nothing."""
    for key in ('_con', 'create_only', 'expected_revision'):
        if key in fields:
            raise ValueError(f"create_text does not take {key}")
    init_db()
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        chapter_id = add_text(shelf_name, title, raw, create_only=True, _con=con, **fields)
        row = con.execute(
            "SELECT id, record_uid, revision, title, embed_disabled, embed_disable_reason FROM chapters WHERE id=?",
            (chapter_id,),
        ).fetchone()
        con.commit()
    finally:
        con.close()
    return {"chapter_id": row["id"], "record_uid": row["record_uid"], "revision": row["revision"],
            "shelf": shelf_name, "title": row["title"], "created": True,
            "embed_disabled": row["embed_disabled"], "embed_disable_reason": row["embed_disable_reason"]}


def written_once(con, shelf_name, raw, source_meta):
    """The record this source event already wrote, or None; one that differs, or more than one, is a
    native record conflict. Reads only: the one comparison of `create_once` and `check_once`."""
    event = source_meta.get('source_event_id')
    if not event:
        raise ValueError("a record written once needs a source_event_id")
    # The event as the record carries it now, or as its first revision carried it (an
    # update may have changed or removed it since): either way it is that record.
    rows = con.execute(
        "SELECT c.*, s.name AS shelf FROM chapters c JOIN books b ON b.id=c.book_id "
        "JOIN shelves s ON s.id=b.shelf_id WHERE json_extract(CASE WHEN json_valid(c.source_metadata_json) "
        "THEN c.source_metadata_json ELSE '{}' END, '$.source_event_id')=? OR c.record_uid IN ("
        "SELECT record_uid FROM chapter_revisions WHERE revision=1 AND json_extract(CASE WHEN "
        "json_valid(snapshot_json) AND json_valid(json_extract(snapshot_json, '$.source_metadata_json')) "
        "THEN json_extract(snapshot_json, '$.source_metadata_json') ELSE '{}' END, '$.source_event_id')=?)",
        (event, event)).fetchall()
    if len(rows) > 1:
        raise SystemExit(f"native record conflict: {len(rows)} records carry this source event; existing records preserved")
    if not rows:
        return None
    current = rows[0]
    first = dict(current)
    if current['revision'] != 1:
        archived = con.execute("SELECT snapshot_json FROM chapter_revisions WHERE record_uid=? AND revision=1",
                               (current['record_uid'],)).fetchone()
        first = json.loads(archived[0]) if archived else None
    try:
        same = first is not None and (first['shelf'] == shelf_name and first['raw'] == normalize_text(raw)
                                      and json.loads(first['source_metadata_json'] or '{}') == source_meta)
    except (KeyError, TypeError, ValueError):
        same = False
    if not same:
        raise SystemExit("native record conflict: the record of this source event was written differently; "
                         "existing record preserved")
    return current


def check_once(shelf_name, raw, *, metadata):
    """What `create_once` would find, without writing: the receipt of the record it would acknowledge,
    or `written: False`. The same native record conflict when the record was written differently."""
    source_meta = native_records.metadata(metadata)
    _require_config("reading the library DB")
    with read_scope(Path(DB_PATH).resolve()):
        row = written_once(connect(), shelf_name, raw, source_meta)
        if row is None:
            return {"written": False}
        return {"written": True, "chapter_id": row["id"], "record_uid": row["record_uid"],
                "revision": row["revision"], "shelf": shelf_name, "title": row["title"]}


def create_once(shelf_name, title, raw, *, metadata, **fields):
    """Write a record once per source event, with a receipt; titles may repeat.

    One `BEGIN IMMEDIATE` transaction looks up, exactly, the records whose metadata carries this
    `source_event_id`, now or in its first revision. None: the record is created (another record's title is no obstacle). One,
    whose first revision (the write itself, from its history when it was corrected since) has
    this shelf, text and metadata: acknowledged, whatever later revisions changed; the receipt
    names its current title and revision. One that differs, or more than one: a native record
    conflict, and nothing changes. The title is not part of the identity."""
    for key in ('_con', 'create_only', 'expected_revision', 'replace', 'preserve_text'):
        if key in fields:
            raise ValueError(f"create_once does not take {key}")
    source_meta = native_records.metadata(metadata)
    if not source_meta.get('source_event_id'):
        raise ValueError("create_once needs a source_event_id")
    init_db()
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        current = written_once(con, shelf_name, raw, source_meta)
        if current is not None:
            chapter_id, created = current['id'], False
        else:
            chapter_id = add_text(shelf_name, title, raw, metadata=metadata, replace=False, _con=con, **fields)
            created = True
        row = con.execute("SELECT id, record_uid, revision, title FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        con.commit()
    finally:
        con.close()
    return {"chapter_id": row["id"], "record_uid": row["record_uid"], "revision": row["revision"],
            "shelf": shelf_name, "title": row["title"], "created": created}


def add_file(path, shelf_name, title=None, tags=None, importance=0.5, replace=True):
    p = Path(path)

    # v3.9.0 — file-level blocking via corpus policy
    if should_block_file:
        blocked, reason = should_block_file(path)
        if blocked:
            raise SystemExit(f"ERROR: file blocked by corpus policy: {reason}")

    raw = p.read_text(encoding="utf-8", errors="replace")

    # v3.9.0 — classify by extension for selective embedding
    kind = "file"
    if classify_source_kind:
        kind = classify_source_kind(path)

    return add_text(
        shelf_name=shelf_name,
        title=title or p.stem,
        raw=raw,
        tags=tags or [],
        importance=importance,
        source_path=str(p),
        source_kind=kind,
        replace=replace,
    )


def cosine_similarity(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def read_env_key(name):
    if name in os.environ:
        return os.environ[name]
    # v3.0: HERMES_ENV_PATH may be None if neither HMK_ENV_FILE nor
    # HMK_HERMES_HOME / HERMES_HOME are set. In that case, fall back to
    # env-only lookup (above) and return None.
    if HERMES_ENV_PATH is not None and HERMES_ENV_PATH.exists():
        for line in HERMES_ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return None


def default_embed_provider():
    return (read_env_key("HERMES_EMBED_PROVIDER") or DEFAULT_EMBED_PROVIDER).strip().lower()


def default_embed_model(provider=None):
    provider = (provider or default_embed_provider()).strip().lower()
    generic = read_env_key("HERMES_EMBED_MODEL")
    specific = read_env_key(f"HERMES_EMBED_{provider.upper()}_MODEL")
    return generic or specific or DEFAULT_EMBED_MODELS.get(provider, DEFAULT_EMBED_MODELS["nvidia"])


def default_embed_output_dimensionality(provider=None):
    provider = (provider or default_embed_provider()).strip().lower()
    generic = read_env_key("HERMES_EMBED_OUTPUT_DIMS")
    specific = read_env_key(f"HERMES_EMBED_{provider.upper()}_OUTPUT_DIMS")
    raw = generic or specific
    if raw:
        try:
            return int(raw)
        except ValueError as exc:
            raise SystemExit(f"invalid embedding output dimensionality: {raw}") from exc
    return DEFAULT_EMBED_OUTPUT_DIMS.get(provider)


def normalize_embed_provider(provider=None):
    return (provider or default_embed_provider()).strip().lower()


def normalize_embed_model(provider=None, model=None):
    provider = normalize_embed_provider(provider)
    return model or default_embed_model(provider)


def google_task_type(input_type):
    return "RETRIEVAL_QUERY" if input_type == "query" else "RETRIEVAL_DOCUMENT"


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def embed_input_text(row):
    raw = normalize_text(row["raw"] or "")
    spr = normalize_text(row["spr"] or "")
    title = row["title"] or row.get("book_title") or ""
    body = raw[:5000]
    return f"title: {title}\n\nspr:\n{spr}\n\nbody:\n{body}".strip()


def embed_texts_nvidia(texts, input_type="passage", model=None):
    import urllib.request

    model = normalize_embed_model("nvidia", model)
    api_key = read_env_key("NVIDIA_API_KEY")
    if not api_key:
        raise EmbeddingBackendError("missing NVIDIA_API_KEY")
    payload = json.dumps(
        {
            "model": model,
            "input": texts,
            "input_type": input_type,
            "encoding_format": "float",
            "truncate": "NONE",
        }
    ).encode()
    req = urllib.request.Request(
        "https://integrate.api.nvidia.com/v1/embeddings",
        data=payload,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode())
    data = body.get("data", [])
    if len(data) != len(texts):
        raise EmbeddingBackendError(
            f"unexpected embedding response size: expected {len(texts)}, got {len(data)}"
        )
    return [item["embedding"] for item in data]


def embed_texts_google(texts, input_type="passage", model=None, output_dimensionality=None):
    import urllib.request

    model = normalize_embed_model("google", model)
    api_key = read_env_key("GEMINI_API_KEY") or read_env_key("GOOGLE_API_KEY")
    if not api_key:
        raise EmbeddingBackendError("missing GEMINI_API_KEY or GOOGLE_API_KEY")

    model_resource = model if model.startswith("models/") else f"models/{model}"
    requests = []
    for text in texts:
        item = {
            "model": model_resource,
            "content": {"parts": [{"text": text}]},
            "taskType": google_task_type(input_type),
        }
        if output_dimensionality:
            item["outputDimensionality"] = int(output_dimensionality)
        requests.append(item)

    payload = json.dumps({"requests": requests}).encode()
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/{model_resource}:batchEmbedContents",
        data=payload,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = json.loads(resp.read().decode())
    data = body.get("embeddings", [])
    if len(data) != len(texts):
        raise EmbeddingBackendError(
            f"unexpected google embedding response size: expected {len(texts)}, got {len(data)}"
        )
    vectors = []
    for item in data:
        values = item.get("values")
        if values is None:
            raise EmbeddingBackendError("google embedding response missing values")
        vectors.append(values)
    return vectors


def embed_texts_local(texts, input_type="passage", model=None):
    model = normalize_embed_model("local", model)
    device = (read_env_key("HERMES_EMBED_DEVICE") or "cuda").strip().lower()
    try:
        from sentence_transformers import SentenceTransformer
    except Exception as exc:
        raise EmbeddingBackendError(
            "local embedding backend unavailable: install a compatible sentence-transformers stack first"
        ) from exc

    cache_key = (model, device)
    if cache_key not in LOCAL_MODEL_CACHE:
        LOCAL_MODEL_CACHE[cache_key] = SentenceTransformer(model, device=device)
    encoder = LOCAL_MODEL_CACHE[cache_key]

    prepared = texts
    model_lower = model.lower()
    if "e5" in model_lower or "bge" in model_lower:
        prefix = "query: " if input_type == "query" else "passage: "
        prepared = [prefix + text for text in texts]

    vectors = encoder.encode(prepared, normalize_embeddings=True, convert_to_numpy=True)
    return [list(map(float, row.tolist())) for row in vectors]


def embed_texts_model2vec(texts, input_type="passage", model=None):
    """Static embeddings via Model2Vec (CPU-only, no torch in hot path).
    Returns list of float vectors. Default model: minishlab/potion-retrieval-32M.
    No prefix scheme (potion models don't expect query/passage tokens)."""
    model = normalize_embed_model("model2vec", model)
    try:
        from model2vec import StaticModel
    except Exception as exc:
        raise EmbeddingBackendError(
            "model2vec backend unavailable: pip install model2vec (CPU-only static embeddings)"
        ) from exc
    cache_key = (model,)
    if cache_key not in MODEL2VEC_CACHE:
        MODEL2VEC_CACHE[cache_key] = StaticModel.from_pretrained(model)
    encoder = MODEL2VEC_CACHE[cache_key]
    vectors = encoder.encode(texts, show_progress_bar=False)
    return [list(map(float, row.tolist())) for row in vectors]


def embed_texts(provider, texts, input_type="passage", model=None, output_dimensionality=None):
    provider = normalize_embed_provider(provider)
    model = normalize_embed_model(provider, model)
    try:
        if provider == "nvidia":
            return embed_texts_nvidia(texts, input_type=input_type, model=model)
        if provider == "google":
            return embed_texts_google(
                texts,
                input_type=input_type,
                model=model,
                output_dimensionality=output_dimensionality,
            )
        if provider == "local":
            return embed_texts_local(texts, input_type=input_type, model=model)
        if provider == "model2vec":
            return embed_texts_model2vec(texts, input_type=input_type, model=model)
        raise EmbeddingBackendError(f"unsupported embedding provider: {provider}")

    except EmbeddingBackendError:
        raise
    except Exception as exc:
        # Provider/network/model failures are a typed backend outage. Preserve
        # the cause privately; public retrieval diagnostics never echo endpoints
        # or credentials that an HTTP error might contain.
        raise EmbeddingBackendError('embedding backend operation failed') from exc


def quantize_binary(vector):
    """Quantize a float32 vector to bit-packed bytes by sign.
    bit i = 1 iff vector[i] >= 0. Returns ceil(dim/8) bytes."""
    dim = len(vector)
    out = bytearray((dim + 7) // 8)
    for i, v in enumerate(vector):
        if v >= 0.0:
            out[i >> 3] |= 1 << (i & 7)
    return bytes(out)


def hamming_distance(a, b):
    """Hamming distance between two equal-length bytes objects (popcount of XOR).
    Pure Python; for ~50k chapter scans this is fine. If perf becomes an issue
    later, replace with numpy uint8 view + bit-count."""
    if len(a) != len(b):
        return max(len(a), len(b)) * 8
    return sum(bin(x ^ y).count("1") for x, y in zip(a, b))


def cosine_similarity_packed(query_vec, passage_vec):
    """Float32 cosine similarity (rescore stage after binary ANN)."""
    return cosine_similarity(query_vec, passage_vec)


def flashrank_rerank(query, passages, model_name=None, cache_dir=None, top_k=None):
    """Rerank passages with FlashRank cross-encoder. Each passage must be a dict
    with at least 'id' and 'text' keys. Returns list of dicts with added 'score'
    and ordered desc by score. If FlashRank is not installed or load fails,
    returns passages unchanged.
    """
    model_name = (model_name or os.environ.get("HERMES_RERANK_MODEL")
                  or "ms-marco-TinyBERT-L-2-v2")
    cache_dir = cache_dir or os.environ.get("HERMES_RERANK_CACHE_DIR") or "/tmp/flashrank-cache"
    try:
        from flashrank import Ranker, RerankRequest
    except Exception:
        return passages
    cache_key = (model_name, cache_dir)
    if cache_key not in FLASHRANK_CACHE:
        try:
            FLASHRANK_CACHE[cache_key] = Ranker(model_name=model_name, cache_dir=cache_dir)
        except Exception as exc:
            sys.stderr.write(f"flashrank load failed: {exc} — falling back to no-rerank\n")
            FLASHRANK_CACHE[cache_key] = None
    ranker = FLASHRANK_CACHE[cache_key]
    if ranker is None:
        return passages
    try:
        req = RerankRequest(query=query, passages=passages)
        ranked = ranker.rerank(req)
    except Exception as exc:
        sys.stderr.write(f"flashrank rerank failed: {exc} — falling back to no-rerank\n")
        return passages
    if top_k:
        return ranked[:top_k]
    return ranked


def rerank_provider_default():
    """env-controlled rerank provider. flashrank|none. Default: flashrank if
    installed, else none."""
    explicit = (os.environ.get("HERMES_RERANK_PROVIDER") or "").strip().lower()
    if explicit:
        return explicit
    if importlib.util.find_spec("flashrank") is not None:
        return "flashrank"
    return "none"


def embeddings_runtime_config(provider=None, model=None):
    provider = normalize_embed_provider(provider)
    model = normalize_embed_model(provider, model)
    return {
        "provider": provider,
        "model": model,
        "output_dimensionality": default_embed_output_dimensionality(provider),
    }


def embeddings_capabilities():
    return {
        "default_provider": default_embed_provider(),
        "default_model": default_embed_model(),
        "rerank_provider": rerank_provider_default(),
        "providers": {
            "nvidia": {
                "configured": bool(read_env_key("NVIDIA_API_KEY")),
                "default_model": default_embed_model("nvidia"),
            },
            "google": {
                "configured": bool(read_env_key("GEMINI_API_KEY") or read_env_key("GOOGLE_API_KEY")),
                "default_model": default_embed_model("google"),
                "default_output_dimensionality": default_embed_output_dimensionality("google"),
            },
            "local": {
                "configured": bool(importlib.util.find_spec("sentence_transformers")),
                "default_model": default_embed_model("local"),
            },
            "model2vec": {
                "configured": bool(importlib.util.find_spec("model2vec")),
                "default_model": default_embed_model("model2vec"),
                "default_output_dimensionality": default_embed_output_dimensionality("model2vec"),
            },
        },
    }


def upsert_embedding(con, chapter_id, provider, model, source_text, vector):
    now = now_ts()
    binary = quantize_binary(vector)
    con.execute(
        """
        INSERT INTO chapter_embeddings(chapter_id, provider, model, input_text_hash, dims, embedding_json, embedding_bin, created_at, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chapter_id, provider, model) DO UPDATE SET
          provider=excluded.provider,
          model=excluded.model,
          input_text_hash=excluded.input_text_hash,
          dims=excluded.dims,
          embedding_json=excluded.embedding_json,
          embedding_bin=excluded.embedding_bin,
          updated_at=excluded.updated_at
        """,
        (
            chapter_id,
            provider,
            model,
            text_hash(source_text),
            len(vector),
            json.dumps(vector),
            binary,
            now,
            now,
        ),
    )


def tokenize_query(query):
    normalized = unicodedata.normalize("NFKC", query).casefold()
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


QUERY_STOP_WORDS = set('a an the of for to in on at by and or is was were be do does did you we i it that this who what when where how remember recall once something el la los las un una de del para por en al y o es era fue se te me nos que quien quién como cómo cuando cuándo dónde recuerdas recordar acordás algo esa ese'.split())


def query_cues(query):
    tokens = tokenize_query(query)
    cues = [token for token in tokens if token not in QUERY_STOP_WORDS]
    return cues or tokens


def fts_query_string(query):
    toks = query_cues(query)
    if not toks:
        return '""'
    return " OR ".join(f"\"{tok}\"" for tok in toks)


def text_overlap_score(query, row):
    row = dict(row)
    query_tokens = set(query_cues(query))
    if not query_tokens:
        return 0.0
    title_text = " ".join(
        [
            row.get("title") or "",
            row.get("book_title") or "",
            row.get("tags_json") or "",
        ]
    )
    haystack = " ".join(
        [
            title_text,
            row.get("shelf") or "",
            row.get("spr") or "",
            row.get("raw") or "",
        ]
    )
    # Match tokens as FTS does, including diacritics, rather than substrings
    # (e.g. "Mara" must not count as a hit on "Marathon").
    fold = lambda text: "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    query_tokens = {fold(t) for t in query_tokens}
    haystack_tokens = {fold(t) for t in tokenize_query(haystack)}
    title_tokens = {fold(t) for t in tokenize_query(title_text)}
    hit_count = len(query_tokens & haystack_tokens)
    title_hits = len(query_tokens & title_tokens)
    base = hit_count / max(1, len(query_tokens))
    title_boost = min(0.35, title_hits * 0.12)
    return min(1.0, base + title_boost)


def is_project_query(query):
    return bool(set(tokenize_query(query)) & PROJECT_QUERY_TERMS)


def source_domain_prior(query, row):
    if os.environ.get("HMK_RETRIEVAL_PROFILE", "general") != "research" or is_project_query(query):
        return 0.0

    row_data = dict(row)
    path = (row_data.get("source_path") or "").strip()
    shelf = (row_data.get("shelf") or "").strip()

    if BIBLIOTECA_PREFIX and path.startswith(BIBLIOTECA_PREFIX):
        return 0.14
    if path in META_EXACT_PATHS:
        return -0.16
    if any(path.startswith(prefix) for prefix in META_PATH_PREFIXES):
        return -0.16
    if shelf in {"identity", "state", "plans", "episodes"}:
        return -0.10
    return 0.0


def score_candidates(rows, query):
    if not rows:
        return []
    now = now_ts()
    scored = []
    for rank, row in enumerate(rows, start=1):
        recency_days = max(0.0, (now - (row["updated_at"] or row["created_at"])) / 86400.0)
        recency = math.exp(-recency_days / 30.0)
        importance = max(0.0, min(1.0, float(row["importance"])))
        retrieval_rank = 1.0 / rank
        lexical = text_overlap_score(query, row)
        domain_prior = source_domain_prior(query, row)
        score = 0.10 * recency + 0.20 * importance + 0.25 * retrieval_rank + 0.45 * lexical + domain_prior
        scored.append((score, dict(row)))
    return scored


def overlap_ratio(a, b):
    ta = set(tokenize_query(a))
    tb = set(tokenize_query(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, len(ta | tb))


def search(query, limit=12, shelves=None, exclude_shelves=None,
           tags=None, exclude_tags=None, engram_types=None, record_uids=None):
    if not tokenize_query(query) or limit <= 0:
        return []
    init_db()
    con = connect()
    q = fts_query_string(query)
    extra_clauses, extra_params = _filter_clauses_and_params(
        shelves=shelves, exclude_shelves=exclude_shelves,
        tags=tags, exclude_tags=exclude_tags,
        engram_types=engram_types, record_uids=record_uids,
    )
    extra_sql = (" AND " + " AND ".join(extra_clauses)) if extra_clauses else ""
    _one_moment(con)
    aside = set_aside.marks(con)
    stays = [one['stays_id'] for one in aside.values() if 'stays' in one]
    if stays:  # before the cut: one that is given for another takes one place
        found = {row[0] for row in con.execute(
            'SELECT c.id FROM chapters_fts JOIN chapters c ON c.id=chapters_fts.rowid JOIN books b ON b.id=c.book_id '
            'JOIN shelves s ON s.id=b.shelf_id WHERE chapters_fts MATCH ? '
            f'AND c.id IN (SELECT value FROM json_each(?)){extra_sql}', (q, json.dumps(stays), *extra_params))}
        extra_sql += ' AND c.id NOT IN (SELECT value FROM json_each(?))'
        extra_params.append(json.dumps([cid for cid, one in aside.items() if one.get('stays_id') in found]))
    rows = con.execute(
        f"""
        SELECT
          c.id,
          c.book_id,
          c.title,
          c.spr,
          c.raw,
          c.tokens,
          c.importance,
          c.created_at,
          c.updated_at,
          c.last_access,
          c.access_count,
          c.tags_json,
          c.record_uid, c.revision, c.engram_type, c.event_ts, c.actor,
          c.location_json, c.source_metadata_json,
          b.title AS book_title,
          b.source_path,
          b.source_kind,
          s.name AS shelf,
          p.projection_id AS daimon_projection_id,
          p.memory_id AS daimon_memory_id,
          p.author_me_id AS daimon_author_me_id,
          p.category AS daimon_category,
          p.head_event_id AS daimon_head_event_id,
          p.head_event_hash AS daimon_head_event_hash,
          p.head_sequence AS daimon_head_sequence,
          p.statement_hash AS daimon_statement_hash,
          p.statement_media_type AS daimon_statement_media_type,
          p.classification AS daimon_classification,
          p.source_checkpoint_sequence AS daimon_source_checkpoint_sequence,
          p.source_checkpoint_hash AS daimon_source_checkpoint_hash,
          p.active AS daimon_active,
          n.namespace_id AS daimon_namespace_id,
          n.source_instance AS daimon_source_instance,
          n.subject_me_id AS daimon_subject_me_id,
          n.projector_id AS daimon_projector_id,
          n.projector_version AS daimon_projector_version,
          bm25(chapters_fts) AS bm25_score
        FROM chapters_fts
        JOIN chapters c ON c.id = chapters_fts.rowid
        JOIN books b ON b.id = c.book_id
        JOIN shelves s ON s.id = b.shelf_id
        LEFT JOIN daimon_projections p ON p.chapter_id = c.id
        LEFT JOIN daimon_projection_namespaces n ON n.namespace_id = p.namespace_id
        WHERE chapters_fts MATCH ? AND (p.active IS NULL OR p.active=1){extra_sql}
        ORDER BY bm25_score
        LIMIT ?
        """,
        (q, *extra_params, limit * 3),
    ).fetchall()
    con.close()
    scored = score_candidates(rows, query)
    out = []
    for score, row in sorted(scored, key=lambda item: item[0], reverse=True):
        row["score"] = round(score, 4)
        row["tags"] = json.loads(row["tags_json"] or "[]")
        _attach_daimon_origin(row)
        _qualify_support(row)
        out.append(row)
    set_aside.label(out, aside)
    return out[:limit]


def linked_neighbors(chapter_id):
    """Bound distinct chapters before traversal; preserve every selected relation."""
    init_db()
    con = connect()
    try:
        edges = con.execute("""WITH edges AS (
            SELECT id, CASE WHEN src_chapter_id=? THEN dst_chapter_id ELSE src_chapter_id END AS neighbor_id,
            CASE WHEN src_chapter_id=? THEN 'outgoing' ELSE 'incoming' END AS direction,
            link_type, weight, note FROM chapter_links WHERE src_chapter_id=? OR dst_chapter_id=?)
            SELECT * FROM edges WHERE neighbor_id IN (
                SELECT neighbor_id FROM edges GROUP BY neighbor_id
                ORDER BY MAX(weight) DESC, MIN(id) LIMIT 12)
            ORDER BY weight DESC, id""",
            (chapter_id, chapter_id, chapter_id, chapter_id)).fetchall()
    finally:
        con.close()
    grouped = {}
    for edge in edges:
        relation = {key: edge[key] for key in ('direction','link_type','weight','note')}
        cid = edge['neighbor_id']
        if cid not in grouped:
            # Expand would recurse through links; fetch each attributed record once.
            row = _read_chapter(cid)
            if row is None:
                continue
            grouped[cid] = {**_compact_record(row), **relation}
        else:
            neighbor = grouped[cid]
            if 'relations' not in neighbor:
                neighbor['relations'] = [{key: neighbor[key] for key in ('direction','link_type','weight','note')}]
            neighbor['relations'].append(relation)
    return list(grouped.values())


def capture_neighbors(chapter_id):
    """Navigation between selected fragments of one attributed capture source.

    Matching source/version/instance/selection is not independent corroboration,
    participant identity or an asserted relation. No links or canon are written.
    Missing provenance cannot acquire a group merely through similar names.
    """
    con = connect()
    try:
        source = con.execute('SELECT c.source_metadata_json,b.source_kind FROM chapters c '
                             'JOIN books b ON b.id=c.book_id WHERE c.id=?', (chapter_id,)).fetchone()
        if not source or source['source_kind'] != 'capture':
            return []
        try:
            metadata = json.loads(source['source_metadata_json'] or '{}')
        except ValueError:
            return []
        if not isinstance(metadata, dict):
            return []
        fields = ('source_instance','source_event_id','source_version','selection_version')
        if any(not isinstance(metadata.get(field), str) or not metadata[field] for field in fields):
            return []
        clauses = ' AND '.join("json_extract(CASE WHEN json_valid(c.source_metadata_json) "
                              "THEN c.source_metadata_json ELSE '{}' END,'$."+field+"')=?" for field in fields)
        ids = [row[0] for row in con.execute('SELECT c.id FROM chapters c JOIN books b ON b.id=c.book_id '
              "WHERE b.source_kind='capture' AND c.id!=? AND "+clauses+' ORDER BY c.id LIMIT 3',
              (chapter_id, *(metadata[field] for field in fields)))]
    finally:
        con.close()
    result = []
    for cid in ids:
        row = _read_chapter(cid)
        if row is not None:
            result.append(dict(_compact_record(row), direction='shared-source', link_type='same-capture-source',
                weight=None, note='Same attributed capture source/version; navigation only, not independent corroboration.'))
    return result


def recall_neighbors(chapter_id, record_uids=None):
    linked = linked_neighbors(chapter_id)
    ids = {row['id'] for row in linked}
    candidates = linked + [row for row in capture_neighbors(chapter_id) if row['id'] not in ids]
    con = connect()
    try:
        scope, params = _filter_clauses_and_params(record_uids=record_uids)
        extra = (' AND ' + ' AND '.join(scope)) if scope else ''
        eligible = {row[0] for row in con.execute(
            'SELECT c.id FROM chapters c LEFT JOIN daimon_projections p ON p.chapter_id=c.id '
            'WHERE c.id IN (SELECT value FROM json_each(?)) AND (p.active IS NULL OR p.active=1)' + extra,
            (json.dumps([r['id'] for r in candidates]), *params))}
        own = con.execute('SELECT record_uid FROM chapters WHERE id=?', (chapter_id,)).fetchone()
        return set_aside.given([r for r in candidates if r['id'] in eligible], [own[0]] if own else [])
    finally:
        con.close()


# --- maintenance lock (v3.9.0, flock) ---


def _lock_maintenance():
    """Acquire an exclusive flock on the maintenance lock file.

    Non-blocking: fails immediately with exit code 3 if another
    process holds the lock.  Used by batch commands (embed-backfill,
    bootstrap, migration) to prevent interleaved runs.

    Read-only commands (stats, search, pack, expand, query, etc.)
    and single-chapter mutations (add_text/add_file/update/delete)
    do NOT take this lock — WAL handles those.
    """
    if BASE_DIR is None:
        return  # no-op when config isn't set (tests)
    lock_path = BASE_DIR / ".maintenance.lock"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    except OSError as exc:
        raise SystemExit(
            f"ERROR: cannot open maintenance lock at {lock_path}: {exc}"
        )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise SystemExit(
            "ERROR: another maintenance process holds the lock.\n"
            f"  Lock file: {lock_path}\n"
            "  If you are certain no process is running, remove the lock file manually."
        )
    return fd


def _unlock_maintenance(fd):
    """Release flock and close fd."""
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        os.close(fd)
    except Exception:
        pass


def embedding_candidates(provider=None, model=None, limit=0, only_missing=True, *, record_uids=None):
    """Select missing/stale vectors within the requested current canonical scope."""
    provider = normalize_embed_provider(provider)
    model = normalize_embed_model(provider, model)
    init_db()
    clauses, scope_params = _filter_clauses_and_params(record_uids=record_uids)
    scope_sql = (' AND ' + ' AND '.join(clauses)) if clauses else ''
    con = connect()
    try:
        rows = con.execute("""
            SELECT c.id,c.record_uid,c.revision,c.title,c.spr,c.raw,c.updated_at,
                   b.title AS book_title,e.input_text_hash
            FROM chapters c JOIN books b ON b.id=c.book_id
            LEFT JOIN chapter_embeddings e ON e.chapter_id=c.id AND e.provider=? AND e.model=?
            LEFT JOIN daimon_projections p ON p.chapter_id=c.id
            WHERE c.embed_disabled=0 AND (p.active IS NULL OR p.active=1)
            """ + scope_sql + ' ORDER BY c.id ASC', (provider,model,*scope_params))
        selected = []
        for row in rows:
            item = dict(row)
            if only_missing and item['input_text_hash'] == text_hash(embed_input_text(item)):
                continue
            selected.append(item)
            if limit and len(selected) >= limit:
                break
        return selected
    finally:
        con.close()


def backfill_embeddings(provider=None, model=None, batch_size=8, limit=0, only_missing=True, *, record_uids=None):
    """Refresh selected vectors without holding a write lock across provider calls.

    Recheck input and eligibility inside the write transaction. A concurrent
    correction stays pending instead of acquiring a vector for its former text.
    Previously committed batches survive failure and are skipped on resume.
    """
    if type(batch_size) is not int or batch_size < 1 or type(limit) is not int or limit < 0:
        raise ValueError('positive embedding batch size and nonnegative limit required')
    fd = _lock_maintenance()
    con = None
    try:
        cfg = embeddings_runtime_config(provider=provider, model=model)
        provider, model = cfg['provider'], cfg['model']
        candidates = embedding_candidates(provider=provider, model=model, limit=limit,
            only_missing=only_missing, record_uids=record_uids)
        processed, changed = 0, []
        con = connect()
        for start in range(0, len(candidates), batch_size):
            batch = candidates[start:start + batch_size]
            texts = [embed_input_text(row) for row in batch]
            vectors = embed_texts(provider, texts, input_type='passage', model=model,
                output_dimensionality=cfg['output_dimensionality'])
            if (not isinstance(vectors,list) or len(vectors) != len(batch)
                    or any(not isinstance(v,list) or not v or any(
                        type(x) not in (int,float) or not math.isfinite(x) for x in v) for v in vectors)
                    or len({len(v) for v in vectors}) != 1
                    or (cfg['output_dimensionality'] is not None
                        and len(vectors[0]) != cfg['output_dimensionality'])):
                raise EmbeddingBackendError('invalid embedding response shape or dimensions')
            con.execute('BEGIN IMMEDIATE')
            dimensions = {r[0] for r in con.execute(
                'SELECT DISTINCT dims FROM chapter_embeddings WHERE provider=? AND model=?',(provider,model))}
            if dimensions and dimensions != {len(vectors[0])}:
                raise EmbeddingBackendError('embedding space dimensions changed; explicit migration required')
            for row, vector, source_text in zip(batch, vectors, texts):
                current = con.execute("""SELECT c.*,b.title AS book_title FROM chapters c
                    JOIN books b ON b.id=c.book_id LEFT JOIN daimon_projections p ON p.chapter_id=c.id
                    WHERE c.record_uid=? AND c.embed_disabled=0 AND (p.active IS NULL OR p.active=1)""",
                    (row['record_uid'],)).fetchone()
                if current is None or embed_input_text(dict(current)) != source_text:
                    changed.append(row['record_uid'])
                    continue
                upsert_embedding(con, row['id'], provider, model, source_text, vector)
                processed += 1
            con.commit()
        return {'processed':processed,'provider':provider,'model':model,
                'changed_during_embedding':changed}
    finally:
        if con is not None:
            con.close()
        _unlock_maintenance(fd)


def semantic_search(query, limit=8, provider=None, model=None, use_binary=None,
                    shelves=None, exclude_shelves=None, tags=None, exclude_tags=None, engram_types=None,
                    _query_cache=None, record_uids=None):
    """Semantic search via embeddings.

    If use_binary is True (default when binary embeddings exist), does a two-pass:
    1. Hamming distance over embedding_bin (BLOB, fast popcount) → top 4*limit
    2. Rescore with float32 cosine over embedding_json on the top survivors
    Total cost is dominated by stage 2 over a small subset, so this is much
    faster than full-scan cosine on 200+ chapters.

    If embedding_bin is missing for the matched provider/model rows (legacy data
    from before the migration), falls back to full-scan float32 cosine.
    """
    if not tokenize_query(query) or limit <= 0:
        return []
    cfg = embeddings_runtime_config(provider=provider, model=model)
    provider = cfg["provider"]
    model = cfg["model"]
    output_dimensionality = cfg["output_dimensionality"]
    init_db()
    cache = {} if _query_cache is None else _query_cache
    cache_key = (provider, model, output_dimensionality, query)
    if cache_key not in cache:
        try:
            cache[cache_key] = embed_texts(provider, [query], input_type='query', model=model,
                                           output_dimensionality=output_dimensionality)[0]
        except EmbeddingBackendError as exc:
            cache[cache_key] = exc
    if isinstance(cache[cache_key], EmbeddingBackendError):
        raise cache[cache_key]
    query_vec = cache[cache_key]
    _sem_extra_clauses, _sem_extra_params = _filter_clauses_and_params(
        shelves=shelves, exclude_shelves=exclude_shelves,
        tags=tags, exclude_tags=exclude_tags,
        engram_types=engram_types, record_uids=record_uids,
    )
    _sem_extra_sql = (" AND " + " AND ".join(_sem_extra_clauses)) if _sem_extra_clauses else ""
    con = connect()
    _one_moment(con)
    aside = set_aside.marks(con)
    rows = con.execute(
        f"""
        SELECT
          c.id,
          c.book_id,
          c.title,
          c.spr,
          c.raw,
          c.tokens,
          c.importance,
          c.created_at,
          c.updated_at,
          c.last_access,
          c.access_count,
          c.tags_json,
          c.record_uid, c.revision, c.engram_type, c.event_ts, c.actor,
          c.location_json, c.source_metadata_json,
          b.source_kind,
          b.title AS book_title,
          b.source_path,
          s.name AS shelf,
          p.projection_id AS daimon_projection_id,
          p.memory_id AS daimon_memory_id,
          p.author_me_id AS daimon_author_me_id,
          p.category AS daimon_category,
          p.head_event_id AS daimon_head_event_id,
          p.head_event_hash AS daimon_head_event_hash,
          p.head_sequence AS daimon_head_sequence,
          p.statement_hash AS daimon_statement_hash,
          p.statement_media_type AS daimon_statement_media_type,
          p.classification AS daimon_classification,
          p.source_checkpoint_sequence AS daimon_source_checkpoint_sequence,
          p.source_checkpoint_hash AS daimon_source_checkpoint_hash,
          p.active AS daimon_active,
          n.namespace_id AS daimon_namespace_id,
          n.source_instance AS daimon_source_instance,
          n.subject_me_id AS daimon_subject_me_id,
          n.projector_id AS daimon_projector_id,
          n.projector_version AS daimon_projector_version,
          e.input_text_hash,
          e.embedding_json,
          e.embedding_bin,
          e.dims
        FROM chapter_embeddings e
        JOIN chapters c ON c.id = e.chapter_id
        JOIN books b ON b.id = c.book_id
        JOIN shelves s ON s.id = b.shelf_id
        LEFT JOIN daimon_projections p ON p.chapter_id=c.id
        LEFT JOIN daimon_projection_namespaces n ON n.namespace_id=p.namespace_id
        WHERE c.embed_disabled=0 AND (p.active IS NULL OR p.active=1) AND e.provider = ? AND e.model = ?{_sem_extra_sql}
        """,
        (provider, model, *_sem_extra_params),
    ).fetchall()
    con.close()
    if not rows:
        return []

    # Older writers may have left stale vectors after a concurrent update.
    rows = [r for r in rows if r["input_text_hash"] == text_hash(embed_input_text(dict(r)))]
    there = {r['id'] for r in rows}
    rows = [r for r in rows if aside.get(r['id'], {}).get('stays_id') not in there]
    have_binary = all(r["embedding_bin"] is not None for r in rows)
    use_binary = have_binary if use_binary is None else (use_binary and have_binary)

    candidates = rows
    if use_binary:
        query_bin = quantize_binary(query_vec)
        binary_scored = []
        for row in rows:
            dist = hamming_distance(query_bin, row["embedding_bin"])
            binary_scored.append((dist, row))
        binary_scored.sort(key=lambda x: x[0])
        prefilter = max(limit * 4, 32)
        candidates = [row for _, row in binary_scored[:prefilter]]

    scored = []
    for row in candidates:
        data = dict(row)
        vec = json.loads(data["embedding_json"])
        data["semantic_score"] = round(cosine_similarity(query_vec, vec), 6)
        data["tags"] = json.loads(data["tags_json"] or "[]")
        data.pop("embedding_json", None)
        data.pop("embedding_bin", None)
        _attach_daimon_origin(data)
        _qualify_support(data)
        scored.append(data)
    set_aside.label(scored, aside)
    scored.sort(key=lambda r: r["semantic_score"], reverse=True)
    return scored[:limit]


def _compact_record(row):
    fields = ('id', 'shelf', 'book_title', 'title', 'spr', 'source_path', 'origin',
              'record_uid', 'revision', 'engram_type', 'event_ts', 'actor',
              'created_at', 'updated_at', 'location_json', 'support_status', 'support_checks', 'set_aside')
    result = {key: row[key] for key in fields if key in row}
    result['citation'] = f"[mem:{row['id']}]"
    return result


def _item_cost(item):
    # Estimate the entire returned item, including source and neighbor metadata.
    # This is an estimate, not a provider-specific tokenizer count.
    text = json.dumps(item, ensure_ascii=False, separators=(',', ':'))
    return max(token_estimate(text), math.ceil(len(text) / 4))


def _select_pack(query, candidates, budget_tokens, limit, threshold, *, record_access=True, record_uids=None, **details):
    if limit <= 0 or budget_tokens < 0:
        raise ValueError('limit must be positive and budget nonnegative')
    eligible = [row for row in candidates if row['score'] >= threshold]
    items, used, seen = [], 0, set()
    for row in eligible:
        # Similar openings do not prove that two encounters are the same event.
        if row['id'] in seen:
            continue
        item = _compact_record(row)
        for field in ('score', 'lexical_score', 'lexical_relevance', 'semantic_score', 'rerank_score'):
            if field in row:
                item[field] = row[field]
        # Compact hints keep the primary relation; full expand retains every relation.
        # Repeating a target cannot consume another navigation slot.
        item['neighbors'] = [{key: value for key, value in neighbor.items() if key != 'relations'}
                             for neighbor in recall_neighbors(row['id'], record_uids=record_uids)[:3]]
        cost = _item_cost(item)
        if used + cost > budget_tokens:
            # Neighbors are navigation hints; preserve the source-qualified
            # primary account if it fits without those optional hints.
            item['neighbors'] = []
            cost = _item_cost(item)
        if used + cost > budget_tokens:
            continue
        items.append(item)
        seen.add(row['id'])
        used += cost
        if len(items) >= limit:
            break
    reason = ('ok' if items else 'budget_exhausted' if eligible else
              'below_threshold' if candidates else 'no_candidates')
    if not candidates and details.get('retrieval_status') == 'unavailable':
        reason = 'backend_unavailable'
    result = {'query': query, 'null_retrieval': not items, 'reason': reason,
              'threshold': threshold, 'budget_tokens': budget_tokens,
              'used_tokens_estimate': used, 'items': sandwich_order(items), **details}
    if record_access:
        for item in items:
            touch_access(item['id'])
        log_query(query, budget_tokens, len(items), not items, result)
    return result


def pack(query, budget_tokens=4000, limit=8, threshold=0.60,
         shelves=None, exclude_shelves=None, tags=None, exclude_tags=None):
    candidates = search(query, limit=limit * 2,
                        shelves=shelves, exclude_shelves=exclude_shelves,
                        tags=tags, exclude_tags=exclude_tags)
    return _select_pack(query, candidates, budget_tokens, limit, threshold,
                        retrieval_status='ok', score_space='lexical')


def hybrid_candidates(query, limit=8, provider=None, model=None,
                      shelves=None, exclude_shelves=None, tags=None, exclude_tags=None,
                      engram_types=None, _query_cache=None, record_uids=None):
    """Rank bounded search candidates before automatic-context admission.

    A rank or cosine is not a relevance verdict. Navigating clients must read
    original evidence and assess relevance before answering or selecting memory.
    """
    cfg = embeddings_runtime_config(provider=provider, model=model)
    provider = cfg["provider"]
    model = cfg["model"]
    lexical = search(query, limit=limit * 2,
                     shelves=shelves, exclude_shelves=exclude_shelves,
                     tags=tags, exclude_tags=exclude_tags,
                     engram_types=engram_types, record_uids=record_uids)
    backend_errors = []
    try:
        semantic = semantic_search(query, limit=limit * 2, provider=provider, model=model,
                                   shelves=shelves, exclude_shelves=exclude_shelves,
                                   tags=tags, exclude_tags=exclude_tags, engram_types=engram_types,
                                   _query_cache=_query_cache, record_uids=record_uids)
    except EmbeddingBackendError:
        semantic = []
        backend_errors.append('embedding_backend_unavailable')
    degraded = bool(backend_errors)
    merged = {}
    for row in lexical:
        merged[row["id"]] = dict(row)
        merged[row["id"]]["lexical_score"] = row["score"]
        merged[row["id"]]["semantic_score"] = 0.0
    for row in semantic:
        if row["id"] not in merged:
            merged[row["id"]] = dict(row)
            merged[row["id"]]["lexical_score"] = 0.0
        merged[row["id"]]["semantic_score"] = row["semantic_score"]
    ranked = []
    now = now_ts()
    for row in merged.values():
        recency_days = max(0.0, (now - (row["updated_at"] or row["created_at"])) / 86400.0)
        recency = math.exp(-recency_days / 30.0)
        importance = max(0.0, min(1.0, float(row["importance"])))
        lexical_score = float(row.get("lexical_score", 0.0))
        semantic_score = float(row.get("semantic_score", 0.0))
        domain_prior = source_domain_prior(query, row)
        score = lexical_score if degraded else (0.10 * recency + 0.15 * importance + 0.25 * lexical_score + 0.45 * semantic_score + domain_prior)
        if not degraded:
            # Independent textual evidence must not disappear merely because
            # an embedding matches poorly. Use content overlap, not the FTS
            # rank/recency score, as this floor: age, popularity and being the
            # best of unrelated candidates cannot manufacture relevance.
            row['lexical_relevance'] = round(text_overlap_score(query, row), 6)
            score = max(score, row['lexical_relevance'] + domain_prior)
        row["score"] = round(score, 4)
        ranked.append(row)
    # Words may find the one set aside, and meaning the one that stays: that one is given, as well placed as either.
    by_uid = {row['record_uid']: row for row in ranked}
    for row in ranked:
        stays = by_uid.get((row.get('set_aside') or {}).get('stays'))
        if stays:
            stays['score'] = max(stays['score'], row['score'])
    ranked = set_aside.given(ranked)
    ranked.sort(key=lambda r: r["score"], reverse=True)

    # Cross-encoder rerank stage (Fase 1 v3.4): if FlashRank is available and
    # enabled via env, take top candidates from Park scoring and rerank by
    # query-passage relevance, then blend with the Park score (50/50).
    rerank_provider = rerank_provider_default()
    if rerank_provider == "flashrank" and ranked:
        rerank_pool = max(limit * 4, 16)
        head = ranked[:rerank_pool]
        passages = [
            {"id": str(r["id"]), "text": f"{r['title']}\n\n{r['spr']}"}
            for r in head
        ]
        reranked = flashrank_rerank(query, passages)
        if reranked and isinstance(reranked, list) and "score" in reranked[0]:
            score_by_id = {p["id"]: float(p.get("score", 0.0)) for p in reranked}
            for r in head:
                # Relative-to-best normalization would make the strongest
                # unrelated candidate look perfectly relevant.
                rerank_score = max(0.0, min(1.0, score_by_id.get(str(r["id"]), 0.0)))
                r["rerank_score"] = round(rerank_score, 4)
                # Blend Park scoring + rerank 50/50 (rerank emphasizes
                # query-passage semantic match; Park brings recency/importance).
                r["score"] = round(0.5 * r["score"] + 0.5 * rerank_score, 4)
            head.sort(key=lambda r: r["score"], reverse=True)
            ranked = sorted(head + ranked[rerank_pool:], key=lambda r: r['score'], reverse=True)

    return dict(items=ranked, provider=provider, model=model,
                retrieval_status=('degraded' if lexical else 'unavailable') if degraded else 'ok',
                backend_errors=backend_errors, score_space='lexical' if degraded else 'hybrid')


def hybrid_pack(query, budget_tokens=4000, limit=8, threshold=0.40, provider=None, model=None,
                shelves=None, exclude_shelves=None, tags=None, exclude_tags=None,
                engram_types=None, _record_access=True, _query_cache=None, record_uids=None):
    candidates = hybrid_candidates(query, limit=limit, provider=provider, model=model,
        shelves=shelves, exclude_shelves=exclude_shelves, tags=tags, exclude_tags=exclude_tags,
        engram_types=engram_types, _query_cache=_query_cache, record_uids=record_uids)
    ranked = candidates.pop('items')
    return _select_pack(query, ranked, budget_tokens, limit, threshold,
                        record_access=_record_access, record_uids=record_uids, **candidates)


def engram_pack(query, budget_tokens=4000, limit=8, threshold=0.30,
                provider=None, model=None, shelves=None, exclude_shelves=None,
                tags=None, exclude_tags=None, quotas=None, k=60):
    """RRF orders relevant bucket candidates. Quotas never bypass relevance."""
    if limit <= 0 or budget_tokens < 0 or k <= 0:
        raise ValueError('limit and RRF k must be positive; budget must be nonnegative')
    quotas = {'episodic': 2, 'semantic': 4, 'procedural': 2} if quotas is None else quotas
    buckets = ['episodic', 'semantic', 'procedural']
    if set(quotas) - set(buckets) or any(not isinstance(v, int) or v < 0 for v in quotas.values()):
        raise ValueError('invalid memory quotas')
    bucket_results, statuses, backend_errors = {}, {}, set()
    query_cache = {}
    for et in buckets:
        result = hybrid_pack(query, budget_tokens=budget_tokens, limit=limit * 2,
                             threshold=threshold, provider=provider, model=model,
                             shelves=shelves, exclude_shelves=exclude_shelves,
                             tags=tags, exclude_tags=exclude_tags,
                             engram_types=[et], _record_access=False, _query_cache=query_cache)
        # Defensively retain the relevance gate even for alternative retrievers.
        bucket_results[et] = [dict(item, engram_type=et) for item in result.get('items', [])
                              if item.get('score', 0) >= threshold]
        statuses[et] = result.get('retrieval_status', 'ok')
        backend_errors.update(result.get('backend_errors', []))
    scores, lookup = {}, {}
    for items in bucket_results.values():
        for rank, item in enumerate(sorted(items, key=lambda item: item['score'], reverse=True), 1):
            iid = item['id']
            scores[iid] = scores.get(iid, 0) + 1 / (k + rank)
            lookup.setdefault(iid, item)
    preferred = []
    for et, items in bucket_results.items():
        preferred.extend(item['id'] for item in sorted(items, key=lambda item: item['score'], reverse=True)[:quotas.get(et, 0)])
    ranking = sorted(scores, key=lambda iid: scores[iid], reverse=True)
    order = sorted(set(preferred), key=lambda iid: scores[iid], reverse=True) + [iid for iid in ranking if iid not in preferred]
    chosen, used = [], 0
    for iid in order:
        item = dict(lookup[iid], rrf_score=round(scores[iid], 6))
        cost = _item_cost(item)
        if used + cost > budget_tokens:
            item['neighbors'] = []
            cost = _item_cost(item)
        if used + cost > budget_tokens:
            continue
        chosen.append(item)
        used += cost
        if len(chosen) >= limit:
            break
    status = 'ok' if all(s == 'ok' for s in statuses.values()) else ('degraded' if chosen or any(s != 'unavailable' for s in statuses.values()) else 'unavailable')
    reason = 'ok' if chosen else ('backend_unavailable' if status == 'unavailable' else 'budget_exhausted' if lookup else 'below_threshold')
    result = {'query': query, 'engram_pack': True, 'rrf_k': k, 'quotas': quotas,
              'buckets_size': {et: len(items) for et, items in bucket_results.items()},
              'items': chosen, 'total_tokens': used, 'used_tokens_estimate': used,
              'budget_tokens': budget_tokens, 'threshold': threshold,
              'null_retrieval': not chosen, 'reason': reason,
              'retrieval_status': status, 'bucket_status': statuses,
              'backend_errors': sorted(backend_errors), 'score_space': 'relevance_then_rrf'}
    for item in chosen:
        touch_access(item['id'])
    log_query(query, budget_tokens, len(chosen), not chosen, result)
    return result


def sandwich_order(rows):
    if len(rows) <= 2:
        return rows
    ordered = []
    left = 0
    right = len(rows) - 1
    while left <= right:
        ordered.append(rows[left])
        left += 1
        if left <= right:
            ordered.append(rows[right])
            right -= 1
    return ordered


def touch_access(chapter_id):
    init_db()
    con = connect()
    con.execute(
        "UPDATE chapters SET last_access=?, access_count=access_count+1 WHERE id=?",
        (now_ts(), chapter_id),
    )
    con.commit()
    con.close()


def _read_chapter(chapter_id):
    init_db()
    con = connect()
    row = con.execute(
        """
        SELECT c.*, b.title AS book_title, b.source_path, b.source_kind,
               s.name AS shelf,
               p.projection_id AS daimon_projection_id,
               p.memory_id AS daimon_memory_id,
               p.author_me_id AS daimon_author_me_id,
               p.category AS daimon_category,
               p.head_event_id AS daimon_head_event_id,
               p.head_event_hash AS daimon_head_event_hash,
               p.head_sequence AS daimon_head_sequence,
               p.statement_hash AS daimon_statement_hash,
               p.statement_media_type AS daimon_statement_media_type,
               p.classification AS daimon_classification,
               p.source_checkpoint_sequence AS daimon_source_checkpoint_sequence,
               p.source_checkpoint_hash AS daimon_source_checkpoint_hash,
               p.active AS daimon_active,
               n.namespace_id AS daimon_namespace_id,
               n.source_instance AS daimon_source_instance,
               n.subject_me_id AS daimon_subject_me_id,
               n.projector_id AS daimon_projector_id,
               n.projector_version AS daimon_projector_version
        FROM chapters c
        JOIN books b ON b.id = c.book_id
        JOIN shelves s ON s.id = b.shelf_id
        LEFT JOIN daimon_projections p ON p.chapter_id = c.id
        LEFT JOIN daimon_projection_namespaces n ON n.namespace_id = p.namespace_id
        WHERE c.id=? AND (p.active IS NULL OR p.active=1)
        """,
        (chapter_id,),
    ).fetchone()
    aside = set_aside.marks(con, [chapter_id])
    con.close()
    if not row:
        raise SystemExit(f"chapter not found: {chapter_id}")
    data = dict(row)
    set_aside.label([data], aside)
    data["tags"] = json.loads(data["tags_json"] or "[]")
    _attach_daimon_origin(data)
    _qualify_support(data)
    return data


def set_aside_for(record_uid, record_uids=None):
    con = connect()
    try:
        return set_aside.for_it(con, record_uid, record_uids)
    finally:
        con.close()


def expand(chapter_id):
    out = _read_chapter(chapter_id)
    if out is None:
        raise SystemExit(f"chapter not found: {chapter_id}")
    out['neighbors'] = recall_neighbors(chapter_id)
    kept_for = set_aside_for(out['record_uid'])
    if kept_for:
        out['set_aside_for_it'] = kept_for
    touch_access(chapter_id)
    return out


def add_link(src_id, dst_id, link_type, weight=1.0, note=None, _con=None):
    own_connection = _con is None
    if own_connection:
        init_db()
    con = connect() if own_connection else _con
    try:
        protected = con.execute(
            "SELECT 1 FROM daimon_projections WHERE chapter_id IN (?, ?) LIMIT 1",
            (src_id, dst_id),
        ).fetchone()
        if protected:
            raise SystemExit("projection-managed chapters cannot receive generic links")
        con.execute(
            """
            INSERT OR REPLACE INTO chapter_links(src_chapter_id, dst_chapter_id, link_type, weight, note, created_at)
            VALUES(?, ?, ?, ?, ?, ?)
            """,
            (src_id, dst_id, link_type, weight, note, now_ts()),
        )
        if own_connection:
            con.commit()


    # --- suggest-links (v3.9.0) ---

    finally:
        if own_connection:
            con.close()


def suggest_links(chapter_id=None, limit=8, min_score=0.0, provider=None,
                  model=None, dedup=True):
    """Compute K nearest vector neighbors and store as candidate suggestions.

    When chapter_id is given, only that chapter's neighbors are proposed.
    When None, all chapters with embeddings are processed (batch mode).

    Filters: no self-links, no already-linked pairs (either direction),
    no same-book chapters.  Already existing candidates (any status) are
    not duplicated (UNIQUE constraint).
    """
    cfg = embeddings_runtime_config(provider=provider, model=model)
    provider = cfg["provider"]
    model = cfg["model"]
    init_db()
    con = connect()

    # Gather source chapters with embeddings for this provider/model.
    src_sql = """
        SELECT DISTINCT c.id, c.title, c.book_id, c.spr
        FROM chapters c
        JOIN chapter_embeddings e ON e.chapter_id = c.id
        WHERE e.provider = ? AND e.model = ?
          AND c.embed_disabled = 0
    """
    src_params: list = [provider, model]
    if chapter_id is not None:
        src_sql += " AND c.id = ?"
        src_params.append(chapter_id)
    src_rows = con.execute(src_sql, src_params).fetchall()
    if not src_rows:
        con.close()
        return {"proposed": 0, "skipped": 0}

    # Load all vectors once for batch mode.
    vec_sql = """
        SELECT e.chapter_id, e.embedding_json
        FROM chapter_embeddings e
        JOIN chapters c ON c.id = e.chapter_id
        WHERE e.provider = ? AND e.model = ?
          AND c.embed_disabled = 0
    """
    all_vecs = {
        row["chapter_id"]: json.loads(row["embedding_json"])
        for row in con.execute(vec_sql, (provider, model)).fetchall()
    }
    if not all_vecs:
        con.close()
        return {"proposed": 0, "skipped": 0}

    proposed = 0
    skipped = 0

    for src_row in src_rows:
        src_id = src_row["id"]
        src_book = src_row["book_id"]
        src_vec = all_vecs.get(src_id)
        if src_vec is None:
            continue

        # Compute cosine similarity against all other chapters.
        scored = []
        for dst_id, dst_vec in all_vecs.items():
            if dst_id == src_id:
                continue
            sim = cosine_similarity(src_vec, dst_vec)
            if sim >= min_score:
                scored.append((dst_id, sim))
        scored.sort(key=lambda x: x[1], reverse=True)

        # Load filters: existing links + existing suggestions + same-book
        existing_links = {
            row["id2"]
            for row in con.execute(
                "SELECT src_chapter_id AS id2 FROM chapter_links WHERE dst_chapter_id=? "
                "UNION SELECT dst_chapter_id AS id2 FROM chapter_links WHERE src_chapter_id=?",
                (src_id, src_id),
            ).fetchall()
        }
        existing_suggestions = {
            row["id2"]
            for row in con.execute(
                "SELECT src_chapter_id AS id2 FROM link_suggestions WHERE dst_chapter_id=? "
                "UNION SELECT dst_chapter_id AS id2 FROM link_suggestions WHERE src_chapter_id=?",
                (src_id, src_id),
            ).fetchall()
        }
        candidates_added = 0
        for dst_id, sim in scored:
            if candidates_added >= limit:
                break
            if dst_id in existing_links or dst_id in existing_suggestions:
                skipped += 1
                continue
            # Check same-book
            dst_book = con.execute(
                "SELECT book_id FROM chapters WHERE id=?", (dst_id,)
            ).fetchone()
            if dst_book and dst_book["book_id"] == src_book:
                skipped += 1
                continue
            # Insert suggestion
            try:
                con.execute(
                    """INSERT INTO link_suggestions
                       (src_chapter_id, dst_chapter_id, score, status, created_at)
                       VALUES (?, ?, ?, 'candidate', ?)""",
                    (src_id, dst_id, round(sim, 6), now_ts()),
                )
                proposed += 1
                candidates_added += 1
            except sqlite3.IntegrityError:
                skipped += 1

    con.commit()
    con.close()
    return {"proposed": proposed, "skipped": skipped, "provider": provider, "model": model}


def list_link_suggestions(status=None, limit=50):
    """List link suggestions with both chapters' context.

    Status filter: None = all, or 'candidate'/'accepted'/'rejected'.
    """
    init_db()
    con = connect()
    sql = """
        SELECT
          ls.id, ls.src_chapter_id, ls.dst_chapter_id, ls.score,
          ls.status, ls.created_at, ls.reviewed_at, ls.reviewer_note,
          sc.title AS src_title, sc.spr AS src_spr,
          dc.title AS dst_title, dc.spr AS dst_spr,
          sb.title AS src_book, dbk.title AS dst_book
        FROM link_suggestions ls
        JOIN chapters sc ON sc.id = ls.src_chapter_id
        JOIN chapters dc ON dc.id = ls.dst_chapter_id
        JOIN books sb ON sb.id = sc.book_id
        JOIN books dbk ON dbk.id = dc.book_id
    """
    params: list = []
    if status:
        sql += " WHERE ls.status = ?"
        params.append(status)
    sql += " ORDER BY ls.score DESC, ls.id ASC LIMIT ?"
    params.append(limit)
    rows = con.execute(sql, params).fetchall()
    con.close()
    return [dict(r) for r in rows]


def review_link_suggestion(suggestion_id, action, note=None):
    """Accept or reject a link suggestion.

    'accept' creates a real chapter_links edge (link_type='suggested',
    weight=score) and marks the suggestion accepted.
    'reject' marks it rejected so it won't be re-proposed.
    """
    if action not in ("accept", "reject"):
        raise SystemExit(f"review_link_suggestion: action must be 'accept' or 'reject', got {action!r}")
    init_db()
    con = connect()
    row = con.execute(
        "SELECT * FROM link_suggestions WHERE id=?", (suggestion_id,)
    ).fetchone()
    if not row:
        con.close()
        raise SystemExit(f"suggestion not found: {suggestion_id}")
    if row["status"] != "candidate":
        con.close()
        raise SystemExit(
            f"suggestion {suggestion_id} is already {row['status']} (cannot {action})"
        )

    if action == "accept":
        con.execute(
            """INSERT OR REPLACE INTO chapter_links
               (src_chapter_id, dst_chapter_id, link_type, weight, note, created_at)
               VALUES (?, ?, 'suggested', ?, ?, ?)""",
            (row["src_chapter_id"], row["dst_chapter_id"], row["score"], note, now_ts()),
        )
    con.execute(
        "UPDATE link_suggestions SET status=?, reviewed_at=?, reviewer_note=? WHERE id=?",
        (action, now_ts(), note, suggestion_id),
    )
    con.commit()
    con.close()
    return {"suggestion_id": suggestion_id, "action": action, "status": action}


def update_chapter(chapter_id, content=None, title=None, tags=None, importance=None,
                   engram_type=None, event_ts=_UNSET, actor=_UNSET, location=_UNSET,
                   metadata=None, expected_revision=None, source_path=_UNSET, source_kind=None, summary=None, _con=None, preserve_text=False,
                   record_uid=None):
    """Update a chapter in place (v3.8.0+).

    `record_uid` names the record by its immutable identity, resolved inside
    the writer's transaction: an integer chapter id can be reused by SQLite
    after a delete, a record UID cannot. When it is given (alone or together
    with `chapter_id`) and no current record has that UID (or the id is not
    that record's), the update is a native record conflict and nothing changes.
    Combined with `expected_revision`, UID and revision are compared together
    under the writer lock.

    Only the fields explicitly passed are changed; the rest are preserved.
    When the embedded surface changes (content or title), all stored
    embeddings for the chapter are dropped so the next embed-backfill
    recomputes them from the new text — stale vectors are worse than
    missing ones because they keep ranking the old content.

    FTS is kept consistent via the contentless-table delete+insert pair.
    When `title` changes, the parent book's title/slug are kept in sync;
    a slug collision with another book aborts with a clear error.

    Returns a small report dict.
    """
    if type(preserve_text) is not bool:
        raise ValueError("preserve_text must be a boolean")
    if preserve_text and ((content is not None and not isinstance(content, str))
                          or (summary is not None and not isinstance(summary, str))):
        raise ValueError("preserved memory text must be strings")
    if record_uid is not None and (not isinstance(record_uid, str) or not record_uid):
        raise ValueError("record_uid must be a non-empty string")
    if chapter_id is None and record_uid is None:
        raise ValueError("update_chapter needs a chapter id or a record_uid")
    if (content is None and title is None and tags is None and importance is None
            and engram_type is None and event_ts is _UNSET and actor is _UNSET
            and location is _UNSET and metadata is None and source_path is _UNSET and source_kind is None and summary is None):
        raise SystemExit("update_chapter: nothing to update (pass content, title, tags, and/or importance)")
    own_connection = _con is None
    if own_connection:
        init_db()
    con = connect() if own_connection else _con
    try:
        if own_connection:
            con.execute("BEGIN IMMEDIATE")
        if record_uid is not None:
            row = con.execute("SELECT * FROM chapters WHERE record_uid=?", (record_uid,)).fetchone()
            if not row or (chapter_id is not None and row['id'] != chapter_id):
                raise SystemExit("native record conflict: no current record with this record_uid; nothing changed")
            chapter_id = row['id']
        else:
            row = con.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if not row:
            raise SystemExit(f"chapter not found: {chapter_id}")
        if con.execute(
            "SELECT 1 FROM daimon_projections WHERE chapter_id=?", (chapter_id,)
        ).fetchone():
            raise SystemExit(
                "projection-managed chapters cannot be changed through generic update"
            )
        old = dict(row)
        if expected_revision is not None and old['revision'] != expected_revision:
            raise SystemExit("native revision conflict; existing record preserved")
        if source_kind == 'daimon-projection':
            raise SystemExit("Daimon projections require the versioned projection API")
        new_kind = engram_type or old['engram_type']
        if new_kind not in {'episodic', 'semantic', 'procedural'}:
            raise ValueError("invalid memory type")
        new_event = old['event_ts'] if event_ts is _UNSET else event_ts
        if new_event is not None and (not isinstance(new_event, int) or isinstance(new_event, bool)):
            raise ValueError("event_ts must be an integer timestamp or unknown")
        new_actor = old['actor'] if actor is _UNSET else actor
        new_location = old['location_json'] if location is _UNSET else (None if location is None else json.dumps(location))
        new_metadata = old['source_metadata_json'] if metadata is None else json.dumps(native_records.metadata(metadata), ensure_ascii=False)

        new_raw = (content if preserve_text else normalize_text(content)) if content is not None else old["raw"]
        new_title = title if title is not None else old["title"]
        new_tags = list(tags) if tags is not None else json.loads(old["tags_json"] or "[]")
        new_importance = float(importance) if importance is not None else old["importance"]
        new_spr = ((summary if preserve_text else normalize_text(summary)) if summary is not None else
                   old["spr"] if new_raw == old["raw"] else simple_spr(new_raw))
        if not new_spr and not preserve_text:
            raise ValueError("summary must not be empty")
        content_changed = (new_raw != old["raw"]) or (new_title != old["title"]) or (new_spr != old["spr"])
        book_before = con.execute('SELECT source_path,source_kind FROM books WHERE id=?', (old['book_id'],)).fetchone()
        source_changed = ((source_path is not _UNSET and source_path != book_before['source_path'])
                          or (source_kind is not None and source_kind != book_before['source_kind']))
        unchanged = (not content_changed and new_tags == json.loads(old['tags_json'] or '[]')
                     and new_importance == old['importance'] and new_kind == old['engram_type']
                     and new_event == old['event_ts'] and new_actor == old['actor']
                     and new_location == old['location_json']
                     and json.loads(new_metadata) == json.loads(old['source_metadata_json']) and not source_changed)
        if unchanged:
            return {'chapter_id': chapter_id, 'record_uid': old['record_uid'], 'revision': old['revision'],
                    'content_changed': False, 'embeddings_dropped': 0, 'title': new_title,
                    'tags': new_tags, 'importance': new_importance, 'noop': True}

        # v3.9.0 — re-scan content for secrets on content change
        embed_disabled_new = old.get("embed_disabled", 0)
        embed_disable_reason_new = old.get("embed_disable_reason")
        if source_kind in ('code', 'config'):
            embed_disabled_new = 1
            embed_disable_reason_new = f'source_kind={source_kind}'
        if content_changed and scan_content_for_secrets:
            secret_reason = scan_content_for_secrets(f'{new_title}\n{new_spr}\n{new_raw}')
            if secret_reason:
                embed_disabled_new = 1
                embed_disable_reason_new = secret_reason

        # Archive before changing the book container, so source/title history stays
        # attached to the prior revision. Access statistics do not create revisions.
        native_records.archive(con, old, 'update')
        if source_path is not _UNSET or source_kind is not None:
            book = con.execute('SELECT source_path,source_kind FROM books WHERE id=?', (old['book_id'],)).fetchone()
            con.execute('UPDATE books SET source_path=?,source_kind=? WHERE id=?',
                        (book['source_path'] if source_path is _UNSET else source_path,
                         source_kind or book['source_kind'], old['book_id']))
        if title is not None and title != old["title"]:
            new_slug = slugify(title)
            collision = con.execute(
                "SELECT id FROM books WHERE shelf_id=(SELECT shelf_id FROM books WHERE id=?) AND slug=? AND id != ?",
                (old["book_id"], new_slug, old["book_id"]),
            ).fetchone()
            if collision:
                raise SystemExit(
                    f"update_chapter: title slug '{new_slug}' already used by book {collision['id']} "
                    f"on the same shelf; choose a different title"
                )
            con.execute(
                "UPDATE books SET title=?, slug=?, updated_at=? WHERE id=?",
                (new_title, new_slug, now_ts(), old["book_id"]),
            )

        delete_chapter_fts(con, old)
        con.execute(
            """
            UPDATE chapters SET title=?, spr=?, raw=?, tokens=?, importance=?, updated_at=?, tags_json=?, embed_disabled=?, embed_disable_reason=?,revision=revision+1,engram_type=?,event_ts=?,actor=?,location_json=?,source_metadata_json=?
            WHERE id=?
            """,
            (
                new_title,
                new_spr,
                new_raw,
                token_estimate(new_raw),
                new_importance,
                now_ts(),
                json.dumps(new_tags),
                embed_disabled_new,
                embed_disable_reason_new,
                new_kind, new_event, new_actor, new_location, new_metadata,
                chapter_id,
            ),
        )
        insert_chapter_fts(con, chapter_id, new_title, new_spr, new_raw, json.dumps(new_tags))

        # The book container reflects the last content mutation, consistent with
        # upsert_book() bumping updated_at on every add_text.
        con.execute(
            "UPDATE books SET updated_at=? WHERE id=?",
            (now_ts(), old["book_id"]),
        )

        embeddings_dropped = 0
        if content_changed or (embed_disabled_new and not old.get("embed_disabled", 0)):
            cur = con.execute("DELETE FROM chapter_embeddings WHERE chapter_id=?", (chapter_id,))
            embeddings_dropped = cur.rowcount

        if own_connection:
            con.commit()
        return {
            "chapter_id": chapter_id,
            "content_changed": content_changed,
            "embeddings_dropped": embeddings_dropped,
            "title": new_title,
            "tags": new_tags,
            "importance": new_importance,
            "embed_disabled": embed_disabled_new,
            "embed_disable_reason": embed_disable_reason_new,
            "revision": old['revision'] + 1,
            "record_uid": old['record_uid'],
        }

    finally:
        if own_connection:
            con.close()


def history(chapter_id):
    """Native pre-images only; signed projections keep history in their owner."""
    init_db()
    con = connect()
    try:
        rows = con.execute('SELECT snapshot_json,reason,archived_at FROM chapter_revisions WHERE chapter_id=? ORDER BY revision', (chapter_id,)).fetchall()
        from same_being_sync import source_history
        originals = source_history(con, chapter_id)
        return originals + [{**json.loads(r['snapshot_json']), 'revision_reason': r['reason'], 'archived_at': r['archived_at']} for r in rows]
    finally:
        con.close()


def history_search(query, limit=12, record_uids=None):
    if not tokenize_query(query) or limit <= 0:
        return []
    init_db()
    con = connect()
    try:
        clauses, scope_params = _filter_clauses_and_params(record_uids=record_uids)
        scope = ' AND (p.active IS NULL OR p.active=1)'
        if clauses:
            scope += ' AND ' + ' AND '.join(clauses)
        words = fts_query_string(query)
        params = [words, *scope_params]
        _one_moment(con)
        aside = set_aside.marks(con)
        stays = [one['stays_id'] for one in aside.values() if 'stays' in one]
        if stays:
            # Setting one aside keeps its version before, with the same text: a search must not bring the pair back with it.
            there = ' AND c.id IN (SELECT value FROM json_each(?))' + scope
            found = {row[0] for source, key in (('chapters_fts f', 'JOIN chapters c ON c.id=f.rowid'),
                     ('chapter_revisions_fts f', 'JOIN chapter_revisions r ON r.id=f.rowid JOIN chapters c ON c.id=r.chapter_id'))
                     for row in con.execute(f'SELECT c.id FROM {source} {key} LEFT JOIN daimon_projections p ON p.chapter_id=c.id '
                                            f'WHERE {source.split()[0]} MATCH ?' + there, (words, json.dumps(stays), *scope_params))}
            scope += ' AND c.id NOT IN (SELECT value FROM json_each(?))'
            params.append(json.dumps([cid for cid, one in aside.items() if one.get('stays_id') in found]))
        rows = con.execute('SELECT r.snapshot_json,r.reason,r.archived_at FROM chapter_revisions_fts f '
                           'JOIN chapter_revisions r ON r.id=f.rowid JOIN chapters c ON c.id=r.chapter_id '
                           'LEFT JOIN daimon_projections p ON p.chapter_id=c.id WHERE chapter_revisions_fts MATCH ? '+scope+
                           ' ORDER BY bm25(chapter_revisions_fts) LIMIT ?', (*params, limit)).fetchall()
        return [{**json.loads(r['snapshot_json']), 'revision_reason': r['reason'], 'archived_at': r['archived_at'],
                 'historical': True} for r in rows]
    finally:
        con.close()


def delete_chapter(chapter_id, prune_book=True):
    """Delete a chapter and its dependent rows (v3.8.0+).

    chapter_embeddings and chapter_links are removed by the ON DELETE
    CASCADE declared in the schema (connect() enables PRAGMA foreign_keys).
    The FTS row needs the explicit contentless-table delete. When the parent
    book is left without chapters it is pruned too (disable with
    prune_book=False).

    The report includes title + sha256 of the deleted raw content so the
    caller can archive it before or after the fact if needed.
    """
    init_db()
    con = connect()
    # Read the exact pre-image under the writer lock: another curator must not
    # update the chapter between the FTS deletion values and the row deletion.
    con.execute('BEGIN IMMEDIATE')
    row = con.execute(
        "SELECT id, book_id, title, spr, raw, tags_json,record_uid FROM chapters WHERE id=?",
        (chapter_id,),
    ).fetchone()
    if not row:
        con.close()
        raise SystemExit(f"chapter not found: {chapter_id}")
    if con.execute(
        "SELECT 1 FROM daimon_projections WHERE chapter_id=?", (chapter_id,)
    ).fetchone():
        con.close()
        raise SystemExit(
            "projection-managed chapters cannot be changed through generic delete"
        )

    title = row["title"]
    raw_sha256 = text_hash(row["raw"] or "")
    embeddings_removed = con.execute(
        "SELECT COUNT(*) FROM chapter_embeddings WHERE chapter_id=?", (chapter_id,)
    ).fetchone()[0]
    links_removed = con.execute(
        "SELECT COUNT(*) FROM chapter_links WHERE src_chapter_id=? OR dst_chapter_id=?",
        (chapter_id, chapter_id),
    ).fetchone()[0]

    delete_chapter_fts(con, row)
    revisions_removed = native_records.forget_history(con, row['record_uid'])
    con.execute("DELETE FROM chapters WHERE id=?", (chapter_id,))

    book_deleted = False
    remaining = con.execute(
        "SELECT COUNT(*) FROM chapters WHERE book_id=?", (row["book_id"],)
    ).fetchone()[0]
    if prune_book and remaining == 0:
        con.execute("DELETE FROM books WHERE id=?", (row["book_id"],))
        book_deleted = True

    con.commit()
    con.close()
    return {
        "chapter_id": chapter_id,
        "title": title,
        "raw_sha256": raw_sha256,
        "embeddings_removed": embeddings_removed,
        "revisions_removed": revisions_removed,
        "links_removed": links_removed,
        "book_deleted": book_deleted,
    }


def log_query(query_text, budget_tokens, result_count, null_retrieval, details):
    init_db()
    con = connect()
    con.execute(
        """
        INSERT INTO queries_log(query_text, budget_tokens, result_count, null_retrieval, details_json, created_at)
        VALUES(?, ?, ?, ?, ?, ?)
        """,
        (query_text, budget_tokens, result_count, int(null_retrieval), json.dumps(details), now_ts()),
    )
    con.commit()
    con.close()


def stats():
    init_db()
    con = connect()
    out = {
        "db_path": str(DB_PATH),
        "shelves": con.execute("SELECT COUNT(*) FROM shelves").fetchone()[0],
        "books": con.execute("SELECT COUNT(*) FROM books").fetchone()[0],
        "chapters": con.execute("SELECT COUNT(*) FROM chapters").fetchone()[0],
        "embeddings": con.execute("SELECT COUNT(*) FROM chapter_embeddings").fetchone()[0],
        "links": con.execute("SELECT COUNT(*) FROM chapter_links").fetchone()[0],
        "suggestions": con.execute(
            "SELECT COUNT(*) FROM link_suggestions WHERE status='candidate'"
        ).fetchone()[0],
        "suggestions_total": con.execute("SELECT COUNT(*) FROM link_suggestions").fetchone()[0],
        "queries": con.execute("SELECT COUNT(*) FROM queries_log").fetchone()[0],
        "embed_disabled": con.execute(
            "SELECT COUNT(*) FROM chapters WHERE embed_disabled=1"
        ).fetchone()[0],
        "embed_disabled_by_reason": [
            dict(row)
            for row in con.execute(
                """
                SELECT embed_disable_reason AS reason, COUNT(*) AS count
                FROM chapters
                WHERE embed_disabled=1 AND embed_disable_reason IS NOT NULL
                GROUP BY embed_disable_reason
                ORDER BY count DESC
                """
            ).fetchall()
        ],
        "embedding_sets": [
            dict(row)
            for row in con.execute(
                """
                SELECT provider, model, COUNT(*) AS count
                FROM chapter_embeddings
                GROUP BY provider, model
                ORDER BY count DESC, provider ASC, model ASC
                """
            ).fetchall()
        ],
    }
    con.close()
    return out


def bootstrap():
    _require_config('bootstrap')
    fd = _lock_maintenance()
    try:
        if DB_PATH.exists():
            raise SystemExit('bootstrap requires a new database; use init for an existing pool')
        init_db()
        bootstrap_docs = load_bootstrap_docs()
        loaded = []
        for path, shelf, title, tags in bootstrap_docs:
            if not Path(path).exists():
                continue
            chapter_id = add_file(path, shelf_name=shelf, title=title, tags=tags, importance=0.8)
            loaded.append((path, chapter_id))

        title_to_id = {}
        for _, _, title, _ in bootstrap_docs:
            res = search(title, limit=1)
            if res:
                title_to_id[title] = res[0]["id"]

        def maybe_link(src_title, dst_title, link_type):
            src = title_to_id.get(src_title)
            dst = title_to_id.get(dst_title)
            if src and dst:
                add_link(src, dst, link_type)

        maybe_link("openclaw-roadmap", "openclaw-master-plan", "related_to")
        maybe_link("openclaw-master-plan", "openclaw-architecture", "depends_on")
        maybe_link("hermes-soul", "hermes-memory-stable", "anchors")
        maybe_link("hermes-user-profile", "hermes-memory-stable", "related_to")

        return loaded
    finally:
        _unlock_maintenance(fd)


def parse_tags(text):
    if not text:
        return []
    return [chunk.strip() for chunk in text.split(",") if chunk.strip()]



# --- doctor (v3.2+): audit plugin layout for sibling collisions ---

import re as _re_doctor


def _parse_plugin_yaml(path: Path) -> dict:
    """Extract the minimum we need from plugin.yaml without requiring PyYAML.
    Returns a dict with keys: name, version, provides_hooks (list). Any missing
    field becomes None / empty list. Multi-line or nested YAML beyond the flat
    keys above is not attempted — plugin.yaml in the kit format is flat enough.
    """
    out = {"name": None, "version": None, "provides_hooks": []}
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return out
    in_hooks = False
    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            if in_hooks and line and not line.startswith((" ", "\t", "-")):
                in_hooks = False
            continue
        if in_hooks:
            if line.startswith("-") or line.startswith(("  -", " -", "\t-")):
                item = stripped.lstrip("-").strip().strip("\"\'")
                if item:
                    out["provides_hooks"].append(item)
                continue
            else:
                in_hooks = False
        m = _re_doctor.match(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*:\s*(.*)$", stripped)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        val = val.strip("\"\'")
        if key == "name" and val:
            out["name"] = val
        elif key == "version" and val:
            out["version"] = val
        elif key == "provides_hooks":
            if val:
                out["provides_hooks"] = [x.strip().strip("\"\'[]") for x in val.split(",") if x.strip()]
            else:
                in_hooks = True
    return out


def _doctor_hermes_home() -> Path | None:
    """Resolve HERMES_HOME from env cascade. Returns None if not set."""
    for key in ("HMK_HERMES_HOME", "HERMES_HOME"):
        v = os.environ.get(key)
        if v:
            return Path(v)
    return None


def doctor() -> dict:
    """Audit the Hermes plugin layout for common foot-guns.

    Detects:
      - Sibling collisions: two or more plugin dirs with the same `name:` in
        their plugin.yaml. Hermes loads ALL of them, and the last writer wins
        on hooks — silent source of state corruption.
      - Suspicious suffixes: directories under plugins/ matching .bak/.old/
        .prev/.vNN. These belong under plugin-backups/ — sibling placement
        causes the backup to register as an active plugin.

    Output: JSON with keys:
      ok: bool  (False if any issue found)
      hermes_home: resolved HERMES_HOME path (or null)
      plugins_dir: scanned directory (or null)
      plugins: list of dicts (dir_name, name, version, hooks)
      issues: list of dicts (kind, detail, dirs)
    """
    out = {
        "ok": True,
        "hermes_home": None,
        "plugins_dir": None,
        "plugins": [],
        "issues": [],
    }
    hh = _doctor_hermes_home()
    if not hh or not hh.exists():
        out["ok"] = False
        out["issues"].append({
            "kind": "no_hermes_home",
            "detail": "HMK_HERMES_HOME / HERMES_HOME not set or directory does not exist",
            "dirs": [],
        })
        return out
    out["hermes_home"] = str(hh)
    plugins_dir = hh / "plugins"
    if not plugins_dir.exists():
        out["ok"] = False
        out["issues"].append({
            "kind": "no_plugins_dir",
            "detail": f"{plugins_dir} does not exist",
            "dirs": [],
        })
        return out
    out["plugins_dir"] = str(plugins_dir)

    # Collect loadable plugins (anything with a valid plugin.yaml)
    by_name: dict = {}
    suspect = []
    SUSPECT_RE = _re_doctor.compile(r"\.(bak|old|prev|orig)(\.[a-zA-Z0-9_-]+)?$|\.v\d+(\.\d+)*(\.bak)?$")
    for child in sorted(plugins_dir.iterdir()):
        if not child.is_dir():
            continue
        manifest = child / "plugin.yaml"
        if not manifest.exists():
            continue
        meta = _parse_plugin_yaml(manifest)
        entry = {
            "dir_name": child.name,
            "name": meta["name"],
            "version": meta["version"],
            "hooks": meta["provides_hooks"],
        }
        out["plugins"].append(entry)
        if meta["name"]:
            by_name.setdefault(meta["name"], []).append(child.name)
        if SUSPECT_RE.search(child.name):
            suspect.append(child.name)

    # Name collisions
    for name, dirs in by_name.items():
        if len(dirs) > 1:
            out["ok"] = False
            out["issues"].append({
                "kind": "name_collision",
                "detail": (
                    f"multiple plugin directories declare name={name!r}. "
                    "Hermes loads all of them and their hooks run in parallel; "
                    "the last writer wins. Move stale copies to plugin-backups/."
                ),
                "dirs": dirs,
            })

    # Suspect directory suffixes
    if suspect:
        out["ok"] = False
        out["issues"].append({
            "kind": "suspect_suffix",
            "detail": (
                "directory names match backup/old patterns. Even if unreferenced "
                "in config.yaml, Hermes will load them if they contain a valid "
                "plugin.yaml. Move to plugin-backups/ to silence."
            ),
            "dirs": suspect,
        })

    return out


PLACE_HELP = ('where it happened, only if it was away from where its person lives: '
              '{"place": "...", "country": "...", "timezone": "America/Costa_Rica"}')


def place_given(text):
    try:
        return native_records.place(json.loads(text))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def main():
    parser = argparse.ArgumentParser(description="DaimonMemoryKit local memory control")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    sub.add_parser("bootstrap")
    sub.add_parser("stats")
    sub.add_parser("embed-config")

    p_add_text = sub.add_parser("add-text")
    p_add_text.add_argument("--shelf", required=True, choices=sorted(DEFAULT_SHELVES))
    p_add_text.add_argument("--title", required=True)
    p_add_text.add_argument("--raw", required=True)
    p_add_text.add_argument("--tags", default="")
    p_add_text.add_argument("--importance", type=float, default=0.5)
    p_add_text.add_argument("--type", choices=['episodic','semantic','procedural'])
    p_add_text.add_argument("--event-ts", type=int)
    p_add_text.add_argument("--actor")
    p_add_text.add_argument("--location-json", type=place_given, help=PLACE_HELP)
    p_add_text.add_argument("--summary", help="Self-contained selected recall text; stored as SPR")
    p_add_text.add_argument("--metadata-json", help="Attributed native source metadata; never signed authority")
    add_mode = p_add_text.add_mutually_exclusive_group()
    add_mode.add_argument("--if-revision", type=int)
    add_mode.add_argument("--create-only", action="store_true",
                          help="create only if the shelf has no record of this title; a present one is a conflict")
    add_mode.add_argument("--once", action="store_true",
                          help="write once per --metadata-json source_event_id: create, acknowledge the "
                               "same first write, or refuse a different one; titles may repeat")
    p_add_text.add_argument("--check", action="store_true",
                            help="with --once: say whether it is already written, by the same comparison, "
                                 "and write nothing")

    p_add_file = sub.add_parser("add-file")
    p_add_file.add_argument("--shelf", required=True, choices=sorted(DEFAULT_SHELVES))
    p_add_file.add_argument("--path", required=True)
    p_add_file.add_argument("--title")
    p_add_file.add_argument("--tags", default="")
    p_add_file.add_argument("--importance", type=float, default=0.5)

    def _add_filter_args(p):
        """Add --shelf/--exclude-shelf/--tag/--exclude-tag (CSV) to a subparser.
        Used on retrieval commands. Default empty = no filter (back-compat)."""
        p.add_argument("--shelf", default="", help="CSV of shelves to include (e.g. plans,evidence,mc-episodic)")
        p.add_argument("--exclude-shelf", default="", help="CSV of shelves to exclude")
        p.add_argument("--tag", default="", help="CSV of tags to require (any-match via JSON1 json_each)")
        p.add_argument("--exclude-tag", default="", help="CSV of tags to exclude")

    p_search = sub.add_parser("search")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--limit", type=int, default=8)
    _add_filter_args(p_search)

    p_pack = sub.add_parser("pack")
    p_pack.add_argument("--query", required=True)
    p_pack.add_argument("--budget", type=int, default=4000)
    p_pack.add_argument("--limit", type=int, default=8)
    p_pack.add_argument("--threshold", type=float, default=0.60)
    _add_filter_args(p_pack)

    p_expand = sub.add_parser("expand")
    p_expand.add_argument("--id", type=int, required=True)
    p_history = sub.add_parser('history', help='preserved native pre-images for a current chapter')
    p_history.add_argument('--id', type=int, required=True)
    p_history_search = sub.add_parser('history-search', help='lexical search of preserved native history')
    p_history_search.add_argument('--query', required=True)
    p_history_search.add_argument('--limit', type=int, default=12)

    p_update = sub.add_parser("update", help="update a chapter in place (content/title/tags/importance)")
    p_update.add_argument("--id", type=int)
    p_update.add_argument("--record-uid", help="the record's immutable UID, resolved inside the write transaction")
    p_update.add_argument("--raw", help="new content (recomputed spr; drops stored embeddings)")
    p_update.add_argument("--title", help="new title (keeps book title/slug in sync)")
    p_update.add_argument("--tags", help="CSV of tags; replaces the tag set when provided")
    p_update.add_argument("--importance", type=float)
    p_update.add_argument('--type', choices=['episodic','semantic','procedural'])
    event_time = p_update.add_mutually_exclusive_group()
    event_time.add_argument('--event-ts', type=int)
    event_time.add_argument('--clear-event-time', action='store_true')
    p_update.add_argument('--actor')
    happened_at = p_update.add_mutually_exclusive_group()
    happened_at.add_argument('--location-json', type=place_given, help=PLACE_HELP)
    happened_at.add_argument('--clear-location', action='store_true')
    p_update.add_argument('--summary')
    p_update.add_argument('--metadata-json')
    p_update.add_argument('--if-revision', type=int)

    p_aside = sub.add_parser('set-aside', help='of two records that tell the same with other words, give one in searches; '
                             'for who has read both, one pair at a time')
    p_aside.add_argument('--record-uid', required=True, help='the one that is set aside')
    p_aside.add_argument('--if-revision', type=int, required=True, help='the revision that you read')
    chosen = p_aside.add_mutually_exclusive_group(required=True)
    chosen.add_argument('--same-as', help='the UID of the one that stays')
    chosen.add_argument('--undo', action='store_true', help='give it again')
    p_aside.add_argument('--why', help='why they are the same; needed with --same-as')

    p_delete = sub.add_parser("delete", help="delete a chapter (cascades embeddings/links; prunes empty book)")
    p_delete.add_argument("--id", type=int, required=True)
    p_delete.add_argument("--keep-book", action="store_true", help="keep the parent book even if left empty")

    p_link = sub.add_parser("link")
    p_link.add_argument("--src", type=int, required=True)
    p_link.add_argument("--dst", type=int, required=True)
    p_link.add_argument("--type", required=True)
    p_link.add_argument("--weight", type=float, default=1.0)
    p_link.add_argument("--note")

    p_suggest = sub.add_parser("suggest-links", help="discover link candidates via vector similarity")
    p_suggest.add_argument("--chapter-id", type=int, help="suggest links for a single chapter (omit for all)")
    p_suggest.add_argument("--limit", type=int, default=8, help="max suggestions per chapter (default 8)")
    p_suggest.add_argument("--min-score", type=float, default=0.0)
    p_suggest.add_argument("--provider", default=default_embed_provider())
    p_suggest.add_argument("--model")

    p_review = sub.add_parser("review-links", help="review link suggestions (list/accept/reject)")
    p_review.add_argument("--status", help="filter by status (candidate/accepted/rejected)")
    p_review.add_argument("--limit", type=int, default=50, help="max suggestions to list")
    p_review.add_argument("--accept", type=int, help="accept suggestion by id")
    p_review.add_argument("--reject", type=int, help="reject suggestion by id")
    p_review.add_argument("--note", help="reviewer note (for accept/reject)")

    p_embed = sub.add_parser("embed-backfill")
    p_embed.add_argument("--provider", default=default_embed_provider())
    p_embed.add_argument("--model")
    p_embed.add_argument("--batch-size", type=int, default=8)
    p_embed.add_argument("--record-uid", action="append", help="Restrict maintenance to selected stable records")
    p_embed.add_argument("--limit", type=int, default=0)
    p_embed.add_argument("--all", action="store_true", help="recompute even if embeddings already exist")

    p_sem = sub.add_parser("semantic-search")
    p_sem.add_argument("--query", required=True)
    p_sem.add_argument("--limit", type=int, default=8)
    p_sem.add_argument("--provider", default=default_embed_provider())
    p_sem.add_argument("--model")
    _add_filter_args(p_sem)

    p_navigation = sub.add_parser("hybrid-search", help="Read-only hybrid navigation; inspect originals before treating candidates as evidence")
    p_navigation.add_argument("--query", required=True)
    p_navigation.add_argument("--limit", type=int, default=8)
    p_navigation.add_argument("--record-uid", action="append", help="Search only selected stable records in the bound pool")

    p_hybrid = sub.add_parser("hybrid-pack", help="Select automatic context using the relevance threshold and token budget")
    p_hybrid.add_argument("--query", required=True)
    p_hybrid.add_argument("--budget", type=int, default=4000)
    p_hybrid.add_argument("--limit", type=int, default=8)
    p_hybrid.add_argument("--threshold", type=float, default=0.40)
    p_hybrid.add_argument("--provider", default=default_embed_provider())
    p_hybrid.add_argument("--model")
    _add_filter_args(p_hybrid)

    p_engram = sub.add_parser("engram-pack", help="RRF over episodic+semantic+procedural buckets")
    p_engram.add_argument("--query", required=True)
    p_engram.add_argument("--budget", type=int, default=4000)
    p_engram.add_argument("--limit", type=int, default=8)
    p_engram.add_argument("--threshold", type=float, default=0.30)
    p_engram.add_argument("--provider", default=default_embed_provider())
    p_engram.add_argument("--model")
    p_engram.add_argument("--rrf-k", type=int, default=60, help="RRF k parameter")
    p_engram.add_argument("--quota-episodic", type=int, default=2)
    p_engram.add_argument("--quota-semantic", type=int, default=4)
    p_engram.add_argument("--quota-procedural", type=int, default=2)
    _add_filter_args(p_engram)

    sub.add_parser("doctor", help="audit HERMES_HOME/plugins/ for sibling collisions + suspect suffixes")

    args = parser.parse_args()

    if args.command == "init":
        init_db()
        print(json.dumps({"ok": True, "db_path": str(DB_PATH)}, indent=2))
    elif args.command == "bootstrap":
        loaded = bootstrap()
        print(json.dumps({"ok": True, "loaded": loaded, "stats": stats()}, indent=2))
    elif args.command == "stats":
        print(json.dumps(stats(), indent=2))
    elif args.command == "embed-config":
        print(json.dumps(embeddings_capabilities(), indent=2, ensure_ascii=False))
    elif args.command == "add-text" and args.check:
        if not args.once:
            parser.error("--check goes with --once")  # alone it would look like a check and write
        receipt = check_once(args.shelf, args.raw,
                             metadata=json.loads(args.metadata_json) if args.metadata_json else None)
        print(json.dumps({"ok": True, **receipt}, indent=2, ensure_ascii=False))
    elif args.command == "add-text" and args.once:
        receipt = create_once(
            args.shelf, args.title, args.raw,
            metadata=json.loads(args.metadata_json) if args.metadata_json else None,
            tags=parse_tags(args.tags), importance=args.importance,
            engram_type=args.type, event_ts=args.event_ts, actor=args.actor, location=args.location_json, summary=args.summary,
        )
        print(json.dumps({"ok": True, **receipt}, indent=2, ensure_ascii=False))
    elif args.command == "add-text" and args.create_only:
        receipt = create_text(
            args.shelf, args.title, args.raw,
            tags=parse_tags(args.tags),
            importance=args.importance,
            engram_type=args.type, event_ts=args.event_ts, actor=args.actor, location=args.location_json,
            metadata=json.loads(args.metadata_json) if args.metadata_json else None,
            summary=args.summary,
        )
        print(json.dumps({"ok": True, **receipt}, indent=2, ensure_ascii=False))
    elif args.command == "add-text":
        cid = add_text(
            shelf_name=args.shelf,
            title=args.title,
            raw=args.raw,
            tags=parse_tags(args.tags),
            importance=args.importance,
            engram_type=args.type, event_ts=args.event_ts, actor=args.actor, location=args.location_json,
            metadata=json.loads(args.metadata_json) if args.metadata_json else None,
            expected_revision=args.if_revision, summary=args.summary,
        )
        print(json.dumps({"ok": True, "chapter_id": cid}, indent=2))
    elif args.command == "add-file":
        cid = add_file(
            path=args.path,
            shelf_name=args.shelf,
            title=args.title,
            tags=parse_tags(args.tags),
            importance=args.importance,
        )
        print(json.dumps({"ok": True, "chapter_id": cid}, indent=2))
    elif args.command == "search":
        print(json.dumps(search(
            args.query, limit=args.limit,
            shelves=args.shelf, exclude_shelves=args.exclude_shelf,
            tags=args.tag, exclude_tags=args.exclude_tag,
        ), indent=2))
    elif args.command == "pack":
        print(json.dumps(pack(
            args.query, budget_tokens=args.budget, limit=args.limit, threshold=args.threshold,
            shelves=args.shelf, exclude_shelves=args.exclude_shelf,
            tags=args.tag, exclude_tags=args.exclude_tag,
        ), indent=2))
    elif args.command == "expand":
        print(json.dumps(expand(args.id), indent=2))
    elif args.command == 'history':
        print(json.dumps(history(args.id), indent=2, ensure_ascii=False))
    elif args.command == 'history-search':
        print(json.dumps(history_search(args.query, args.limit), indent=2, ensure_ascii=False))
    elif args.command == 'set-aside':
        if args.undo and args.why:
            parser.error('--why goes with --same-as')
        print(json.dumps({'ok': True, **set_aside.decide(sys.modules[__name__], args.record_uid, args.if_revision,
                                                         args.same_as, args.why)}, indent=2, ensure_ascii=False))
    elif args.command == "update":
        if args.id is None and args.record_uid is None:
            parser.error("update needs --id or --record-uid")
        result = update_chapter(
            args.id,
            content=args.raw,
            title=args.title,
            tags=parse_tags(args.tags) if args.tags is not None else None,
            importance=args.importance,
            engram_type=args.type,
            event_ts=None if args.clear_event_time else (args.event_ts if args.event_ts is not None else _UNSET),
            actor=args.actor if args.actor is not None else _UNSET,
            location=None if args.clear_location else (args.location_json if args.location_json is not None else _UNSET),
            metadata=json.loads(args.metadata_json) if args.metadata_json else None,
            expected_revision=args.if_revision, summary=args.summary,
            record_uid=args.record_uid,
        )
        print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    elif args.command == "delete":
        result = delete_chapter(args.id, prune_book=not args.keep_book)
        print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    elif args.command == "link":
        add_link(args.src, args.dst, args.type, args.weight, args.note)
        print(json.dumps({"ok": True}, indent=2))
    elif args.command == "suggest-links":
        result = suggest_links(
            chapter_id=args.chapter_id,
            limit=args.limit,
            min_score=args.min_score,
            provider=args.provider,
            model=args.model,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.command == "review-links":
        if args.accept:
            result = review_link_suggestion(args.accept, "accept", args.note)
        elif args.reject:
            result = review_link_suggestion(args.reject, "reject", args.note)
        else:
            result = list_link_suggestions(status=args.status, limit=args.limit)
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    elif args.command == "embed-backfill":
        result = backfill_embeddings(
            provider=args.provider,
            model=args.model,
            batch_size=args.batch_size,
            limit=args.limit,
            only_missing=not args.all,
            record_uids=args.record_uid,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.command == "semantic-search":
        print(json.dumps(semantic_search(
            args.query, limit=args.limit, provider=args.provider, model=args.model,
            shelves=args.shelf, exclude_shelves=args.exclude_shelf,
            tags=args.tag, exclude_tags=args.exclude_tag,
        ), indent=2, ensure_ascii=False))
    elif args.command == "hybrid-search":
        import memory_navigation
        _require_config("hybrid-search")
        with read_scope(DB_PATH):
            result = memory_navigation.search(sys.modules[__name__], args.query,
                mode='hybrid', limit=args.limit, record_uids=args.record_uid)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.command == "hybrid-pack":
        print(
            json.dumps(
                hybrid_pack(
                    args.query,
                    budget_tokens=args.budget,
                    limit=args.limit,
                    threshold=args.threshold,
                    provider=args.provider,
                    model=args.model,
                    shelves=args.shelf,
                    exclude_shelves=args.exclude_shelf,
                    tags=args.tag,
                    exclude_tags=args.exclude_tag,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    elif args.command == "engram-pack":
        print(
            json.dumps(
                engram_pack(
                    args.query,
                    budget_tokens=args.budget,
                    limit=args.limit,
                    threshold=args.threshold,
                    provider=args.provider,
                    model=args.model,
                    shelves=args.shelf,
                    exclude_shelves=args.exclude_shelf,
                    tags=args.tag,
                    exclude_tags=args.exclude_tag,
                    quotas={
                        "episodic": args.quota_episodic,
                        "semantic": args.quota_semantic,
                        "procedural": args.quota_procedural,
                    },
                    k=args.rrf_k,
                ),
                indent=2,
                ensure_ascii=False,
            )
        )
    elif args.command == "doctor":
        result = doctor()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        raise SystemExit(0 if result["ok"] else 1)
    else:
        raise SystemExit(f"unknown command: {args.command}")


if __name__ == "__main__":
    main()
