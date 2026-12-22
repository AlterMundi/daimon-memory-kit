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


def test_a_caller_that_chose_only_part_of_a_pool_gets_none_of_the_other(pools):
    a, b, workspace = pools
    # Only the database is named: the .env's base and vault are B's and are
    # not borrowed. The writer refuses for lack of a base; neither pool moves.
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(workspace),
                           HMK_DB_PATH=str(a / "library.db")), "partial")
    assert done.returncode != 0
    assert rows(a) == [] and rows(b) == []
    # Only the base is named: its own database is used.
    done = write([str(SCRIPTS / "dmk"), "memoryctl.py"],
                 clean_env(HMK_WORKSPACE_ROOT=str(workspace),
                           HMK_AGENT_MEMORY_BASE=str(a)), "by-base")
    assert done.returncode == 0, done.stderr
    assert rows(a) == ["by-base"] and rows(b) == []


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
