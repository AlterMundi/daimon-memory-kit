"""A write goes to the pool its caller chose, whatever a workspace .env says.

Two real pools and the real writer: only the chosen pool may receive the row,
or neither when the request is refused.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
POOL_NAMES = (
    "HMK_DB_PATH", "HERMES_DB_PATH", "HMK_AGENT_MEMORY_BASE", "AGENT_MEMORY_BASE",
    "HMK_BASE_DIR", "HERMES_AGENT_MEMORY_BASE", "HMK_VAULT_DIR", "HMK_ENV_FILE",
    "HMK_WORKSPACE_ROOT", "HMK_HERMES_HOME", "HERMES_HOME",
)


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in POOL_NAMES}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra)
    return env


def pool_env(pool: Path) -> dict[str, str]:
    return {"HMK_AGENT_MEMORY_BASE": str(pool), "HMK_DB_PATH": str(pool / "library.db")}


def rows(pool: Path) -> list[str]:
    with sqlite3.connect(f"file:{pool / 'library.db'}?mode=ro", uri=True) as db:
        return [title for (title,) in db.execute("select title from chapters")]


@pytest.fixture
def pools(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Pool A, pool B, and a workspace whose .env names B in every way."""
    a, b, workspace = tmp_path / "A", tmp_path / "B", tmp_path / "workspace"
    for pool in (a, b):
        pool.mkdir()
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "init"],
                       env=clean_env(**pool_env(pool)), check=True, capture_output=True)
    workspace.mkdir()
    (workspace / ".env").write_text(
        f"HMK_DB_PATH={b}/library.db\nHERMES_DB_PATH={b}/library.db\n"
        f"HMK_AGENT_MEMORY_BASE={b}\nAGENT_MEMORY_BASE={b}\nHMK_BASE_DIR={b}\n"
        f"HERMES_AGENT_MEMORY_BASE={b}\nHMK_VAULT_DIR={b}/vault\n"
        "HERMES_EMBED_PROVIDER=local\n")
    return a, b, workspace


def write(command: list[str], env: dict[str, str], title: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        command + ["add-text", "--shelf", "episodes", "--title", title,
                   "--raw", "two pools", "--create-only"],
        env=env, capture_output=True, text=True)


def test_the_workspace_wrapper_keeps_the_pool_its_caller_chose(pools):
    a, b, workspace = pools
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(workspace), **pool_env(a)), "chosen")
    assert done.returncode == 0, done.stderr
    assert rows(a) == ["chosen"] and rows(b) == []


def test_a_selection_that_is_not_one_pool_is_refused_before_anything_runs(pools):
    a, b, workspace = pools
    wrapper = [str(SCRIPTS / "dmk"), "memoryctl.py"]
    root = {"HMK_WORKSPACE_ROOT": str(workspace)}
    # A database or a vault without a base: the rest is not borrowed from B.
    for partial in ({"HMK_DB_PATH": str(a / "library.db")},
                    {"HMK_VAULT_DIR": str(a / "vault")},
                    # Two bases, or two databases, are not one pool.
                    {"HMK_AGENT_MEMORY_BASE": str(a), "HMK_BASE_DIR": str(b)},
                    {"HMK_AGENT_MEMORY_BASE": str(a), "HMK_DB_PATH": str(a / "library.db"),
                     "HERMES_DB_PATH": str(b / "library.db")}):
        done = write(wrapper, clean_env(**root, **partial), "partial")
        assert done.returncode == 2 and done.stderr.startswith("dmk: ")
        assert rows(a) == [] and rows(b) == []


