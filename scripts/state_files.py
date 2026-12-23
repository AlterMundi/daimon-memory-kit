"""The one reader of worker and set-aside state files (unknown is not absent).

`read_state(path)` returns ABSENT only when the file is proven missing (FileNotFoundError), and
otherwise the value checked against that file's shape, nested fields included. Any other read
error, unparsable contents or a wrong shape raises StateUnreadable. Nothing else reads these
files (tests/test_state_reads.py scans the modules that use them).
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import source_pages

HEAD = 'capture-head.json'


def _count(value):
    return type(value) is int and value >= 0


def capture_cursor(index):
    """index.json as process_once consumes it; ValueError, naming no content, if malformed.

    The version check (version_switch) uses this same function, so the two cannot drift. A
    partial source window (after behind sequence, window_* fields) is valid.
    """
    paging = index.get('window_paging') if isinstance(index, dict) else None
    if not (isinstance(index, dict) and isinstance(index.get('owner'), dict)
            and _count(index.get('after')) and _count(index.get('sequence'))
            and isinstance(index.get('source_revisions'), dict)
            and all(_count(v) for v in index['source_revisions'].values())
            and isinstance(index.get('window_group', ''), str)
            and isinstance(index.get('window_progress', {}), dict)
            and all(_count(v) for v in index.get('window_progress', {}).values())
            and (paging is None or (isinstance(paging, dict) and paging.get('schema') == source_pages.SCHEMA
                                    and _count(paging.get('page_bytes'))))):
        raise ValueError('capture cursor is malformed')
    return index


REGISTRY = 'dmk.capture-set-aside/v1'


class StateUnreadable(Exception):
    """A state file a decision depends on exists or may exist but cannot be read now. Unknown is not
    absent: nothing is decided from it, and the worker stops in place and alerts."""
    def __init__(self, name):
        super().__init__(f'{name} cannot be read now; nothing was decided from it')
        self.name = name


ABSENT = type('Absent', (), {'__repr__': lambda self: 'ABSENT', '__bool__': lambda self: False})()


def _dict(value, **fields):
    """A dict whose named fields are present with the given types (bool is not an int here)."""
    return isinstance(value, dict) and all(
        k in value and isinstance(value[k], t) and (t is bool or type(value[k]) is not bool) for k, t in fields.items())


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _optional(value, key, check):
    """An optional field: absent, or present and passing `check`."""
    return key not in value or check(value[key])


def _head_core(v):
    from provider_status import stopped_notice  # the record the alert, status and night report show
    return (type(v.get('waiting')) is bool and type(v.get('sequence')) is int and v['sequence'] >= 1
            and _count(v.get('cycles')) and _count(v.get('since_ns')) and _text(v.get('reason'))
            and _optional(v, 'error_type', lambda e: e is None or _text(e)) and _optional(v, 'steps', _count)
            and _optional(v, 'stopped', lambda x: isinstance(x, dict) and stopped_notice(x) is not None))


JOB_STATES = ('prepared', 'proposed', 'complete')
OUTCOMES = ('applied', 'omitted', 'deferred')


def _mark_shape(m):
    """A set-aside order: exactly a non-empty note and a positive time."""
    return isinstance(m, dict) and set(m) == {'note', 'at'} and _text(m['note']) and type(m['at']) is int and m['at'] > 0


def _proposal_shape(p):
    return (isinstance(p, dict) and isinstance(p.get('selection'), dict)
            and _optional(p, 'set_aside', lambda x: x == 'requested'))


def _decision_shape(d):
    return (isinstance(d, dict) and d.get('outcome') in OUTCOMES and isinstance(d.get('records'), list)
            and isinstance(d.get('links'), list) and all(isinstance(r, dict) for r in d['records']))


def _navigation_shape(n):
    return (isinstance(n, dict) and isinstance(n.get('steps'), list) and all(isinstance(x, dict) for x in n['steps'])
            and _optional(n, 'halted_reason', lambda h: h is None or _text(h)))


def set_aside_selection(sequence):
    """The one decision a batch with a set-aside mark can have: omitted, nothing written."""
    return dict(outcome='omitted', records=[], links=[], reason=f'Set aside on request (batch {sequence})')


def omission_only(job):
    """A marked batch's proposal and decision agree with its mark: the proposal, once it says
    `set_aside: requested`, is exactly the omission, and so is any decision made from it."""
    proposal = job.get('proposal')
    requested = isinstance(proposal, dict) and proposal.get('set_aside') == 'requested'
    if 'set_aside' not in job:
        return not requested  # only set-aside writes a requested proposal, after its mark
    if not requested:
        return True  # an answer from before the mark: the worker replaces it, undecided
    decision = job.get('decision')
    return (proposal['selection'] == set_aside_selection(job['sequence'])
            and (decision is None or (decision.get('outcome') == 'omitted'
                                      and decision.get('records') == [] and decision.get('links') == [])))


def _job_shape(v):
    inputs = v.get('inputs') if isinstance(v, dict) else None
    return (_dict(v, owner=dict, inputs=dict, input_hash=str, code_hash=str) and v.get('state') in JOB_STATES
            and _count(v.get('sequence')) and isinstance(inputs.get('revisions'), dict)
            and all(isinstance(r, dict) and _count(r.get('revision')) and _text(r.get('sha256'))
                    for r in inputs['revisions'].values())
            and isinstance(inputs.get('observations'), list) and isinstance(inputs.get('sources'), list)
            and _optional(v, 'set_aside', _mark_shape) and _optional(v, 'proposal', _proposal_shape)
            and _optional(v, 'decision', _decision_shape) and _optional(v, 'navigation', _navigation_shape)
            and all(_optional(v, k, _text) for k in ('decision_for', 'decision_hash', 'bundle_id'))
            and _optional(v, 'receipt', lambda r: isinstance(r, dict))
            and _optional(v, 'context_attempt', _count)
            and omission_only(v))  # second line; the writer's own check is in portable_producer


def _group_shape(v):
    g = v.get('group') if isinstance(v, dict) else None
    return (_dict(v, group=dict) and _text(v.get('hash')) and isinstance(g.get('owner'), dict)
            and _count(g.get('after')) and isinstance(g.get('observations'), list)
            and isinstance(g.get('latest'), dict) and isinstance(g.get('base_revisions'), dict))


def _entry_shape(e):
    """A set-aside record: what it names and what a later command would need."""
    return (isinstance(e, dict) and _count(e.get('sequence')) and e.get('state') == 'set_aside'
            and e.get('reason') == 'requested' and _optional(e, 'note', lambda n: n is None or isinstance(n, str))
            and all(_text(e.get(k)) for k in ('job', 'event_key', 'input_hash'))
            and isinstance(e.get('revisions'), dict) and type(e.get('at')) is int)


def _registry_shape(v):
    return (_dict(v, batches=dict) and v.get('schema') == REGISTRY
            and all(_entry_shape(e) and str(e['sequence']) == k for k, e in v['batches'].items()))


SHAPES = (  # each worker and set-aside state file, and the shape it must have, nested
    (re.compile(r'index\.json'), lambda v: bool(capture_cursor(v))),
    (re.compile(r'capture-head\.json'), _head_core),
    (re.compile(r'batch-\d+\.json'), _job_shape),
    (re.compile(r'source-group-after-\d+\.json'), _group_shape),
    (re.compile(r'set-aside\.json'), _registry_shape),
    (re.compile(r'embedding(-organization)?-index\.json'), lambda v: _dict(v, owner=dict, space=dict) and _count(v.get('after'))),
    (re.compile(r'worker-status\.json'), lambda v: _dict(v, schema=str)),
    (re.compile(r'organization-index\.json'), lambda v: _dict(v, owner=dict) and _count(v.get('after'))),
)


def read_state(path, *, raw=False):
    """The one reader of worker and set-aside state: ABSENT only when the file is proven missing
    (FileNotFoundError), otherwise its value validated as that file's shape. Any other read error,
    unparsable contents or a wrong shape (null, a list, a wrong field type) raises StateUnreadable:
    unknown is not absent."""
    path = Path(path)
    shape = next((check for pattern, check in SHAPES if pattern.fullmatch(path.name)), None)
    if shape is None:
        raise ValueError(f'{path.name} is not a known state file')
    try:
        data = path.read_bytes()
        value = json.loads(data)
    except FileNotFoundError:
        return ABSENT
    except (OSError, ValueError):
        raise StateUnreadable(path.name) from None
    try:
        valid = shape(value)
    except (ValueError, KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise StateUnreadable(path.name)
    return (value, data) if raw else value
