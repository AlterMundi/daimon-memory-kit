"""capture_pause: capture holds between batches while organization, index, backup and triage run.
A batch that has begun finishes first; the pause opens no cycle, so it never alerts; what stays
in the inbox is said (worker status and night report); removing the field resumes capture."""
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from tests.test_memory_runtime import configuration
from tests.test_capture_stop import COMMAND, again, newest, next_input, open_alerts
from codex_coordinator import checkpoint
from memory_worker import run as worker
import memory_runtime
import session_harvest

PAUSE = dict(reason='capture is retired; the harvest takes over', hand_over='the session harvest')


def forbidden(request, path):
    pytest.fail('a paused capture calls no model')


def cycle(setup, propose, **kw):
    memory, inbox, state, _, binding, _, _ = setup
    return worker(memory, inbox, state, propose, binding, max_steps=3, retrieval='lexical',
                  set_aside_command=COMMAND, **kw)['status']


def test_a_pause_between_batches_holds_capture_says_what_stays_and_never_alerts(setup):
    memory, inbox, state, propose, binding, calls, raw = setup
    next_input(inbox, raw)
    for _ in range(3):  # a held head would alert by its second cycle: a pause opens none
        status = cycle(setup, forbidden, capture_pause=PAUSE)
        assert status['phases']['capture'] == dict(state='idle', reason_code='capture_paused', **PAUSE,
                                                   unprocessed=dict(count=2, first=1, last=2))
        assert {'organization', 'index'} <= set(status['phases'])  # the other phases still run
        assert 'stopped' not in status and open_alerts(inbox) == []
    assert not (state/'batch-1.json').exists() and not (state/'capture-head.json').exists()
    # Removing the field resumes capture as before, from where it was.
    status = cycle(setup, propose)
    assert status['phases']['capture']['state'] == 'complete' and len(calls) == 1
    assert json.loads((state/'index.json').read_text())['sequence'] == 1


def test_a_batch_that_has_begun_finishes_before_the_pause_holds(setup):
    memory, inbox, state, propose, binding, calls, raw = setup
    with pytest.raises(RuntimeError):  # batch 1 begins and is cut
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('cut')), binding)
    assert (state/'batch-1.json').exists()
    next_input(inbox, raw)
    status = cycle(setup, propose, capture_pause=PAUSE)
    assert status['phases']['capture']['state'] == 'complete'  # batch 1 closed under the pause
    assert json.loads((state/'index.json').read_text())['sequence'] == 1
    status = cycle(setup, forbidden, capture_pause=PAUSE)
    assert status['phases']['capture']['unprocessed'] == dict(count=1, first=2, last=2)
    assert open_alerts(inbox) == [] and not (state/'batch-2.json').exists()
    assert cycle(setup, newest())['phases']['capture']['state'] == 'complete'  # resumed


def test_the_runtime_passes_the_pause_and_backup_and_triage_still_run(setup, tmp_path, monkeypatch):
    memory, inbox, state, _, context, _, _ = setup
    value = dict(configuration(tmp_path, memory, inbox, state, context), capture_pause=PAUSE)
    path = tmp_path / 'profile.json'
    checkpoint(path, value)
    assert memory_runtime.profile(path) == value
    for bad in ({}, dict(PAUSE, extra='x'), dict(PAUSE, reason=' '), 'paused'):
        checkpoint(path, dict(value, capture_pause=bad))
        with pytest.raises(ValueError, match='capture_pause'):
            memory_runtime.profile(path)
    after = []
    monkeypatch.setattr(memory_runtime, 'load_memory', lambda _: memory)
    monkeypatch.setattr(memory_runtime, 'refresh_backup', lambda *a: after.append('backup'))
    monkeypatch.setattr(memory_runtime, 'run_sleep_triage', lambda *a: after.append('triage'))
    result = memory_runtime.run(dict(value, snapshots=dict(routine_backup={}), sleep_triage={}))
    assert result['status']['phases']['capture']['reason_code'] == 'capture_paused'
    assert after == ['backup', 'triage']


def test_the_night_report_says_what_the_pause_leaves_and_to_whom(setup, tmp_path):
    memory, inbox, state, _, _, _, raw = setup
    next_input(inbox, raw)
    cycle(setup, forbidden, capture_pause=PAUSE)
    result = dict(being='b', planned_at='2026-12-23T00:00:00', mode='live', quota=dict(state='ok'), requests=[],
                  deferred_by_quota=[], skipped=[], sources={}, notes=[])
    profile = dict(budget={}, state_dir=str(tmp_path / 'harvest'), capture_worker_state=str(state))
    report = session_harvest.night_report(result, profile)
    assert ('Capture paused: 2 observations (1-2) not processed; they pass to the session harvest. '
            'Reason: capture is retired; the harvest takes over') in report.splitlines()
