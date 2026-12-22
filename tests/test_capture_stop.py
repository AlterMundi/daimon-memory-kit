"""A head batch that does not move stays where it is (rumbo ruling on #161): the worker writes the
head and its cycles before working, the alert goes out by effect (corrections spent: that cycle;
any other cause: the second cycle with the same head), names the operation that works from that
state and withdraws when the head moves. set-aside never reads the original; reselect verifies it."""
# ruff: noqa: F811
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from memory_worker import run as worker
from portable_producer import process_once, set_aside, reselect, set_aside_entries, head_operation
from provider_status import Alerts
import selection_navigation
import version_switch

COMMAND = 'memory_runtime.py set-aside --profile p.json'


def record(sources, **fields):
    return dict(dict(key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[sources[0]['id']],
                     kind='experience', why_durable='it shapes the shared story'), **fields)


def answers(calls, *builders):
    def propose(request, path):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        build = builders[min(len(calls), len(builders)) - 1]
        return {'selection': build(sources), 'dispatch': {'model': 'fixture', 'calls': 1}}
    return propose


def again(memory, inbox, state, propose, binding, **kw):
    return process_once(memory, inbox, state, propose, binding, retrieval='lexical', **kw)


def cycle(memory, inbox, state, propose, binding, **kw):
    return worker(memory, inbox, state, propose, binding, max_steps=3, retrieval='lexical',
                  set_aside_command=COMMAND, **kw)['status']


def open_alerts(inbox):
    return [json.loads(a['problem_json']) for a in Alerts(inbox).status()['alerts'] if a['state'] == 'open'
            and json.loads(a['problem_json'])['code'] == 'capture_stopped']


def chapters(memory):
    with memory.connect() as con:
        return [r[0] for r in con.execute('SELECT title FROM chapters ORDER BY id')]


def forbidden(request, path):
    pytest.fail('no model call is expected')


def newest(calls=None):
    return answers([] if calls is None else calls, lambda s: dict(outcome='applied', reason='Encounter', links=[],
        records=[record(s, key='later', title='A later lesson', source_ids=[s[-1]['id']])]))


def next_input(inbox, raw):
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw + raw.replace(b'June 3', b'June 4'))


# SabioAstra's probes on #161.

def test_a_writer_failure_outside_any_list_stops_visibly_and_set_aside_gets_it_out(setup, monkeypatch):
    """(A) SystemExit from the writer, and a misconfigured embedding dimension: the second cycle with
    the same head raises the alert, naming set-aside; set-aside works; the alert withdraws."""
    memory, inbox, state, propose, binding, calls, raw = setup
    real = memory.add_text
    monkeypatch.setattr(memory, 'add_text', lambda *a, **k: (_ for _ in ()).throw(SystemExit('title exists')))
    with pytest.raises(SystemExit):
        cycle(memory, inbox, state, propose, binding)
    assert open_alerts(inbox) == []
    monkeypatch.setattr(memory, 'add_text', lambda *a, **k: (_ for _ in ()).throw(ValueError('dimension 7')))
    status = cycle(memory, inbox, state, propose, binding)
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['sequence'] == 1 and stopped['cycles'] == 2 and stopped['reason'] == 'cycle_interrupted'
    assert stopped['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'" and status['stopped'] == stopped
    status = cycle(memory, inbox, state, propose, binding)
    stopped = open_alerts(inbox)[0]['stopped']  # the open alert follows the head
    assert stopped['cycles'] == 3 and stopped['reason'] == 'phase_failed' and stopped['error_type'] == 'ValueError'
    assert 'dimension' not in json.dumps(open_alerts(inbox))  # a safe reason, never raw text
    set_aside(memory, inbox, state, 1, 'the writer fails; looking into it')
    monkeypatch.setattr(memory, 'add_text', real)
    status = cycle(memory, inbox, state, forbidden, binding)
    assert open_alerts(inbox) == [] and 'stopped' not in status
    assert status['set_aside'] == [dict(sequence=1, state='set_aside', reason='requested')]
    assert len(calls) == 1 and chapters(memory) == []


def test_a_damaged_original_is_refused_by_reselect_and_a_damaged_head_by_set_aside(setup, monkeypatch):
    """(B) An inbox revision of a set-aside batch changes: reselect says so and touches nothing. If it
    changes after reselect, the head stops, the alert names set-aside, which needs no original, and
    later input is learned."""
    memory, inbox, state, propose, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    set_aside(memory, inbox, state, 1, 'first')
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'
    real = inbox.restore
    monkeypatch.setattr(inbox, 'restore', lambda revision: b'tampered')
    before = (state/'set-aside.json').read_text()
    with pytest.raises(ValueError, match='changed; nothing was changed'):
        reselect(memory, inbox, state, 1, 'try')
    assert (state/'set-aside.json').read_text() == before and not (state/'batch-2.json').exists()
    monkeypatch.setattr(inbox, 'restore', real)
    assert reselect(memory, inbox, state, 1, 'the selector was fixed') == dict(state='reselecting', sequence=1, batch=2)
    monkeypatch.setattr(inbox, 'restore', lambda revision: b'tampered')
    cycle(memory, inbox, state, propose, binding)
    status = cycle(memory, inbox, state, propose, binding)
    assert status['stopped']['sequence'] == 2 and status['stopped']['operation'].endswith("--sequence 2 --reason '<why>'")
    set_aside(memory, inbox, state, 2, 'its source cannot be restored')
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'
    monkeypatch.setattr(inbox, 'restore', real)
    next_input(inbox, raw)
    assert again(memory, inbox, state, newest(), binding)['receipt']['state'] == 'applied'
    assert set_aside_entries(state)[0]['state'] == 'set_aside'


def test_each_lookup_request_is_judged_once_by_its_reader_and_the_model_sees_the_error(setup):
    """(C) A valid read with a search at offset 1: the reader judges each, the model sees both
    results, and the batch goes on."""
    memory, inbox, state, _, binding, _, _ = setup
    cid = memory.add_text('episodes', 'Earlier', 'An earlier account.')
    uid = memory._read_chapter(cid)['record_uid']
    lookup = dict(outcome='lookup', requests=[
        dict(action='read', query='', record_uid=uid, offset=0, expected_revision=1),
        dict(action='search', query='clamp', record_uid='', offset=1, expected_revision=0)])
    calls = []
    final = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])
    result = again(memory, inbox, state, answers(calls, lambda s: lookup, final), binding)
    assert result['state'] == 'complete' and len(calls) == 2
    seen = json.loads(calls[1]['messages'][-1]['content'])['lookup_results']
    assert [r['status'] for r in seen] == ['ok', 'invalid_request']


