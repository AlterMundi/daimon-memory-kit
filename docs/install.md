# Install

Receiving bodies install a versioned release tag cut from `main`, not a
branch checkout: see [releases.md](releases.md). The clone below is for
development and local evaluation.

## Minimum Requirements

- Python 3.11+
- SQLite with FTS5
- `pdftotext` for PDFs
- `pandoc` recommended for heterogeneous formats

## Base Setup

```bash
git clone https://github.com/AlterMundi/daimon-memory-kit.git
cd daimon-memory-kit
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

## Workspace bootstrap

```bash
python3 scripts/bootstrap_workspace.py --workspace /path/to/workspace --with-wiki-templates
```

## Variables

The workspace gets its own `.env`. Copy the example and edit:

```bash
cd /path/to/workspace
cp .env.example .env
$EDITOR .env
```

`.env.example` is the template: replace every `{{WORKSPACE_ROOT}}` with the workspace's absolute path (the bootstrap scripts do this when they render it). Workspace and pool paths must be absolute; a relative path, a literal `~` or an unrendered placeholder is refused. The template writes each path in single quotes, so a workspace path with a blank or a `#` is read as one literal path; keep the quotes when you fill it in by hand. The bootstrap refuses a workspace path containing a quote, `$`, a backquote, `{{`/`}}` or a line break, because the launcher would refuse the `.env` rendered from it.

An existing `.env` under a directory whose path has a blank or a `#` needs its path values put in single quotes in place (`DMK_DB_PATH='/srv/my data/agent-memory/library.db'`); nothing else in the file changes.

Paths you can set:

- `DMK_BASE_DIR` — where memory state / DB live (absolute path)
- `DMK_DB_PATH` — the SQLite library (absolute path; defaults to `library.db` in the memory base)
- `DMK_WORKSPACE_ROOT` — the launcher's parent directory unless the caller sets it (absolute path); a value in `.env` is ignored
- `DMK_HERMES_HOME` — your Hermes Agent home (only relevant if you use the optional plugin)
- `DMK_AGENT_MEMORY_BASE` — alias for `DMK_BASE_DIR`, used by the plugin
- `DMK_SESSIONS_DIR` — overrides `$DMK_HERMES_HOME/sessions`
- `DMK_DIALOGUE_HANDOFF_PATH` — direct path to the handoff file (rarely needed)

## Running the tooling

Use `dmk`; `dmk` remains a compatible alias with the same `DMK_*` configuration:

```bash
./scripts/dmk memoryctl.py init
./scripts/dmk memoryctl.py add-text --shelf library --title foo --raw "content" --tags t1
./scripts/dmk memoryctl.py add-text --create-only --shelf library --title bar --raw "content"   # conflict if "bar" exists
./scripts/dmk memoryctl.py update --record-uid UID --if-revision 1 --raw "corrected"           # conflict if UID or revision moved
./scripts/dmk memoryctl.py hybrid-pack --query "something" --budget 1800
./scripts/dmk continuityctl.py show  # engineering notes only, not dialogue
```

The wrapper fixes three things on entry and never reinterprets them: the runtime (the scripts beside the launcher, wherever it was started from), the workspace (`DMK_WORKSPACE_ROOT`, or the launcher's parent directory) and the pool. It then reads `.env` as data, `cd`s to the workspace and runs the named script, so invocation from any directory gives the same result.

The pool is the caller's when the caller names one, and otherwise the one `.env` names; `.env` never moves the workspace and never replaces a caller's pool. Name the memory base (`DMK_AGENT_MEMORY_BASE`); the database defaults to its `library.db`. Every pool variable is set to that one resolved pool, so writing, verifying and clearing use the same place through `dmk` and `dmk`. The wrapper refuses with exit 2, before anything runs: a workspace, base, database or vault path that is not absolute; a database or vault named without its base; two different bases or databases; and a script given as a path instead of a name. `.env` is read as literal `KEY=value` lines and never executed: nothing in it is expanded. A path value may be bare or in single quotes; one that starts with `~` or contains `$`, a backquote or `{{`/`}}` is refused, as is a line that is not an assignment. A bare path value with a blank or a `#` in it is refused rather than guessed to be a path with a trailing comment: put comments on their own lines, and put a path that really contains those characters in single quotes. The file configures the application, not the process that runs it: `PATH`, `HOME`, `IFS`, `ENV`, `BASH_ENV`, `SHELL`, `CDPATH`, `LD_*`, `DYLD_*` and `PYTHON*` are refused there, the interpreter is the caller's `python3` fixed before the file is read, and the file's settings reach the script in its environment only, never on a command line. Other settings are passed on exactly as written, minus one pair of surrounding quotes. `DMK_ENV_FILE`, `DMK_HERMES_HOME`, `DMK_SESSIONS_DIR` and `DMK_DIALOGUE_HANDOFF_PATH` may be relative to the workspace under the same literal rule; consumers that read their `HERMES_*` aliases directly, without this launcher, need absolute rendered paths.

## Dependencies

Install once from the repo:

```bash
cd /path/to/daimon-memory-kit
pip install -r requirements.txt
# for local embeddings (optional):
pip install -r requirements-local-embeddings.txt
```

## Native continuity and optional dialogue compatibility

New workspaces select `dmk-memory`, native file stores disabled, and explicit
`plugins.disabled: [dialogue-handoff]`. Use Hermes `/resume`, selected native
history and `/goal` for conversational re-entry. No dialogue plugin is needed
for DMK prefetch or librarian. See [native-continuity.md](native-continuity.md)
for targeted migration and deprecated `rehydrate` behavior.

Existing standalone dialogue opt-ins are preserved, but no longer installed or
upgraded by DMK bootstrap. [dialogue-handoff.md](dialogue-handoff.md) describes
explicit compatibility installation. Do not blindly restart a shared gateway
or overwrite an independently repaired plugin as part of DMK setup.

## Smoke test

Before relying on a fresh install, run the smoke test once from the repo:

```bash
./scripts/smoke-test.sh
```

It exercises bootstrap → init → add-text → search → pack → upgrade, in a throwaway temp workspace.

## Initialization

From the workspace, or after exporting the required variables:

```bash
python3 scripts/memoryctl.py init
python3 scripts/memoryctl.py stats
python3 scripts/memoryctl.py embed-config
```

## Optional Local Embeddings

```bash
pip install -r requirements-local-embeddings.txt
```

Do not assume CPU compatibility without testing it.
