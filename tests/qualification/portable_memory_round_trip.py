"""Qualify the DMK CLI against the existing one-file Matrix memory archive."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def cli(pool, command, *args):
    return subprocess.check_output(
        [str(ROOT/'scripts'/command), 'memoryctl.py', *args],
        env={**os.environ, 'HMK_WORKSPACE_ROOT': str(pool),
             'HMK_AGENT_MEMORY_BASE': str(pool), 'HMK_DB_PATH': str(pool/'library.db')},
        text=True, timeout=15,
    )


def run(matrix_root):
    sys.path.insert(0, str(matrix_root))
    from tools import export_being as archive, preserve_memory

    with tempfile.TemporaryDirectory(prefix='dmk-portable-memory-') as scratch:
        case = Path(scratch)
        source = case/'owner-pool'
        source.mkdir()
        cli(source, 'dmk', 'init')
        cli(source, 'dmk', 'add-text', '--shelf', 'episodes', '--title', 'Workshop encounter',
            '--raw', 'An initial report placed the workshop at the north studio.',
            '--metadata-json', json.dumps({'mode': 'reported', 'source_event_id': 'fixture:first'}))
        cli(source, 'hmk', 'add-text', '--shelf', 'library', '--title', 'Workshop tools',
            '--raw', 'Mara brought the prototype clamps to the workshop.')
        with closing(sqlite3.connect(source/'library.db')) as db:
            first, other = [row[0] for row in db.execute('SELECT id FROM chapters ORDER BY id')]
        cli(source, 'dmk', 'update', '--id', str(first), '--if-revision', '1',
            '--raw', 'The reporter corrected the workshop venue to the south studio.',
            '--metadata-json', json.dumps({'mode': 'reported', 'source_event_id': 'fixture:correction'}))
        cli(source, 'dmk', 'link', '--src', str(first), '--dst', str(other), '--type', 'related')
        fingerprint = preserve_memory.database_state(source/'library.db')

        roots = [('memory', source)]
        selection = {'schema': preserve_memory.SELECTION,
                     'hmk': [{'source_id': 'memory-001', 'path': 'library.db'}]}
        profile = case/'profile'
        preserve_memory.build(archive.discover('Fictional being', roots), selection, profile,
                              writers_stopped=True)
        packet = case/'memory.tgz'
        exported = archive.export(archive.discover('Fictional being', roots+[('context', profile)]),
                                  packet, writers_stopped=True)
        # Withdraw both the actual original database and the sidecar input.
        source.rename(case/'offline-original')
        profile.rename(case/'offline-profile')
        stage = case/'received'
        archive.verify(packet, destination=stage, expected_sha256=exported['sha256'])
        report = preserve_memory.verify(stage, 'payload/context-002/memory-preservation.json')
        assert report['complete_available_content']
        pool = stage/'payload/memory-001'
        assert preserve_memory.database_state(pool/'library.db') == fingerprint
        for entry in ('dmk', 'hmk'):
            assert 'south studio' in cli(pool, entry, 'expand', '--id', str(first))
            assert 'north studio' in cli(pool, entry, 'history', '--id', str(first))
        print(json.dumps({'archive_bytes': packet.stat().st_size, 'schema': archive.ARCHIVE_SCHEMA,
                          'database_history_and_links': 'verified', 'entry_points': ['dmk', 'hmk'],
                          'cloud_calls': 0}))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--matrix-root', required=True, type=Path)
    run(p.parse_args().matrix_root.resolve())
