"""Unfinished writer work across a DMK version switch, and its way out.

A version resumes only the capture and organization work that it began itself (a capture job
carries its producer code hash, an organization job its writer). Work begun by another version is
not resumed: `inspect` reports it and the worker does not start, with the way out printed. Every
state has a way out that the daimon can run alone:

- finish: the version that began the work runs its ordinary worker once (runtime/previous after
  a switch; this version when leaving it). This is offered where that run can finish the state.
- settle: this version closes the work. Nothing is written to memory twice:
  - Uncommitted work is closed as abandoned, with a reason and a receipt. A staged ledger event
    is closed as omitted. The job and its dispatch records are kept under `settled/`, and the
    source stays eligible for a new evaluation by this version.
  - Committed work only gets the local bookkeeping that the interrupted run did not finish.
  - A dispatch whose outcome is unknown may already have been billed. A new evaluation then
    makes a new paid request, and settle says so.

`inspect` only reads: the database is opened read-only, and canonical memory and recall are never
touched. Only `settle` writes. It writes the ledger event state and the local job and cursor files,
and never a chapter.
"""
from __future__ import annotations

import json
import shlex
import sqlite3
import sys
import time
from pathlib import Path

import account_reconciliation
import portable_producer
from capturectl import CaptureLedger, digest
from codex_coordinator import checkpoint

SCHEMA = 'hmk.version-switch/v1'
TERMINAL = {'applied', 'omitted'}
# States the beginning version's ordinary worker run finishes by itself. Its failed organization
# event and an unresolved dispatch it cannot finish (both stop for a human there).
FINISHES = {('capture', 'prepared'), ('capture', 'answered'), ('capture', 'staged'),
            ('capture', 'committed_not_advanced'), ('organization', 'prepared'),
            ('organization', 'answered'), ('organization', 'committed_not_advanced')}


# Settling a staged capture event closes its ledger identity; the source then gets a new one
# (`supersedes`). A version that predates this check would rebuild the closed identity and stop,
# so before switching back to it, its staged capture is finished here instead.
FINISH_ONLY_LEAVING = {('capture', 'staged')}


def _read(path):
    return json.loads(path.read_text()) if path.is_file() else None


def _event(con, stream, sequence):
    if con is None:
        return None
    row = con.execute('SELECT event_key,event_id,state,decision_hash FROM capture_events WHERE stream_id=? AND sequence=?',
                      (stream, sequence)).fetchone()
    return dict(row) if row else None


def unresolved(roots):
    """Retained requests whose dispatch outcome is unknown: no completed receipt and no
    explicit retry decision superseding them."""
    found = []
    for root in roots:
        for request in sorted(root.rglob('requests/*.json')):
            base = request.parent.parent
            receipt = _read(base / 'dispatches' / request.name)
            if (receipt or {}).get('state') != 'completed' and not (base / 'retries' / request.name).exists():
                found.append(str(request))
    return found


def _dispatched(roots):
    """Whether any request of this work was sent (a receipt exists, whatever its outcome)."""
    return any(True for root in roots for _ in root.rglob('dispatches/*.json'))


def _state(event, job, dispatch_roots, answered):
    if event and event['state'] in TERMINAL:
        return 'committed_not_advanced'
    if event:
        return 'staged'
    if unresolved(dispatch_roots):
        return 'dispatch_unresolved'
    return 'answered' if answered or job.get('state') == 'complete' else 'prepared'


