"""Pytest fixtures for dmk-memory provider tests.

Each fixture is scoped to a single test (function scope) so that env-var
mutations don't leak between cases.
"""
from __future__ import annotations

import importlib.util as iu
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

# Resolve plugin __init__.py from the kit layout. CWD-independent.
_PROVIDER_INIT = (
    Path(__file__).resolve().parent.parent
    / "templates"
    / "plugins"
    / "dmk-memory"
    / "__init__.py"
)
_CLI_MODULE = _PROVIDER_INIT.with_name("cli.py")


def _create_chapters_table(con: sqlite3.Connection, *, with_engram: bool) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS shelves (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE
        );
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY,
            shelf_id INTEGER NOT NULL,
            slug TEXT NOT NULL,
            title TEXT,
            source_kind TEXT,
            created_at INTEGER,
            updated_at INTEGER,
            FOREIGN KEY (shelf_id) REFERENCES shelves(id)
        );
        """
    )
    if with_engram:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY,
                book_id INTEGER NOT NULL,
                ordinal INTEGER,
                title TEXT,
                spr TEXT,
                raw TEXT,
                tokens INTEGER,
                importance REAL,
                created_at INTEGER,
                updated_at INTEGER,
                last_access INTEGER,
                access_count INTEGER,
                tags_json TEXT,
                engram_type TEXT NOT NULL DEFAULT 'semantic'
                    CHECK (engram_type IN ('episodic','semantic','procedural')),
                event_ts INTEGER NULL,
                actor TEXT NULL,
                location_json TEXT NULL,
                FOREIGN KEY (book_id) REFERENCES books(id)
            )
            """
        )
    else:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY,
                book_id INTEGER NOT NULL,
                ordinal INTEGER,
                title TEXT,
                spr TEXT,
                raw TEXT,
                tokens INTEGER,
                importance REAL,
                created_at INTEGER,
                updated_at INTEGER,
                last_access INTEGER,
                access_count INTEGER,
                tags_json TEXT,
                FOREIGN KEY (book_id) REFERENCES books(id)
            )
            """
        )


@pytest.fixture
def tmp_db_factory(tmp_path):
    """Build a temp library.db. Caller chooses ENGRAM presence via with_engram.

    Returns a callable: ``factory(with_engram=True)`` -> ``Path`` to the
    base dir (not the .db file). Set ``DMK_AGENT_MEMORY_BASE`` to that base.
    """

    def _make(with_engram: bool = True) -> Path:
        base = tmp_path / "agent-memory"
        base.mkdir(exist_ok=True)
        db_path = base / "library.db"
        con = sqlite3.connect(str(db_path))
        _create_chapters_table(con, with_engram=with_engram)
        con.commit()
        con.close()
        return base

    return _make


@pytest.fixture
def env_isolation(monkeypatch):
    """Clear all relevant env vars so each test starts from a known baseline.

    Tests that need a configured environment should monkeypatch the vars they
    care about *after* this fixture has run.
    """
    for k in (
        "DMK_AGENT_MEMORY_BASE",
        "AGENT_MEMORY_BASE",
        "DMK_BASE_DIR",
        "DMK_DB_PATH",
        "HERMES_DB_PATH",
        "DMK_HERMES_HOME",
        "HERMES_HOME",
        "DMK_PROVIDER_RETRIEVER",
        "DMK_PROVIDER_LIMIT",
        "DMK_PROVIDER_THRESHOLD",
        "DMK_PROVIDER_BUDGET_TOKENS",
        "DMK_PROVIDER_QUOTA_EPISODIC",
        "DMK_PROVIDER_QUOTA_SEMANTIC",
        "DMK_PROVIDER_QUOTA_PROCEDURAL",
        "DMK_PROVIDER_SHELVES",
        "DMK_MEMORYCTL_PATH",
        "HERMES_EMBED_DEVICE",
    ):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def provider_module():
    """Import the plugin's __init__.py via importlib.

    The plugin lives in ``templates/plugins/dmk-memory/`` (with a hyphen),
    which is not a valid Python identifier, so we cannot ``import`` it
    normally. The module is given a stable internal name so repeated imports
    in the same process land on the same object.
    """
    name = "dmk_memory_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = iu.spec_from_file_location(name, _PROVIDER_INIT)
    mod = iu.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


@pytest.fixture
def cli_module():
    """Import the plugin CLI module from its hyphenated template directory."""
    name = "dmk_memory_cli_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = iu.spec_from_file_location(name, _CLI_MODULE)
    mod = iu.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


def _remove_tree(path):
    """Remove a test tree, including the read-only release trees dmk_release seals."""
    import shutil
    import stat

    def writable(function, target, _exc):
        Path(target).parent.chmod(Path(target).parent.stat().st_mode | stat.S_IWUSR)
        try:
            Path(target).chmod(Path(target).stat().st_mode | stat.S_IWUSR)
        except OSError:
            pass
        function(target)
    shutil.rmtree(path, onexc=writable) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=writable)


def cleanup_session_tree(base):
    """Remove this session's own base temp tree, read-only release installs included, and nothing
    else: a sibling with the same owner or prefix is not this session's."""
    base = Path(base)
    if base.is_dir() and not base.is_symlink():
        _remove_tree(base)


def pytest_sessionfinish(session, exitstatus):
    """Leave nothing of this session in the temporary directory (often RAM). Only the session's
    own base temp is removed; it holds read-only installed releases pytest cannot remove."""
    factory = getattr(session.config, '_tmp_path_factory', None)
    base = getattr(factory, '_basetemp', None)
    if base is None or os.environ.get('DMK_KEEP_TEST_TMP'):
        return
    try:
        cleanup_session_tree(base)
    except OSError:
        pass


@pytest.fixture
def systemd_units(monkeypatch, tmp_path):
    """Point dmk_release's worker discovery at a fixture service manager; returns a setter
    taking {unit: [effective argv, ...]} (or unreachable=True)."""
    import dmk_release
    support = Path(__file__).with_name('version_switch_support')
    config = tmp_path / 'systemd-units.json'
    monkeypatch.setenv('FAKE_SYSTEMD', str(config))
    monkeypatch.setattr(dmk_release, 'BUSCTL', (sys.executable, str(support / 'fake_busctl.py'), '--json=short'))

    def units(value=None, unreachable=False):
        config.write_text(json.dumps(dict(units=value or {}, unreachable=unreachable)))
    units()
    return units
