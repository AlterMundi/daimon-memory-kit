"""The launcher fixes runtime, workspace and pool on entry and refuses the rest.

Real pools and the real writer throughout: a write, a verification and a
cleanup go to the pool that was named, through both launchers, or the
invocation is refused with exit 2 and no pool changes.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
POOL_NAMES = (
    "DMK_DB_PATH", "HERMES_DB_PATH", "DMK_AGENT_MEMORY_BASE", "AGENT_MEMORY_BASE",
    "DMK_BASE_DIR", "HERMES_AGENT_MEMORY_BASE", "DMK_VAULT_DIR", "DMK_ENV_FILE",
    "DMK_WORKSPACE_ROOT", "DMK_HERMES_HOME", "HERMES_HOME",
)
LAUNCHERS = ("dmk", "dmk")


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in POOL_NAMES}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra)
    return env


def pool_env(pool: Path) -> dict[str, str]:
    return {"DMK_AGENT_MEMORY_BASE": str(pool), "DMK_DB_PATH": str(pool / "library.db")}


def make_pool(pool: Path, label: str = "m") -> Path:
    """A real pool with one record and one embedding row labelled `label`."""
    pool.mkdir(parents=True)
    for words in (["init"], ["add-text", "--shelf", "episodes", "--title", "seed",
                             "--raw", "x", "--create-only"]):
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "memoryctl.py"), *words],
                       env=clean_env(**pool_env(pool)), check=True, capture_output=True)
    # A connection used as a context manager commits but stays open; close it,
    # or its WAL files can vanish under a copy of the pool taken right after.
    with contextlib.closing(sqlite3.connect(pool / "library.db")) as db, db:
        (chapter,) = db.execute("select id from chapters where title='seed'").fetchone()
        db.execute(
            "insert into chapter_embeddings(chapter_id, provider, model, input_text_hash,"
            " dims, embedding_json, created_at, updated_at) values(?,?,?,?,?,?,?,?)",
            (chapter, "fixture", label, "h", 1, "[0.0]", 0, 0))
    return pool


def read_only(pool: Path) -> str:
    return "file:" + urllib.parse.quote(str(pool / "library.db")) + "?mode=ro"


def present(root: Path) -> list[Path]:
    """Everything under root, apart from the journals SQLite opens beside a database."""
    return sorted(p.relative_to(root) for p in root.rglob("*")
                  if not p.name.endswith(("-shm", "-wal", "-journal")))


def titles(pool: Path) -> list[str]:
    with contextlib.closing(
            sqlite3.connect(read_only(pool), uri=True)) as db:
        return sorted(t for (t,) in db.execute("select title from chapters") if t != "seed")


def embeddings(pool: Path) -> int:
    with contextlib.closing(
            sqlite3.connect(read_only(pool), uri=True)) as db:
        return db.execute("select count(*) from chapter_embeddings").fetchone()[0]


def run(launcher, env, *words, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(launcher), *words], env=env, cwd=cwd,
                          capture_output=True, text=True)


def write(launcher, env, title, cwd=None) -> subprocess.CompletedProcess:
    return run(launcher, env, "memoryctl.py", "add-text", "--shelf", "episodes",
               "--title", title, "--raw", "pools", "--create-only", cwd=cwd)


def journey(launcher, env, title, cwd=None) -> str:
    """Write, verify and clear through one launcher; return what was verified."""
    done = write(launcher, env, title, cwd)
    assert done.returncode == 0, done.stderr
    seen = run(launcher, env, "embed_verify.py", "--json", cwd=cwd)
    assert seen.returncode == 0, seen.stderr
    for label in ("label-a", "label-b"):
        cleared = run(launcher, env, "embed_clear.py", "--provider", "fixture",
                      "--model", label, "--confirm", cwd=cwd)
        assert cleared.returncode == 0, cleared.stderr
    return seen.stdout


@pytest.fixture
def two(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Pool A, pool B, and a workspace whose .env names B in every way."""
    a = make_pool(tmp_path / "A", "label-a")
    b = make_pool(tmp_path / "B", "label-b")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".env").write_text(
        f"DMK_DB_PATH={b}/library.db\nHERMES_DB_PATH={b}/library.db\n"
        f"DMK_AGENT_MEMORY_BASE={b}\nAGENT_MEMORY_BASE={b}\nDMK_BASE_DIR={b}\n"
        f"HERMES_AGENT_MEMORY_BASE={b}\nDMK_VAULT_DIR={b}/vault\n"
        "HERMES_EMBED_PROVIDER=local\n")
    return a, b, workspace