@pytest.mark.parametrize('requests', [42, True, None, 'x', {}, [1]])
def test_a_malformed_lookup_envelope_is_a_correction_not_a_crash(setup, requests):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    result = again(memory, inbox, state, answers(calls, lambda s: dict(outcome='lookup', requests=requests)), binding)
    assert result['state'] == 'pending' and result['reason_code'] == 'corrections_exhausted' and len(calls) == 3


# The ruling's acceptance.

def test_corrections_spent_raise_the_alert_in_the_same_cycle(setup):
    memory, inbox, state, _, binding, _, _ = setup
    bad = answers([], lambda s: dict(outcome='applied', reason='x', links=[], records=[{}]))
    status = cycle(memory, inbox, state, bad, binding)
    assert status['stopped']['reason'] == 'corrections_exhausted' and status['stopped']['cycles'] == 1
    assert status['stopped']['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'"


def test_a_cycle_cut_short_gives_the_alert_in_the_next_cycle(setup):
    memory, inbox, state, _, binding, _, _ = setup
    cut = lambda request, path: (_ for _ in ()).throw(KeyboardInterrupt())
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            cycle(memory, inbox, state, cut, binding)
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'cycle_interrupted' and stopped['cycles'] == 2 and stopped['sequence'] == 1


def test_a_decided_batch_whose_sources_cannot_be_restored_finishes(setup, monkeypatch):
    """SabioAstra's state on #161: write committed, cursor not moved, restore failing."""
    memory, inbox, state, propose, binding, _, _ = setup
    def fault(at):
        if at == 'after_canon_commit':
            raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, propose, binding, _fault=fault)
    monkeypatch.setattr(inbox, 'restore', lambda revision: (_ for _ in ()).throw(ValueError('missing')))
    assert head_operation(memory, state, 1, COMMAND) == ('decided', None)
    with pytest.raises(ValueError, match='already decided'):
        set_aside(memory, inbox, state, 1, 'too late')
    result = again(memory, inbox, state, forbidden, binding)
    assert result['state'] == 'complete' and result['processed_through'] > 0 and chapters(memory) == ['Jo']


def test_before_a_batch_is_prepared_the_alert_names_no_operation_that_cannot_apply(setup, monkeypatch):
    memory, inbox, state, propose, binding, _, _ = setup
    monkeypatch.setattr(inbox, 'restore', lambda revision: (_ for _ in ()).throw(OSError('unmounted')))
    cycle(memory, inbox, state, propose, binding)
    stopped = cycle(memory, inbox, state, propose, binding)['stopped']
    assert stopped['state'] == 'not_prepared' and stopped['operation'] is None
    assert 'nothing can be set aside' in open_alerts(inbox)[0]['action']


def test_idle_cycles_raise_nothing_and_the_night_report_says_since_which_batch(setup, tmp_path):
    import session_harvest
    memory, inbox, state, propose, binding, _, raw = setup
    cycle(memory, inbox, state, propose, binding)
    cycle(memory, inbox, state, propose, binding)
    assert open_alerts(inbox) == []
    next_input(inbox, raw)
    bad = answers([], lambda s: dict(outcome='applied', reason='x', links=[], records=[{'zqx': 1}]))
    cycle(memory, inbox, state, bad, binding)
    result = dict(being='fixture', planned_at='2026-12-23T03:00:00', mode='live', quota=dict(state='ok'),
                  requests=[], deferred_by_quota=[], skipped=[])
    report = session_harvest.night_report(result, dict(budget={}, state_dir=str(tmp_path / 'harvest'),
                                                       capture_worker_state=str(state)))
    assert 'Capture stopped since batch 2' in report and 'corrections_exhausted' in report and 'zqx' not in report


