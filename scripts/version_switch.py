"""Versions change only at rest: a read-only count of a worker's unfinished writer work.

Run by `dmk_release.py select` in both directions and by the worker at start
(docs/version-switch.md). It opens database and inbox read-only and reports counts and states,
no content. It recognizes this version's jobs, v3.18.0/v3.18.1 capture jobs and legacy organization
jobs (no recorded writer); anything else is of unknown origin and refused as incompatible.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

import account_reconciliation
import portable_producer
from capturectl import digest

SCHEMA = 'dmk.version-switch/v2'
V3_18_CAPTURE = 'e5688c733b18b295ff49ad901b724a95f7ec9f60f3f74f3a4bb62a04e0a4b057'  # v3.18.0 and v3.18.1
# Organization jobs from before this version recorded `writer`: legacy, origin not recorded.
LEGACY_ORGANIZATION = frozenset({'owner', 'policy', 'attempt', 'input', 'input_hash', 'state', 'generation',
                                'review', 'revisions', 'receipt', 'review_is_proof'})
TERMINAL = ('applied', 'omitted')


JOB = re.compile(r'(batch|organization)-([0-9]+)\.json')
ABSENT = object()


class Unreadable(Exception):
    """Something present could not be read: never the same as its absence."""


def _present(path, what):
    try:
        os.stat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        raise Unreadable(f'the {what} could not be read') from None


def _read(path, what):
    """The parsed JSON of a file, or ABSENT only when the file provably does not exist."""
    try:
        text = Path(path).read_text()
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT
    except (OSError, UnicodeError):
        raise Unreadable(f'the {what} could not be read') from None
    try:
        return json.loads(text)
    except ValueError:
        raise Unreadable(f'the {what} is not valid JSON') from None


def _listing(directory):
    try:
        return os.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        raise Unreadable('the state directory could not be listed') from None


def _query(path, what, read):
    """Run read(connection) on a SQLite file in one read transaction, changing no content.

    Callers hold the writers' locks (select, worker start); writers outside them are the
    operator's to stop. The URI is built from the path (as scripts/memoryctl.py does), so '#',
    '?' and '%' stay part of the name. It is an ordinary read-only open (mode=ro, query_only),
    reading through the WAL, so content committed there is seen. SQLite's own -wal and -shm may
    appear or be updated, as with any reader; the database's content is never changed.
    """
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
        try:
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA query_only=ON')
            con.execute('BEGIN')
            return read(con)
        finally:
            con.close()
    except sqlite3.Error:
        raise Unreadable(f'the {what} could not be read') from None


def _table(con, name):
    return con.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() is not None


def _version(path, job):
    if path == 'capture':
        # Set aside on request (memory_runtime.py set-aside): this version decides it whatever began it.
        if job.get('code_hash') == portable_producer._code_hash() or 'set_aside' in job:
            return 'this'
        return 'v3.18' if job.get('code_hash') == V3_18_CAPTURE else 'unknown'
    if job.get('writer') == account_reconciliation.writer():
        return 'this'
    return 'legacy' if 'writer' not in job and set(job) <= LEGACY_ORGANIZATION else 'unknown'


def _owner(con):
    if not _table(con, 'producer_owner'):
        return None
    row = con.execute('SELECT value FROM producer_owner').fetchone()
    return json.loads(row[0]) if row else None


def _ledger(con, stream, after):
    if not (_table(con, 'capture_events') and _table(con, 'capture_streams')):
        return 0, [], set()
    row = con.execute('SELECT cursor FROM capture_streams WHERE stream_id=?', (stream,)).fetchone()
    rows = con.execute('SELECT sequence,state FROM capture_events WHERE stream_id=?', (stream,)).fetchall()
    return ((row[0] if row else 0), [(r[0], r[1]) for r in rows if r[0] > after],
            {r[0] for r in rows if r[0] <= after and r[1] in TERMINAL})


def pending(value):
    """Unfinished capture and organization work of one worker profile, and problems.

    Only a proven absence counts as nothing: a file, cursor or job that is present but unreadable,
    malformed or unexplained is reported, without its content. Detection only, never repair."""
    try:
        return _pending(value)
    except Unreadable as error:
        return [], [str(error)]


def _pending(value):
    state_dir = Path(value['state_dir']).absolute()
    database = Path(value['database']).resolve()
    items, problems = [], []
    jobs = {'capture': {}, 'organization': {}}
    for name in _listing(state_dir):
        match = JOB.fullmatch(name)
        if match:
            path = 'capture' if match[1] == 'batch' else 'organization'
            if match[2] != str(int(match[2])) or int(match[2]) == 0:
                problems.append(f'a {path} job file is named outside any sequence')
            jobs[path][int(match[2])] = state_dir / name
    work = (any(jobs.values()) or problems or _present(state_dir / 'index.json', 'capture cursor')
            or _present(state_dir / 'organization-index.json', 'organization cursor'))
    if not _present(database, 'pool'):
        return items, ['the profile names no existing database for its recorded work'] if work else []
    try:
        owner = _query(value['inbox'], 'inbox', _owner) if _present(value['inbox'], 'inbox') else None
    except ValueError:
        raise Unreadable('the inbox producer is malformed') from None
    if owner is None:
        return items, ['the state directory has work but the inbox names no producer'] if work else []
    if not isinstance(owner, dict) or owner.get('database') != str(database) or owner.get('state_dir') != str(state_dir):
        return items, ['the inbox belongs to another pool or state directory than this profile names']
    afters = {}
    for path, index_name, counter in (('capture', 'index.json', 'sequence'),
                                      ('organization', 'organization-index.json', 'after')):
        index = _read(state_dir / index_name, f'{path} cursor')
        if index is not ABSENT:  # present: valid by the writer's own reader, or refused
            try:
                (portable_producer.capture_cursor if path == 'capture' else account_reconciliation.organization_cursor)(index)
            except ValueError:
                problems.append(f'the {path} cursor is malformed')
                continue
        else:
            index = {'owner': owner, counter: 0}
        if index['owner'] != owner:
            problems.append(f'the {path} cursor belongs to another pool or state directory')
            continue
        afters[path] = index[counter]
    streams = {'capture': 'portable:' + digest(owner), 'organization': 'organization:' + digest(owner)}
    ledgers = _query(database, 'pool', lambda con: {path: _ledger(con, streams[path], after)
                                                     for path, after in afters.items()})
    for path, after in afters.items():
        cursor, events, committed = ledgers[path]
        if cursor < after:
            problems.append(f'the pool lacks {path} events that the state directory recorded')
            continue
        sequence = after + 1
        if any(n > sequence for n in jobs[path]):
            problems.append(f'the state directory has unexplained {path} work beyond the next sequence')
        if any(n != sequence for n, _ in events):
            problems.append(f'the pool has {path} events beyond the next sequence')
        for n in sorted(n for n in jobs[path] if n < sequence):
            job = _read(jobs[path][n], f'{path} job')  # completed history: complete, or committed in the pool
            if not (isinstance(job, dict) and job.get('owner') == owner
                    and (job.get('state') == 'complete' or n in committed)):
                problems.append(f'a {path} job at or before the cursor is neither complete nor committed')
                break
        job = _read(jobs[path][sequence], f'{path} job') if sequence in jobs[path] else ABSENT
        if job is ABSENT and not events:
            continue
        if not isinstance(job, dict) or job.get('owner') != owner:
            items.append(dict(path=path, sequence=sequence, state='unknown', version='unknown'))
            continue
        state = ('committed, local cursor not moved' if any(s in TERMINAL for _, s in events)
                 else 'staged' if events else 'unfinished')
        item = dict(path=path, sequence=sequence, state=state, version=_version(path, job))
        if path == 'capture' and 'set_aside' in job:
            item['set_aside'] = True  # only a version that knows the mark decides it as omitted
        items.append(item)
    return items, problems


@contextlib.contextmanager
def writers_stopped(inbox, wait=0):
    """Hold a worker's writer locks (those its worker, capture and organization take) while it
    checks at start, waiting up to `wait` seconds for a brief holder (the embedding health probe
    takes the producer lock for a few seconds) before BlockingIOError. select holds the same
    locks itself, refusing at once, and runs `pending` under them."""
    deadline = time.monotonic() + wait
    with open(f'{inbox}.worker.lock', 'a+b') as worker, open(f'{inbox}.producer.lock', 'a+b') as producer:
        for lock in (worker, producer):
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.5)
        yield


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
        elif item['version'] in ('v3.18', 'legacy'):
            scripts = next((runtime / t / 'scripts' for t in ('v3.18.1', 'v3.18.0')
                            if (runtime / t / 'scripts' / 'memory_runtime.py').is_file()), None)
        else:
            scripts = None
        item['finish'] = _run(scripts, profile_path) if scripts else None
        finishers.append(item['finish'])
    if not items and not problems:
        return dict(schema=SCHEMA, state='clear', items=[], problems=[], message=None)
    counts = Counter((i['path'], i['state'], i['version']) for i in items)
    origin = {'this': 'begun by this version', 'v3.18': 'begun by v3.18.0/v3.18.1',
              'legacy': 'legacy (origin not recorded), finished by v3.18.1/v3.18.0 if its policy matches',
              'unknown': 'of unknown origin, incompatible with this version'}
    lines = [f'{n} {path} item(s) {state}, {origin[version]}' for (path, state, version), n in sorted(counts.items())]
    lines += problems
    commands = sorted({f for f in finishers if f})
    message = ('DMK changes version only at rest. Pending: ' + '; '.join(lines) + '.')
    if commands:
        message += (' A compatible version finishes it with its ordinary run: ' + ' ; '.join(commands) +
                    ' — that run may also begin new work from waiting input, so check again before selecting.')
    marked = [item for item in items if item.get('set_aside')]
    if marked:
        message += (' ' + '; '.join(f"capture batch {i['sequence']} is set aside on request and not yet decided"
                                     for i in marked) +
                    ': let this version\'s worker finish it (' + _run(here, profile_path) + ') before selecting'
                    ' another version; an older version does not know the mark and could apply the batch.')
    asides = sorted({item['sequence'] for item in items if item['path'] == 'capture' and not item.get('set_aside')
                     and item['state'] in ('unfinished', 'staged') and item['version'] != 'this'})
    if asides:
        message += (' Or set it aside with this version, keeping its original and listing it as could not be '
                    'learned: ' + ' ; '.join(' '.join(shlex.quote(str(a)) for a in (
                        sys.executable, here / 'memory_runtime.py', 'set-aside', '--profile', profile_path,
                        '--sequence', n, '--reason', '<why>')) for n in asides) + '.')
    if problems or None in finishers:
        message += (' Nothing installed here is known to finish ' + ('this state' if problems else 'the unknown work') +
                    '; the current version keeps working and stays selected.')
    elif commands:
        message += ' If that run cannot finish it, the current version keeps working and stays selected.'
    return dict(schema=SCHEMA, state='refused', items=items, problems=problems, message=message)
