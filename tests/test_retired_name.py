"""The project's former name does not come back: not in a file, not in a file name."""
import ast
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
NAME = 'h' + 'mk'

# Each file by its path, never a folder, with why it keeps the name.
EXCEPTIONS = {
    'scripts/legacy_names.py': 'what is still recognised when something old is read',
    'scripts/legacy_convert.py': 'the one-time conversion; deleted when the last installation has updated',
    'tests/test_legacy_names.py': 'its tests',
    'docs/dmk-naming.md': 'states this rule',
    'CHANGELOG.md': 'releases up to 3.24.0, and the one that retires the name',
    'templates/plugins/dialogue-handoff/__init__.py': 'verbatim copy of a release of another repository',
    'templates/plugins/dialogue-handoff/plugin.yaml': 'the same',
    # Dated plans, reviews and observations: what was written then.
    'docs/codex-native-memory-review.md': '2026-10-07',
    'docs/codex-native-producer-diagnostic.md': '2026-10-12',
    'docs/codex-provider-plan.md': '2026-10-06 to 2026-11-28',
    'docs/dmk-rename-status.md': '2026-12-03 to 2026-12-14',
    'docs/durable-recall-plan.md': '2026-10-06 to 2026-11-28',
    'docs/experience-consolidation-mechanisms.md': '2026-10-07',
    'docs/field-memory-convergence.md': '2026-10-12',
    'docs/general-memory-review.md': '2026-10-06',
    'docs/integrated-memory-plan.md': '2026-10-14',
    'docs/lifelong-memory-portability-review.md': '2026-10-07',
    'docs/mariano-memory-research-review.md': '2026-10-07',
    'docs/migration-v3.md': 'the v2 to v3 migration',
}
READERS = {'codex_projection', 'legacy_native_sync', 'portable_capture', 'same_being_sync'}


def git(*args):
    done = subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, text=True)
    if done.returncode not in (0, 1):
        pytest.skip('not a Git checkout')
    return done.stdout.splitlines()


def test_only_the_listed_files_have_the_former_name():
    # --untracked: a new file is seen before it is committed. -I: chance bytes of an image are no name.
    found = set(git('grep', '-I', '-i', '-l', '--untracked', NAME))
    if not git('ls-files', 'README.md'):
        pytest.skip('not a Git checkout')
    assert found - set(EXCEPTIONS) == set(), 'the former name came back'
    assert set(EXCEPTIONS) - found == set(), 'an exception that is no longer needed'


def test_no_file_is_called_by_the_former_name():
    assert [name for name in git('ls-files', '--cached', '--others', '--exclude-standard') if NAME in name.lower()] == []


def test_only_readers_know_the_old_identifiers():
    importers = set()
    for path in (ROOT / 'scripts').glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            names = ([node.module] if isinstance(node, ast.ImportFrom) else
                     [a.name for a in node.names] if isinstance(node, ast.Import) else [])
            assert 'legacy_convert' not in names, path.name
            if 'legacy_names' in names:
                importers.add(path.stem)
    assert importers == READERS
