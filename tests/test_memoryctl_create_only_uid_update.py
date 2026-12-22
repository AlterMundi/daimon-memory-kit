"""Create-if-absent and UID-conditional update in the native writer.

Both checks must live inside the writer's `BEGIN IMMEDIATE` transaction:
a title check before `add-text` lets a concurrent create replace the first
record, and an integer chapter id resolved before `update` can name another
record after SQLite reuses the row id. These tests use real memoryctl
processes on a throwaway pool.
"""
from __future__ import annotations

import importlib.util as iu
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
MEMORYCTL = SCRIPTS / "memoryctl.py"


def _load(monkeypatch, base: Path):
    monkeypatch.setenv("HMK_AGENT_MEMORY_BASE", str(base))
    monkeypatch.delenv("HMK_DB_PATH", raising=False)
    name = "memoryctl_create_only_under_test"
    sys.modules.pop(name, None)
    spec = iu.spec_from_file_location(name, MEMORYCTL)
    mod = iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


@pytest.fixture
def mc(tmp_path, monkeypatch):
    base = tmp_path / "agent-memory"
    base.mkdir()
    mod = _load(monkeypatch, base)
    mod.init_db()
    return mod


def _env(mc):
    return {**os.environ, "HMK_DB_PATH": str(mc.DB_PATH), "PYTHONPATH": str(SCRIPTS)}


