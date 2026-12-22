"""Versions change only at rest: a read-only count of a worker's unfinished writer work.

Run by `dmk_release.py select` in both directions and by the worker at start
(docs/version-switch.md). It opens database and inbox read-only and reports counts and states,
no content. It recognizes this version's jobs and v3.18.0/v3.18.1 jobs; anything else is unknown.
"""
from __future__ import annotations

import json
import shlex
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import account_reconciliation
import portable_producer
from capturectl import digest

SCHEMA = 'hmk.version-switch/v2'
V3_18_CAPTURE = 'e5688c733b18b295ff49ad901b724a95f7ec9f60f3f74f3a4bb62a04e0a4b057'  # v3.18.0 and v3.18.1
V3_18_ORGANIZATION = frozenset({'owner', 'policy', 'attempt', 'input', 'input_hash', 'state', 'generation',
                                'review', 'revisions', 'receipt', 'review_is_proof'})
TERMINAL = ('applied', 'omitted')


def _read(path):
    return json.loads(path.read_text()) if path.is_file() else None


def _ro(path):
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


def _table(con, name):
    return con.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() is not None


def _version(path, job):
    if path == 'capture':
        if job.get('code_hash') == portable_producer._code_hash():
            return 'this'
        return 'v3.18' if job.get('code_hash') == V3_18_CAPTURE else 'unknown'
    if job.get('writer') == account_reconciliation.writer():
        return 'this'
    return 'v3.18' if 'writer' not in job and set(job) <= V3_18_ORGANIZATION else 'unknown'


def pending(value):
    """Unfinished capture and organization work of one worker profile, and mismatches."""
    state_dir = Path(value['state_dir']).absolute()
    database = Path(value['database']).resolve()
    items, problems = [], []
    work = any(state_dir.glob('batch-*.json')) or any(state_dir.glob('organization-*.json'))
    if not database.is_file():
        return items, ['the profile names no existing database for its recorded work'] if work else []
    owner = None
    if Path(value['inbox']).is_file():
        inbox = _ro(value['inbox'])
        try:
            if _table(inbox, 'producer_owner'):
                row = inbox.execute('SELECT value FROM producer_owner').fetchone()
                owner = json.loads(row[0]) if row else None
        finally:
            inbox.close()
    if owner is None:
        return items, ['the state directory has work but the inbox names no producer'] if work else []
    if owner.get('database') != str(database) or owner.get('state_dir') != str(state_dir):
        return items, ['the inbox belongs to another pool or state directory than this profile names']
    con = _ro(database)
    try:
        ledger = _table(con, 'capture_events')
        for path, index_name, counter, stream in (
                ('capture', 'index.json', 'sequence', 'portable:'),
                ('organization', 'organization-index.json', 'after', 'organization:')):
            index = _read(state_dir / index_name) or {'owner': owner, counter: 0}
            if index.get('owner') != owner:
                problems.append(f'the {path} cursor belongs to another pool or state directory')
                continue
            stream += digest(owner)
            cursor = 0
            events = []
            if ledger:
                row = con.execute('SELECT cursor FROM capture_streams WHERE stream_id=?', (stream,)).fetchone()
                cursor = row[0] if row else 0
                events = con.execute('SELECT sequence,state FROM capture_events WHERE stream_id=? AND sequence>?',
                                     (stream, index[counter])).fetchall()
            if cursor < index[counter]:
                problems.append(f'the pool lacks {path} events that the state directory recorded')
                continue
            sequence = index[counter] + 1
            job = _read(state_dir / (f'batch-{sequence}.json' if path == 'capture' else f'organization-{sequence}.json'))
            if job is None and not events:
                continue
            if job is None or job.get('owner') != owner or any(e['sequence'] != sequence for e in events):
                items.append(dict(path=path, sequence=sequence, state='unknown', version='unknown'))
                continue
            state = ('committed, local cursor not moved' if any(e['state'] in TERMINAL for e in events)
                     else 'staged' if events else 'unfinished')
            items.append(dict(path=path, sequence=sequence, state=state, version=_version(path, job)))
    finally:
        con.close()
    return items, problems


def _run(scripts, profile_path):
    return ' '.join(shlex.quote(str(a)) for a in (sys.executable, scripts / 'memory_runtime.py', 'run',
                                                  '--profile', profile_path))


def inspect(value, profile_path):
    """The check's report: clear, or refused with what is pending and the command that finishes it."""
    here = Path(__file__).resolve().parent
    runtime = here.parent.parent
    items, problems = pending(value)
    finishers = []
    for item in items:
        if item['version'] == 'this':
            scripts = here
        elif item['version'] == 'v3.18':
            scripts = next((runtime / t / 'scripts' for t in ('v3.18.1', 'v3.18.0')
                            if (runtime / t / 'scripts' / 'memory_runtime.py').is_file()), None)
        else:
            scripts = None
        item['finish'] = _run(scripts, profile_path) if scripts else None
        finishers.append(item['finish'])
    if not items and not problems:
        return dict(schema=SCHEMA, state='clear', items=[], problems=[], message=None)
    counts = Counter((i['path'], i['state'], i['version']) for i in items)
    lines = [f'{n} {path} item(s) {state}, begun by '
             + ('this version' if version == 'this' else 'v3.18.0/v3.18.1' if version == 'v3.18' else 'an unknown version')
             for (path, state, version), n in sorted(counts.items())]
    lines += problems
    commands = sorted({f for f in finishers if f})
    message = ('DMK changes version only at rest. Pending: ' + '; '.join(lines) + '.')
    if commands:
        message += ' The version that began the work finishes it with its ordinary run: ' + ' ; '.join(commands) + \
            ' — then select again.'
    if problems or None in finishers:
        message += (' Nothing installed here can finish ' + ('this state' if problems else 'the unknown work') +
                    '; the current version keeps working and stays selected.')
    elif commands:
        message += ' If that run cannot finish it, the current version keeps working and stays selected.'
    return dict(schema=SCHEMA, state='refused', items=items, problems=problems, message=message)