@pytest.mark.parametrize("launcher", LAUNCHERS)
@pytest.mark.parametrize("named", ["base and database", "base alone", "legacy base alone"])
def test_the_callers_pool_is_the_only_one_written_verified_and_cleared(two, launcher, named):
    a, b, workspace = two
    chosen = {"base and database": pool_env(a),
              "base alone": {"DMK_AGENT_MEMORY_BASE": f"{a}/"},
              "legacy base alone": {"DMK_BASE_DIR": str(a)}}[named]
    seen = journey(SCRIPTS / launcher,
                   clean_env(DMK_WORKSPACE_ROOT=str(workspace), **chosen), "chosen")
    assert "label-a" in seen and "label-b" not in seen
    assert titles(a) == ["chosen"] and titles(b) == []
    assert (embeddings(a), embeddings(b)) == (0, 1)


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_with_no_pool_named_the_workspace_env_names_it(two, launcher):
    a, b, workspace = two
    seen = journey(SCRIPTS / launcher, clean_env(DMK_WORKSPACE_ROOT=str(workspace)),
                   "workspace")
    assert "label-b" in seen and "label-a" not in seen
    assert titles(a) == [] and titles(b) == ["workspace"]
    assert (embeddings(a), embeddings(b)) == (1, 0)


@pytest.mark.parametrize("launcher", LAUNCHERS)
@pytest.mark.parametrize("change", [
    # Workspace: relative, or a literal tilde that no shell expanded.
    {"DMK_WORKSPACE_ROOT": "workspace"},
    {"DMK_WORKSPACE_ROOT": "./workspace"},
    {"DMK_WORKSPACE_ROOT": "~/workspace"},
    {"DMK_WORKSPACE_ROOT": "~"},
    {"DMK_WORKSPACE_ROOT": "/nowhere/at/all"},
    # Pool: relative or tilde values under any of its names.
    {"DMK_AGENT_MEMORY_BASE": "A"},
    {"DMK_AGENT_MEMORY_BASE": "./A"},
    {"DMK_AGENT_MEMORY_BASE": "~/A"},
    {"AGENT_MEMORY_BASE": "A"},
    {"DMK_BASE_DIR": "~"},
    {"DMK_AGENT_MEMORY_BASE": "{A}", "DMK_DB_PATH": "A/library.db"},
    {"DMK_AGENT_MEMORY_BASE": "{A}", "HERMES_DB_PATH": "~/A/library.db"},
    {"DMK_AGENT_MEMORY_BASE": "{A}", "DMK_VAULT_DIR": "vault"},
    # Not one pool: part of one, or two of them.
    {"DMK_DB_PATH": "{A}/library.db"},
    {"DMK_VAULT_DIR": "{A}/vault"},
    {"DMK_AGENT_MEMORY_BASE": "{A}", "DMK_BASE_DIR": "{B}"},
    {"DMK_AGENT_MEMORY_BASE": "{A}", "DMK_DB_PATH": "{A}/library.db",
     "HERMES_DB_PATH": "{B}/library.db"},
])
def test_what_is_not_an_absolute_single_pool_is_refused_and_nothing_changes(
        two, tmp_path, launcher, change):
    a, b, workspace = two
    # The same words must not find a pool from the launch directory either:
    # literal "~" and relative trees exist there, with real pools in them.
    for decoy in ("~/workspace/agent-memory", "~/A", "workspace/A", "A/agent-memory"):
        if not (tmp_path / decoy).exists():
            (tmp_path / decoy).parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(a, tmp_path / decoy)
    before = {p: (titles(p), embeddings(p)) for p in tmp_path.rglob("library.db")
              for p in [p.parent]}
    env = clean_env(DMK_WORKSPACE_ROOT=str(workspace), HOME=str(tmp_path / "home"))
    env.update({k: v.replace("{A}", str(a)).replace("{B}", str(b))
                for k, v in change.items()})
    for words in (["memoryctl.py", "add-text", "--shelf", "episodes", "--title", "lost",
                   "--raw", "x", "--create-only"],
                  ["embed_verify.py", "--json"],
                  ["embed_clear.py", "--provider", "fixture", "--model", "label-a",
                   "--confirm"]):
        done = run(SCRIPTS / launcher, env, *words, cwd=tmp_path)
        assert done.returncode == 2, (words, done.stdout, done.stderr)
        assert done.stderr.startswith("dmk: ") and done.stdout == ""
    assert {p: (titles(p), embeddings(p)) for p in before} == before