# set-aside from every state the head can stand in.

def state_of(setup, monkeypatch, name):
    memory, inbox, state, propose, binding, _, _ = setup
    def crash(point):
        def fault(at):
            if at == point:
                raise RuntimeError('interrupted')
        return fault
    lookup = dict(outcome='lookup', requests=[dict(action='search', query='clamp', record_uid='', offset=0,
                                                   expected_revision=0)])
    if name == 'awaiting the model':
        with pytest.raises(RuntimeError):
            again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    elif name == 'between lookups':
        again(memory, inbox, state, answers([], lambda s: lookup), binding, navigation_steps=1)
    elif name == 'after a correction':
        again(memory, inbox, state, answers([], lambda s: dict(outcome='lookup', requests=42)), binding,
              navigation_steps=1)
    elif name == 'corrections spent':
        again(memory, inbox, state, answers([], lambda s: dict(outcome='lookup', requests=42)), binding)
    elif name == 'proposed, not staged':
        with pytest.raises(RuntimeError):
            again(memory, inbox, state, propose, binding, _fault=crash('before_stage'))
    elif name == 'staged, uncommitted':
        with pytest.raises(RuntimeError):
            again(memory, inbox, state, propose, binding, _fault=crash('after_stage'))
    elif name == 'writer refusals spent':
        memory.add_text('episodes', 'Jo', 'Jo taught a clamp technique on June 3.')
        with monkeypatch.context() as m:
            m.setattr(selection_navigation, 'title_conflicts', lambda *a: [])
            for _ in range(4):
                try:
                    again(memory, inbox, state, propose, binding)
                except ValueError as error:
                    assert 'two attempts' in str(error)
                    break
            else:
                pytest.fail('expected the bounded reconciliation to stop')
    elif name == 'failed in the surroundings':
        with monkeypatch.context() as m:
            m.setattr(memory, 'add_text', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
            with pytest.raises(OSError):
                again(memory, inbox, state, propose, binding)
    elif name == 'deferred':
        deferred = dict(outcome='deferred', reason='r', records=[], links=[])
        assert again(memory, inbox, state, answers([], lambda s: deferred), binding)['state'] == 'deferred'
    elif name == 'begun by another version':
        again(memory, inbox, state, answers([], lambda s: lookup), binding, navigation_steps=1)
        job = json.loads((state/'batch-1.json').read_text())
        job.update(code_hash='an-earlier-version')
        job['navigation']['halted_reason'] = 'selection remains invalid after two corrections'
        (state/'batch-1.json').write_text(json.dumps(job))
        with pytest.raises(ValueError, match='another version'):
            again(memory, inbox, state, propose, binding)
    elif name == 'a selection again':
        with pytest.raises(RuntimeError):
            again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
        set_aside(memory, inbox, state, 1, 'first')
        again(memory, inbox, state, forbidden, binding)
        reselect(memory, inbox, state, 1, 'again')
        again(memory, inbox, state, answers([], lambda s: lookup), binding, navigation_steps=1)
        return 2
    return 1


STATES = ['awaiting the model', 'between lookups', 'after a correction', 'corrections spent',
          'proposed, not staged', 'staged, uncommitted', 'writer refusals spent', 'failed in the surroundings',
          'deferred', 'begun by another version', 'a selection again']


@pytest.mark.parametrize('name', STATES)
def test_set_aside_gets_the_head_out_of_every_state_it_can_stand_in(setup, monkeypatch, name):
    memory, inbox, state, _, binding, _, _ = setup
    sequence = state_of(setup, monkeypatch, name)
    before = chapters(memory)
    assert head_operation(memory, state, sequence, COMMAND)[0] == 'prepared'
    assert set_aside(memory, inbox, state, sequence, 'chosen by the being')['state'] == 'set_aside_requested'
    result = again(memory, inbox, state, forbidden, binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted'
    assert result['set_aside'] == 'requested' and chapters(memory) == before
    index = json.loads((state/'index.json').read_text())
    assert index['sequence'] == sequence and index['after'] > 0
    assert next(e for e in set_aside_entries(state) if e['sequence'] == 1)['state'] == 'set_aside'
    assert again(memory, inbox, state, forbidden, binding)['state'] == 'idle'


def test_another_versions_batch_is_named_by_the_switch_check_with_the_operation(setup, monkeypatch, tmp_path):
    memory, inbox, state, _, _, _, _ = setup
    state_of(setup, monkeypatch, 'begun by another version')
    value = dict(state_dir=str(state), database=memory.DB_PATH, inbox=str(inbox.path))
    report = version_switch.inspect(value, tmp_path/'profile.json')
    assert report['state'] == 'refused' and 'set-aside' in report['message'] and '--sequence 1' in report['message']
    set_aside(memory, inbox, state, 1, 'begun by an earlier version')
    assert version_switch.pending(value)[0][0]['version'] == 'this'