def _connect(database):
    if not Path(database).is_file():
        return None
    con = sqlite3.connect(f'file:{database}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='capture_events'").fetchone():
        con.close()
        return None
    return con


def work(value):
    """Every unfinished capture or organization item, with the version that began it."""
    state_dir = Path(value['state_dir'])
    con = _connect(value['database'])
    items = []
    try:
        index = _read(state_dir / 'index.json') or {'sequence': 0}
        sequence = index['sequence'] + 1
        path = state_dir / f'batch-{sequence}.json'
        job = _read(path)
        if job is not None:
            roots = sorted(state_dir.glob(f'batch-{sequence}-dispatch-*'))
            event = _event(con, 'portable:' + digest(job['owner']), sequence)
            items.append(dict(path='capture', sequence=sequence, job=str(path),
                              state=_state(event, job, roots, 'proposal' in job), dispatched=_dispatched(roots),
                              begun_here=portable_producer.compatible_code_hash(job.get('code_hash'))))
        organization = _read(state_dir / 'organization-index.json') or {'after': 0}
        sequence = organization['after'] + 1
        path = state_dir / f'organization-{sequence}.json'
        job = _read(path)
        if job is not None:
            roots = sorted(state_dir.glob(f'organization-{sequence}-calls-*'))
            event = _event(con, 'organization:' + digest(job['owner']), sequence)
            items.append(dict(path='organization', sequence=sequence, job=str(path),
                              state=_state(event, job, roots, 'generation' in job or bool(job.get('revisions'))),
                              dispatched=_dispatched(roots),
                              begun_here=job.get('writer') == account_reconciliation.writer()))
    finally:
        if con is not None:
            con.close()
    return items


def _command(script, *args):
    return ' '.join(shlex.quote(str(a)) for a in (sys.executable, script, *args))


def inspect(value, profile_path, *, leaving=False):
    """What blocks this version from running (or, `leaving`, from switching away), with the
    exact commands that clear it. Read-only."""
    here = Path(__file__).resolve().parent
    runtime = here.parent.parent
    # The version that began the work: before a switch it is still runtime/current; once this
    # version is current it is runtime/previous.
    selected = (runtime / 'current').resolve() == here.parent
    previous = runtime / ('previous' if selected else 'current') / 'scripts' / 'memory_runtime.py'
    items = [{k: v for k, v in i.items() if k != 'job'} for i in work(value) if leaving or not i['begun_here']]
    reason = ('DMK version switch: closing work this version began, before switching back' if leaving else
              'DMK version switch: work begun by another version is closed, not resumed')
    settle = _command(here / 'memory_runtime.py', 'settle', '--profile', profile_path, '--reason', reason,
                      *(['--leaving'] if leaving else []))
    for item in items:
        item['exits'] = []
        finisher = here / 'memory_runtime.py' if leaving else previous
        if (item['path'], item['state']) in FINISHES and finisher.is_file():
            item['exits'].append(dict(action='finish', command=_command(finisher, 'run', '--profile', profile_path),
                note='the version that began it runs its ordinary worker once; run this check again after'))
        if leaving and (item['path'], item['state']) in FINISH_ONLY_LEAVING:
            continue
        item['exits'].append(dict(action='settle', command=settle, note=(
            'records the committed work locally; nothing is written to memory again'
            if item['state'] == 'committed_not_advanced' else
            'closes it as abandoned with a receipt; the source stays eligible for a new evaluation'
            + ('; its unresolved request may have been billed, and the new evaluation makes a new paid request'
               if item['state'] == 'dispatch_unresolved' else
               '; requests it already sent are not reused, so the new evaluation makes new paid requests'
               if item['dispatched'] else ''))))
    message = None
    if items:
        message = ('DMK will not ' + ('switch away from' if leaving else 'start') + ' this version: ' +
                   '; '.join(f"{i['path']} work at sequence {i['sequence']} is {i['state']}" for i in items) +
                   '. Way out: ' + ' OR '.join(dict.fromkeys(e['command'] for i in items for e in i['exits'])))
    return dict(schema=SCHEMA, state='refused' if items else 'clear', leaving=leaving, items=items,
                message=message)


def settle(value, memory, reason, *, leaving=False):
    """Close every item `inspect` reports. Idempotent: a settled item is no longer pending."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('settle requires an explicit reason')
    state_dir = Path(value['state_dir'])
    stamp = time.time_ns()
    archive = state_dir / 'settled' / str(stamp)
    receipts = []
    for item in [i for i in work(value) if leaving or not i['begun_here']]:
        if leaving and (item['path'], item['state']) in FINISH_ONLY_LEAVING:
            continue  # inspect offers only the finish command for it
        job_path = Path(item['job'])
        job = json.loads(job_path.read_text())
        capture = item['path'] == 'capture'
        index_path = state_dir / ('index.json' if capture else 'organization-index.json')
        index = _read(index_path) or ({'owner': job['owner'], 'after': 0, 'sequence': 0, 'source_revisions': {}}
                                      if capture else dict(owner=job['owner'], after=0))
        stream = ('portable:' if capture else 'organization:') + digest(job['owner'])
        ledger = CaptureLedger(memory)
        with memory.connect() as con:
            row = con.execute('SELECT * FROM capture_events WHERE stream_id=? AND sequence=?',
                              (stream, item['sequence'])).fetchone()
        receipt = dict(schema=SCHEMA, path=item['path'], sequence=item['sequence'], state=item['state'],
                       reason=reason, settled_ns=stamp, memory_written=False)
        if item['state'] == 'committed_not_advanced':
            with memory.connect() as con:
                committed = ledger._receipt(con, row)
            job.update(state='complete', receipt=committed, settled=receipt)
            checkpoint(job_path, job)
            if capture:
                portable_producer.advance_index(index, job['inputs'], item['sequence'],
                                                job['inputs'].get('source_window', {}).get('paging'))
            else:
                index['after'] = item['sequence']
            receipt['event_key'] = row['event_key']
        else:
            if row is not None:  # a staged event is closed: nothing written, source eligible again
                closed = ledger.assess(row['event_key'], dict(outcome='omitted', selection_version=SCHEMA,
                    reason=f'Settled at a DMK version switch: {reason}. Nothing written; the source stays '
                           'eligible for a new evaluation.'))
                receipt['event_key'] = closed['event_key']
                if capture:
                    index['sequence'] = item['sequence']
                    index['superseded_event'] = closed['event_key']  # the next batch gets a new identity
                else:
                    index['after'] = item['sequence']
            receipt['second_paid_request_possible'] = item['dispatched']
            receipt['unresolved_requests'] = unresolved(sorted(state_dir.glob(
                f"batch-{item['sequence']}-dispatch-*" if capture else f"organization-{item['sequence']}-calls-*")))
            archive.mkdir(parents=True, exist_ok=True)
            for kept in [job_path, *state_dir.glob(f"batch-{item['sequence']}-dispatch-*" if capture
                                                    else f"organization-{item['sequence']}-calls-*")]:
                kept.rename(archive / kept.name)
        checkpoint(index_path, index)
        receipts.append(receipt)
    if receipts:
        archive.mkdir(parents=True, exist_ok=True)
        checkpoint(archive / 'receipt.json', dict(schema=SCHEMA, reason=reason, settled=receipts))
    return dict(schema=SCHEMA, state='settled' if receipts else 'clear', settled=receipts,
                receipt=str(archive / 'receipt.json') if receipts else None)