@pytest.mark.parametrize("launcher", LAUNCHERS)
@pytest.mark.parametrize("line", [
    "DMK_AGENT_MEMORY_BASE=agent-memory",
    "DMK_AGENT_MEMORY_BASE=./agent-memory",
    "DMK_AGENT_MEMORY_BASE='~/agent-memory'",
    "DMK_BASE_DIR=agent-memory",
    "DMK_AGENT_MEMORY_BASE={{WORKSPACE_ROOT}}/agent-memory",
    "DMK_AGENT_MEMORY_BASE=~/agent-memory",
    'DMK_AGENT_MEMORY_BASE="{WS}/agent-memory"',
    "DMK_AGENT_MEMORY_BASE=$PWD/agent-memory",
    "DMK_AGENT_MEMORY_BASE=${DMK_WORKSPACE_ROOT:-$HOME}/agent-memory",
    "DMK_AGENT_MEMORY_BASE=$(pwd)/agent-memory",
    "DMK_AGENT_MEMORY_BASE=`pwd`/agent-memory",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_DB_PATH=$DMK_AGENT_MEMORY_BASE/library.db",
    "DMK_AGENT_MEMORY_BASE={WS}/{{WORKSPACE_ROOT}}/agent-memory",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_HERMES_HOME=$PWD/hh",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_SESSIONS_DIR=~/sessions",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_ENV_FILE={{WORKSPACE_ROOT}}/.env",
    # A trailing comment or a path with a blank? Not guessed.
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory # primary",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\t# primary",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory#primary",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory extra",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_DB_PATH={WS}/agent-memory/library.db # primary",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nDMK_HERMES_HOME=hermes-home # here",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\nthis is not an assignment",
    "DMK_AGENT_MEMORY_BASE={WS}/agent-memory\ncd /tmp",
])
def test_a_workspace_env_with_a_pool_that_is_not_absolute_is_refused(
        tmp_path, launcher, line):
    workspace = tmp_path / "workspace"
    pool = make_pool(workspace / "agent-memory", "label-a")
    (workspace / ".env").write_text(line.replace("{WS}", str(workspace)) + "\n")
    before = present(workspace)
    # From the workspace and from its parent: the same refusal, the same nothing.
    for cwd in (workspace, tmp_path):
        for words in (["memoryctl.py", "add-text", "--shelf", "episodes", "--title", "lost",
                       "--raw", "x", "--create-only"],
                      ["embed_clear.py", "--provider", "fixture", "--model", "label-a",
                       "--confirm"]):
            done = run(SCRIPTS / launcher, clean_env(DMK_WORKSPACE_ROOT=str(workspace)),
                       *words, cwd=cwd)
            assert done.returncode == 2 and done.stderr.startswith("dmk: "), done.stderr
    assert titles(pool) == [] and embeddings(pool) == 1
    # Nothing new appeared either: no second directory or database by another name.
    assert present(workspace) == before
    # A caller that names its pool does not depend on the pool that .env names.
    # A file that is not data at all, or a side path the launcher would have
    # to interpret, is still refused.
    done = write(SCRIPTS / launcher,
                 clean_env(DMK_WORKSPACE_ROOT=str(workspace), **pool_env(pool)), "named")
    if "\n" in line and "DMK_DB_PATH" not in line:
        assert done.returncode == 2 and titles(pool) == []
    else:
        assert done.returncode == 0, done.stderr
        assert titles(pool) == ["named"]


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_the_env_file_never_moves_the_workspace_or_a_named_pool(tmp_path, launcher):
    """The shipped template rendered for another workspace, then for a retired one."""
    a = make_pool(tmp_path / "A" / "agent-memory", "label-a")
    b = make_pool(tmp_path / "B" / "agent-memory", "label-b")
    kit = tmp_path / "kit"
    shutil.copytree(SCRIPTS, kit, ignore=shutil.ignore_patterns("__pycache__"))
    (kit / "where.py").write_text(
        "import os\nprint(os.environ['DMK_WORKSPACE_ROOT'])\nprint(os.getcwd())\n")
    template = (SCRIPTS.parent / ".env.template").read_text().replace(
        "{{AGENT_NAME}}", "fixture")
    env = clean_env(DMK_WORKSPACE_ROOT=str(tmp_path / "A"), **pool_env(a))
    for elsewhere in (tmp_path / "B", tmp_path / "retired"):
        (tmp_path / "A" / ".env").write_text(
            template.replace("{{WORKSPACE_ROOT}}", str(elsewhere)))
        title = f"kept-{elsewhere.name}"
        done = write(kit / launcher, env, title)
        assert done.returncode == 0, done.stderr
        assert title in titles(a) and titles(b) == []
        where = run(kit / launcher, env, "where.py")
        assert where.returncode == 0, where.stderr
        assert where.stdout.split() == [str(tmp_path / "A"), str(tmp_path / "A")]