def test_a_base_alone_is_a_whole_pool_for_every_script(pools):
    """Only the base is named: every script, not only the writer, uses its database.

    The workspace's default `agent-memory` directory is another pool with the
    same embedding set; the cleanup must clear the caller's and leave it alone.
    """
    a, b, workspace = pools
    default = workspace / "agent-memory"
    default.mkdir()
    subprocess.run([sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "init"],
                   env=clean_env(**pool_env(default)), check=True, capture_output=True)
    (workspace / ".env").write_text(f"HMK_DB_PATH={a}/library.db\n")
    env = clean_env(HMK_WORKSPACE_ROOT=str(workspace), HMK_AGENT_MEMORY_BASE=str(a))
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"], env, "by-base")
    assert done.returncode == 0, done.stderr
    assert rows(a) == ["by-base"] and rows(b) == [] and rows(default) == []

    def embeddings(pool: Path) -> int:
        with sqlite3.connect(pool / "library.db") as db:
            return db.execute("select count(*) from chapter_embeddings").fetchone()[0]

    for pool in (a, default):
        subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "add-text", "--shelf",
             "episodes", "--title", "embedded", "--raw", "x", "--create-only"],
            env=clean_env(**pool_env(pool)), check=True, capture_output=True)
        with sqlite3.connect(pool / "library.db") as db:
            (chapter,) = db.execute(
                "select id from chapters where title='embedded'").fetchone()
            db.execute(
                "insert into chapter_embeddings(chapter_id, provider, model, input_text_hash,"
                " dims, embedding_json, created_at, updated_at) values(?,?,?,?,?,?,?,?)",
                (chapter, "fixture", "m", "h", 1, "[0.0]", 0, 0))
        assert embeddings(pool) == 1
    for script in ("embed_verify.py", "embed_clear.py"):
        done = subprocess.run(
            [str(SCRIPTS / "dmk"), script, "--provider", "fixture", "--model", "m"]
            + (["--confirm"] if script == "embed_clear.py" else []),
            env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    assert embeddings(a) == 0 and embeddings(default) == 1


def test_relative_paths_are_anchored_to_the_workspace_the_caller_came_in_with(tmp_path):
    """The workspace .env is the shipped template rendered for another workspace.

    It reassigns the workspace root itself; the caller's relative pool must
    still mean the caller's workspace.
    """
    a, b = tmp_path / "A", tmp_path / "B"
    for workspace in (a, b):
        (workspace / "agent-memory").mkdir(parents=True)
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "init"],
                       env=clean_env(**pool_env(workspace / "agent-memory")),
                       check=True, capture_output=True)
    template = (SCRIPTS.parent / ".env.template").read_text()
    (a / ".env").write_text(
        template.replace("{{WORKSPACE_ROOT}}", str(b)).replace("{{AGENT_NAME}}", "fixture"))
    for number, chosen in enumerate((
            {"HMK_AGENT_MEMORY_BASE": "agent-memory", "HMK_DB_PATH": "agent-memory/library.db"},
            {"HMK_AGENT_MEMORY_BASE": "./agent-memory/"},
            {"HMK_BASE_DIR": "agent-memory", "HMK_VAULT_DIR": "agent-memory/vault"})):
        done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                     clean_env(HMK_WORKSPACE_ROOT=str(a), **chosen), f"relative-{number}")
        assert done.returncode == 0, done.stderr
    assert rows(a / "agent-memory") == ["relative-0", "relative-1", "relative-2"]
    assert rows(b / "agent-memory") == []
    # With no pool named, the template's workspace is used, as before.
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(a)), "fallback")
    assert done.returncode == 0, done.stderr
    assert rows(b / "agent-memory") == ["fallback"]


def test_a_caller_that_chose_no_pool_still_gets_the_workspace_pool(pools):
    a, b, workspace = pools
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(workspace)), "workspace")
    assert done.returncode == 0, done.stderr
    assert rows(a) == [] and rows(b) == ["workspace"]