def _cli(mc, *argv):
    return subprocess.Popen([sys.executable, "-B", str(MEMORYCTL), *argv], env=_env(mc),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _rows(mc, title):
    con = mc.connect()
    try:
        return [dict(r) for r in con.execute(
            "SELECT id, record_uid, revision, raw, title FROM chapters WHERE title=?", (title,))]
    finally:
        con.close()


def _history_count(mc):
    con = mc.connect()
    try:
        return con.execute("SELECT count(*) FROM chapter_revisions").fetchone()[0]
    finally:
        con.close()


def test_create_text_returns_committed_receipt(mc):
    receipt = mc.create_text("library", "Same title", "first text")
    rows = _rows(mc, "Same title")
    assert receipt["created"] is True
    assert receipt["record_uid"] == rows[0]["record_uid"]
    assert receipt["revision"] == 1 == rows[0]["revision"]
    assert receipt["chapter_id"] == rows[0]["id"]


def test_second_create_of_a_title_is_a_conflict_and_preserves_revision_one(mc):
    first = mc.create_text("library", "Same title", "first text")
    with pytest.raises(SystemExit, match="native record conflict"):
        mc.create_text("library", "Same title", "second text")
    rows = _rows(mc, "Same title")
    assert len(rows) == 1
    assert rows[0]["record_uid"] == first["record_uid"]
    assert rows[0]["revision"] == 1
    assert rows[0]["raw"] == "first text"
    assert _history_count(mc) == 0


def test_default_add_text_still_replaces(mc):
    """The existing replacement behavior of add-text is unchanged."""
    mc.add_text("library", "Same title", "first text")
    mc.add_text("library", "Same title", "second text")
    assert _rows(mc, "Same title")[0]["revision"] == 2


def test_create_only_takes_no_expected_revision(mc):
    with pytest.raises(ValueError):
        mc.add_text("library", "t", "x", create_only=True, expected_revision=1)


def test_concurrent_cli_creates_of_one_title_commit_exactly_one(mc):
    # Hold the writer lock so both processes are waiting on it, then release.
    gate = sqlite3.connect(mc.DB_PATH, timeout=30)
    gate.execute("BEGIN IMMEDIATE")
    procs = [_cli(mc, "add-text", "--create-only", "--shelf", "library", "--title", "Same title",
                  "--raw", f"text of caller {n}") for n in (1, 2)]
    time.sleep(1.0)
    gate.rollback()
    gate.close()
    results = [(p.wait(timeout=60), *p.communicate()) for p in procs]
    ok = [json.loads(out) for code, out, _ in results if code == 0]
    refused = [err for code, _, err in results if code != 0]
    assert len(ok) == 1 and len(refused) == 1, results
    assert "native record conflict" in refused[0]
    rows = _rows(mc, "Same title")
    assert len(rows) == 1
    assert rows[0]["record_uid"] == ok[0]["record_uid"]
    assert rows[0]["revision"] == 1 == ok[0]["revision"]
    assert rows[0]["raw"].startswith("text of caller")
    assert _history_count(mc) == 0


def test_update_by_record_uid_compares_uid_and_revision(mc):
    first = mc.create_text("library", "First", "first text")
    with pytest.raises(SystemExit, match="native revision conflict"):
        mc.update_chapter(None, content="changed", record_uid=first["record_uid"], expected_revision=2)
    report = mc.update_chapter(None, content="changed", record_uid=first["record_uid"], expected_revision=1)
    assert report["record_uid"] == first["record_uid"]
    assert report["revision"] == 2


def test_update_by_stale_uid_never_reaches_a_reused_row_id(mc):
    first = mc.create_text("library", "First", "first text")
    mc.delete_chapter(first["chapter_id"])
    second = mc.create_text("library", "Second", "second text")
    assert second["chapter_id"] == first["chapter_id"]  # SQLite reused the row id
    with pytest.raises(SystemExit, match="native record conflict"):
        mc.update_chapter(None, content="first's correction", record_uid=first["record_uid"], expected_revision=1)
    with pytest.raises(SystemExit, match="native record conflict"):
        mc.update_chapter(first["chapter_id"], content="first's correction",
                          record_uid=first["record_uid"], expected_revision=1)
    rows = _rows(mc, "Second")
    assert rows[0]["revision"] == 1 and rows[0]["raw"] == "second text"
    assert _history_count(mc) == 0


def test_cli_correction_racing_maintenance_that_reuses_the_row_id(mc):
    """The correction is launched by UID while maintenance holds the writer
    lock, removes First and adds Second on the same row id."""
    first = mc.create_text("library", "First", "first text")
    maint = mc.connect()
    maint.execute("BEGIN IMMEDIATE")
    proc = _cli(mc, "update", "--record-uid", first["record_uid"], "--if-revision", "1",
                "--raw", "first's correction")
    time.sleep(1.0)
    mc.delete_chapter_fts(maint, maint.execute("SELECT * FROM chapters WHERE id=?",
                                               (first["chapter_id"],)).fetchone())
    maint.execute("DELETE FROM chapters WHERE id=?", (first["chapter_id"],))
    mc.add_text("library", "Second", "second text", _con=maint, create_only=True)
    maint.commit()
    maint.close()
    code = proc.wait(timeout=60)
    _, err = proc.communicate()
    assert code != 0 and "native record conflict" in err
    rows = _rows(mc, "Second")
    assert rows[0]["id"] == first["chapter_id"]
    assert rows[0]["revision"] == 1 and rows[0]["raw"] == "second text"


def test_cli_create_and_update_receipts(mc):
    out = subprocess.run([sys.executable, "-B", str(MEMORYCTL), "add-text", "--create-only", "--shelf", "episodes",
                          "--title", "Receipt", "--raw", "text"], env=_env(mc), capture_output=True, text=True,
                         check=True).stdout
    created = json.loads(out)
    assert created["ok"] and created["revision"] == 1 and created["record_uid"]
    out = subprocess.run([sys.executable, "-B", str(MEMORYCTL), "update", "--record-uid", created["record_uid"],
                          "--if-revision", "1", "--raw", "corrected"], env=_env(mc), capture_output=True,
                         text=True, check=True).stdout
    updated = json.loads(out)
    assert updated["record_uid"] == created["record_uid"] and updated["revision"] == 2
    refused = subprocess.run([sys.executable, "-B", str(MEMORYCTL), "add-text", "--create-only", "--if-revision", "1",
                              "--shelf", "episodes", "--title", "Receipt", "--raw", "x"], env=_env(mc),
                             capture_output=True, text=True)
    assert refused.returncode != 0


def test_once_writes_one_record_per_source_event_and_titles_may_repeat(mc):
    """`add-text --once`: the source event is the identity, decided in the writer's transaction;
    `--create-only` keeps refusing a present title for its callers."""
    meta = lambda event: dict(source_event_id=event, source_version='fixture/v1', mode='reported')  # noqa: E731
    a = mc.create_once('library', 'Same title', 'First text.', metadata=meta('r#1'))
    b = mc.create_once('library', 'Same title', 'Second text.', metadata=meta('r#2'))
    assert a['created'] and b['created'] and a['record_uid'] != b['record_uid']
    again = mc.create_once('library', 'Another title', 'First text.\r\n', metadata=meta('r#1'))
    assert (again['created'], again['record_uid'], again['title']) == (False, a['record_uid'], 'Same title')
    mc.update_chapter(None, record_uid=a['record_uid'], content='First text, corrected.')
    corrected = mc.create_once('library', 'Same title', 'First text.', metadata=meta('r#1'))
    assert not corrected['created'] and corrected['revision'] == 2  # compared with its first revision
    for raw, metadata in (('Other text.', meta('r#1')), ('First text.', dict(meta('r#1'), mode='inferred'))):
        with pytest.raises(SystemExit, match='native record conflict'):
            mc.create_once('library', 'Same title', raw, metadata=metadata)
    mc.add_text('library', 'Copy', 'Second text.', metadata=meta('r#2'), replace=False)
    with pytest.raises(SystemExit, match='2 records carry this source event'):
        mc.create_once('library', 'Same title', 'Second text.', metadata=meta('r#2'))
    with pytest.raises(SystemExit, match='native record conflict'):
        mc.create_text('library', 'Same title', 'Third text.')


def test_once_finds_the_event_in_the_first_revision_after_an_update_changed_it(mc):
    """SabioAstra on #153 (5001c2b4): an update that changed or removed source_event_id made the
    retry create a second record. The first revision in the history still names it."""
    meta = lambda event: dict(source_event_id=event, source_version='fixture/v1', mode='reported')  # noqa: E731
    for event, later in (('r#1', dict(source_version='fixture/v1', mode='reported')), ('r#2', meta('other#9'))):
        first = mc.create_once('library', f'Title {event}', f'Text {event}.', metadata=meta(event))
        mc.update_chapter(None, record_uid=first['record_uid'], metadata=later)
        again = mc.create_once('library', f'Title {event}', f'Text {event}.', metadata=meta(event))
        assert (again['created'], again['record_uid'], again['revision']) == (False, first['record_uid'], 2)
        with pytest.raises(SystemExit, match='written differently'):
            mc.create_once('library', f'Title {event}', 'Another text.', metadata=meta(event))
    con = mc.connect()
    assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 2
    con.close()