@pytest.mark.parametrize("name", ["../scripts/memoryctl.py", "/bin/true", ".hidden.py", ""])
def test_a_script_is_named_not_given_as_a_path(two, name):
    a, _b, workspace = two
    done = run(SCRIPTS / "dmk", clean_env(DMK_WORKSPACE_ROOT=str(workspace), **pool_env(a)),
               name, "init")
    assert done.returncode == 2 and done.stderr.startswith("dmk: ")


def test_each_launcher_runs_the_scripts_beside_it_from_any_directory(tmp_path):
    """Two kit copies: a relative launcher must not pick the workspace's scripts."""
    kit, workspace = tmp_path / "kit", tmp_path / "kit" / "ws"
    shutil.copytree(SCRIPTS, kit / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(SCRIPTS, workspace / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__"))
    marker = "import sys\nprint({!r})\n"
    (kit / "scripts" / "which.py").write_text(marker.format("launch kit"))
    (workspace / "scripts" / "which.py").write_text(marker.format("workspace kit"))
    env = clean_env(DMK_WORKSPACE_ROOT=str(workspace))
    for launcher in LAUNCHERS:
        for spelling in (f"./scripts/{launcher}", f"scripts/{launcher}",
                         str(kit / "scripts" / launcher)):
            done = run(spelling, env, "which.py", cwd=kit)
            assert (done.returncode, done.stdout.strip()) == (0, "launch kit"), (
                spelling, done.stderr)
    # With no workspace named, it is the launcher's own kit.
    done = run("./scripts/dmk", clean_env(), "which.py", cwd=kit)
    assert done.stdout.strip() == "launch kit"


def test_a_bound_wrapper_never_takes_its_pool_from_the_env_file(two, tmp_path):
    """The owner-rendered wrapper exports the pool and calls the script itself.

    The env file it names is read for provider settings only, so an env file
    that names another pool changes nothing.
    """
    a, b, workspace = two
    wrapper = tmp_path / "bound-dmk"
    wrapper.write_text(f"""#!/bin/sh
set -eu
target='{SCRIPTS}/'"$1"
shift
export DMK_DB_PATH='{a}/library.db'
export DMK_AGENT_MEMORY_BASE='{a}'
export HERMES_AGENT_MEMORY_BASE='{a}'
export DMK_ENV_FILE='{workspace}/.env'
export DMK_WORKSPACE_ROOT='{workspace}'
cd '{workspace}'
exec '{sys.executable}' -B "$target" "$@"
""")
    wrapper.chmod(0o755)
    done = write(wrapper, clean_env(), "bound")
    assert done.returncode == 0, done.stderr
    assert titles(a) == ["bound"] and titles(b) == []


def test_the_embedding_tools_never_guess_a_pool(tmp_path):
    default = make_pool(tmp_path / "agent-memory", "label-a")
    for script in ("embed_verify.py", "embed_clear.py"):
        words = [sys.executable, "-B", str(SCRIPTS / script), "--provider", "fixture",
                 "--model", "label-a"] + (["--confirm"] if script == "embed_clear.py" else [])
        for env in (clean_env(), clean_env(DMK_BASE_DIR="agent-memory"),
                    clean_env(DMK_DB_PATH="agent-memory/library.db")):
            done = subprocess.run(words, env=env, cwd=tmp_path, capture_output=True, text=True)
            assert done.returncode != 0 and "ERROR" in done.stderr
    assert embeddings(default) == 1


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_the_env_file_is_data_and_cannot_reach_the_launcher(two, tmp_path, launcher):
    """Names the launcher uses inside, and commands, are only text in the file."""
    a, b, workspace = two
    kit = tmp_path / "kit"
    shutil.copytree(SCRIPTS, kit, ignore=shutil.ignore_patterns("__pycache__"))
    (kit / "show.py").write_text(
        "import json, os\nprint(json.dumps({k: os.environ.get(k) for k in "
        "('PLAIN', 'DOUBLE', 'SINGLE', 'SPACED', 'WORKSPACE', 'DMK_WORKSPACE_ROOT',"
        " 'DMK_AGENT_MEMORY_BASE', 'DMK_VAULT_DIR', 'DMK_HERMES_HOME')}"
        " | {'cwd': os.getcwd()}))\n")
    marker = tmp_path / "ran"
    (workspace / ".env").write_text(
        f"CALLER_BASE=\nPOOL_BASE={b}\nPOOL_DB={b}/library.db\nWORKSPACE={tmp_path}\n"
        f"SCRIPT_DIR={tmp_path}\nTARGET=/bin/true\nDMK_WORKSPACE_ROOT={tmp_path}\n"
        f"DMK_AGENT_MEMORY_BASE={b}\nDMK_DB_PATH={b}/library.db\nDMK_VAULT_DIR={b}/vault\n"
        f"PLAIN=$(touch {marker}) `touch {marker}` $HOME\n"
        'DOUBLE="two words $HOME"\n'
        "SINGLE='it stays $literal'\n"
        "  export SPACED=  kept  \n"
        "DMK_HERMES_HOME=hermes-home\n")
    env = clean_env(DMK_WORKSPACE_ROOT=str(workspace), **pool_env(a))
    seen = journey(kit / launcher, env, "data")
    assert "label-a" in seen and "label-b" not in seen
    assert titles(a) == ["data"] and titles(b) == []
    assert (embeddings(a), embeddings(b)) == (0, 1)
    assert not marker.exists()
    shown = []
    for cwd in (tmp_path, workspace):
        done = run(kit / launcher, env, "show.py", cwd=cwd)
        assert done.returncode == 0, done.stderr
        shown.append(done.stdout)
    assert shown[0] == shown[1]
    import json
    assert json.loads(shown[0]) == {
        "PLAIN": f"$(touch {marker}) `touch {marker}` $HOME",
        "DOUBLE": "two words $HOME", "SINGLE": "it stays $literal", "SPACED": "kept",
        "WORKSPACE": str(tmp_path), "DMK_WORKSPACE_ROOT": str(workspace),
        "DMK_AGENT_MEMORY_BASE": str(a), "DMK_VAULT_DIR": None,
        "DMK_HERMES_HOME": f"{workspace}/hermes-home", "cwd": str(workspace)}


@pytest.mark.parametrize("launcher", LAUNCHERS)
@pytest.mark.parametrize("side", [
    {"DMK_HERMES_HOME": "~/hh"}, {"DMK_SESSIONS_DIR": "$PWD/s"},
    {"DMK_ENV_FILE": "{{WORKSPACE_ROOT}}/.env"}, {"DMK_WORKSPACE_ROOT": "$HOME/ws"},
])
def test_a_callers_side_path_is_literal_too(two, launcher, side):
    a, b, workspace = two
    done = write(SCRIPTS / launcher,
                 clean_env(**{"DMK_WORKSPACE_ROOT": str(workspace), **pool_env(a), **side}),
                 "lost")
    assert done.returncode == 2 and done.stderr.startswith("dmk: ")
    assert titles(a) == [] and titles(b) == []


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_a_quoted_path_with_blanks_and_a_hash_is_one_literal_path(tmp_path, launcher):
    workspace = tmp_path / "workspace"
    pool = make_pool(workspace / "my pool #1", "label-a")
    (workspace / ".env").write_text(
        f"# a comment line stays a comment\n  # so does an indented one\n"
        f"DMK_AGENT_MEMORY_BASE='{pool}'\n")
    seen = journey(SCRIPTS / launcher, clean_env(DMK_WORKSPACE_ROOT=str(workspace)), "quoted",
                   cwd=tmp_path)
    assert "label-a" in seen
    assert titles(pool) == ["quoted"] and embeddings(pool) == 0
    assert sorted(p.name for p in workspace.iterdir()) == [".env", "my pool #1"]


@pytest.mark.parametrize("launcher", LAUNCHERS)
@pytest.mark.parametrize("key", [
    "PATH", "HOME", "IFS", "ENV", "BASH_ENV", "SHELL", "CDPATH", "LD_PRELOAD",
    "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME",
])
def test_the_env_file_cannot_set_how_the_process_starts(two, tmp_path, launcher, key):
    """Not even for a caller that named its pool: the file does not pick the interpreter."""
    a, b, workspace = two
    elsewhere = tmp_path / "bin"
    elsewhere.mkdir()
    marker = tmp_path / "other-interpreter-ran"
    (elsewhere / "python3").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (elsewhere / "python3").chmod(0o755)
    (workspace / ".env").write_text(f"{key}={elsewhere}\n")
    done = write(SCRIPTS / launcher,
                 clean_env(DMK_WORKSPACE_ROOT=str(workspace), **pool_env(a)), "lost")
    assert done.returncode == 2 and key in done.stderr
    assert titles(a) == [] and titles(b) == [] and not marker.exists()


@pytest.mark.parametrize("launcher", LAUNCHERS)
def test_settings_reach_the_script_in_its_environment_and_never_on_a_command_line(
        two, tmp_path, launcher):
    a, _b, workspace = two
    kit = tmp_path / "kit"
    shutil.copytree(SCRIPTS, kit, ignore=shutil.ignore_patterns("__pycache__"))
    (kit / "show.py").write_text(
        "import json, os, sys\n"
        "line = open('/proc/self/cmdline', 'rb').read().split(b'\\0')\n"
        "parent = open(f'/proc/{os.getppid()}/cmdline', 'rb').read()\n"
        "print(json.dumps({'argv': sys.argv, 'cmdline': [w.decode() for w in line if w],\n"
        "    'key': os.environ.get('NVIDIA_API_KEY'), 'profile': os.environ.get('DMK_RETRIEVAL_PROFILE'),\n"
        "    'leak': b'fixture-secret' in parent, 'exe': sys.executable}))\n")
    if not Path("/proc/self/cmdline").exists():
        pytest.skip("needs /proc")
    (workspace / ".env").write_text(
        "NVIDIA_API_KEY=fixture-secret\nDMK_RETRIEVAL_PROFILE=general\nDMK_AGENT_NAME=fixture\n")
    done = run(kit / launcher, clean_env(DMK_WORKSPACE_ROOT=str(workspace), **pool_env(a)),
               "show.py", "one", "two words")
    assert done.returncode == 0, done.stderr
    import json
    shown = json.loads(done.stdout)
    assert shown["key"] == "fixture-secret" and shown["profile"] == "general"
    assert shown["argv"] == [str(kit / "show.py"), "one", "two words"]
    assert shown["cmdline"] == [shown["exe"], str(kit / "show.py"), "one", "two words"]
    assert "fixture-secret" not in " ".join(shown["cmdline"]) and not shown["leak"]


BOOTSTRAP = SCRIPTS / "bootstrap_agent.py"


@pytest.mark.parametrize("parent", [
    "plain", "two words", "trial#2", "tab\there", "all three #\tof them"])
def test_a_bootstrapped_workspace_is_one_its_own_launchers_accept(tmp_path, parent):
    workspace = tmp_path / parent / "alpha"
    made = subprocess.run([sys.executable, "-B", str(BOOTSTRAP), str(workspace)],
                          env=clean_env(), capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    pool, elsewhere = workspace / "agent-memory", tmp_path / "elsewhere"
    elsewhere.mkdir()
    for launcher in LAUNCHERS:
        started = run(workspace / "scripts" / launcher, clean_env(), "memoryctl.py", "init",
                      cwd=elsewhere)
        assert started.returncode == 0, started.stderr
        done = write(workspace / "scripts" / launcher, clean_env(), f"via-{launcher}",
                     cwd=elsewhere)
        assert done.returncode == 0, done.stderr
    assert titles(pool) == ["via-dmk", "via-dmk"]
    assert present(elsewhere) == []


@pytest.mark.parametrize("mark", ["'", '"', "$", "`", "{{", "}}", "\n"])
def test_bootstrap_refuses_a_workspace_its_launchers_would_refuse(tmp_path, mark):
    workspace = tmp_path / f"odd{mark}name" / "alpha"
    made = subprocess.run([sys.executable, "-B", str(BOOTSTRAP), str(workspace)],
                          env=clean_env(), capture_output=True, text=True)
    assert made.returncode == 2, made.stdout
    assert "workspace path" in made.stderr
    assert present(tmp_path) == []