def test_the_compatibility_alias_keeps_the_pool_too(pools):
    a, b, workspace = pools
    done = write([str(SCRIPTS / "hmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(workspace), **pool_env(a)), "alias")
    assert done.returncode == 0, done.stderr
    assert rows(a) == ["alias"] and rows(b) == []


def test_a_bound_wrapper_never_takes_its_pool_from_the_env_file(pools, tmp_path):
    """The owner-rendered wrapper exports the pool and calls the script itself.

    The env file it names is read for provider settings only, so an env file
    that names another pool changes nothing.
    """
    a, b, workspace = pools
    wrapper = tmp_path / "bound-dmk"
    wrapper.write_text(f"""#!/bin/sh
set -eu
target='{SCRIPTS}/'"$1"
shift
export HMK_DB_PATH='{a}/library.db'
export HMK_AGENT_MEMORY_BASE='{a}'
export HERMES_AGENT_MEMORY_BASE='{a}'
export HMK_ENV_FILE='{workspace}/.env'
export HMK_WORKSPACE_ROOT='{workspace}'
cd '{workspace}'
exec '{sys.executable}' -B "$target" "$@"
""")
    wrapper.chmod(0o755)
    done = write([str(wrapper), "memoryctl.py"], clean_env(), "bound")
    assert done.returncode == 0, done.stderr
    assert rows(a) == ["bound"] and rows(b) == []


def embedding_rows(pool: Path) -> int:
    with sqlite3.connect(pool / "library.db") as db:
        return db.execute("select count(*) from chapter_embeddings").fetchone()[0]


def seed_embedding(pool: Path) -> None:
    subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "add-text", "--shelf",
         "episodes", "--title", "embedded", "--raw", "x", "--create-only"],
        env=clean_env(**pool_env(pool)), check=True, capture_output=True)
    with sqlite3.connect(pool / "library.db") as db:
        (chapter,) = db.execute("select id from chapters where title='embedded'").fetchone()
        db.execute(
            "insert into chapter_embeddings(chapter_id, provider, model, input_text_hash,"
            " dims, embedding_json, created_at, updated_at) values(?,?,?,?,?,?,?,?)",
            (chapter, "fixture", "m", "h", 1, "[0.0]", 0, 0))


@pytest.mark.parametrize("entry", ["dmk", "hmk"])
@pytest.mark.parametrize("chosen", [
    {"AGENT_MEMORY_BASE": "agent-memory"},
    {"HMK_AGENT_MEMORY_BASE": "agent-memory"},
    {"HMK_AGENT_MEMORY_BASE": "agent-memory", "HMK_DB_PATH": "agent-memory/library.db"},
    {},
])
def test_a_relative_workspace_root_is_applied_once(tmp_path, entry, chosen):
    """`HMK_WORKSPACE_ROOT=ws` from the launch directory means `<launch>/ws`.

    A relative root that is joined again at each step ends in
    `ws/ws/ws/agent-memory`: three real pools sit at those depths, and only
    the first may be written, verified or cleared.
    """
    launch = tmp_path / "launch"
    pools = [launch / "ws" / "agent-memory",
             launch / "ws" / "ws" / "agent-memory",
             launch / "ws" / "ws" / "ws" / "agent-memory"]
    for pool in pools:
        pool.mkdir(parents=True)
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), "init"],
                       env=clean_env(**pool_env(pool)), check=True, capture_output=True)
        seed_embedding(pool)
    if not chosen:
        # No pool named by the caller: the workspace .env names it, relatively.
        (launch / "ws" / ".env").write_text(
            "HMK_WORKSPACE_ROOT=.\nHMK_AGENT_MEMORY_BASE=agent-memory\n"
            "HMK_DB_PATH=./agent-memory/library.db\n")
    env = clean_env(HMK_WORKSPACE_ROOT="ws", **chosen)
    wrapper = str(SCRIPTS / entry)

    def run(*words: str) -> subprocess.CompletedProcess:
        return subprocess.run([wrapper, *words], env=env, cwd=launch,
                              capture_output=True, text=True)

    done = run("memoryctl.py", "add-text", "--shelf", "episodes", "--title", "once",
               "--raw", "relative root", "--create-only")
    assert done.returncode == 0, done.stderr
    assert [sorted(rows(pool)) for pool in pools] == [
        ["embedded", "once"], ["embedded"], ["embedded"]]

    # Seed a second, distinguishable set only where it must not be looked for.
    for pool in pools[1:]:
        with sqlite3.connect(pool / "library.db") as db:
            db.execute("update chapter_embeddings set model='elsewhere'")
    seen = run("embed_verify.py", "--json")
    assert seen.returncode == 0, seen.stderr
    assert '"m"' in seen.stdout and "elsewhere" not in seen.stdout
    for pool in pools[1:]:
        with sqlite3.connect(pool / "library.db") as db:
            db.execute("update chapter_embeddings set model='m'")

    cleared = run("embed_clear.py", "--provider", "fixture", "--model", "m", "--confirm")
    assert cleared.returncode == 0, cleared.stderr
    assert [embedding_rows(pool) for pool in pools] == [0, 1, 1]


def test_a_workspace_root_that_is_not_a_directory_is_refused(tmp_path):
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT="nowhere", HMK_AGENT_MEMORY_BASE="agent-memory"),
                 "lost")
    assert done.returncode == 2 and "workspace root" in done.stderr
