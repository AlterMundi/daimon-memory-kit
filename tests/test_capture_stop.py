"""A head batch that does not move stays where it is (rumbo ruling on #161): the worker writes the
head and its cycles before working, the alert goes out by effect (corrections spent: that cycle;
any other cause: the second cycle with the same head), names the operation that works from that
state and withdraws when the head moves. set-aside never reads the original. Unknown is not absent."""
# ruff: noqa: F811
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from memory_worker import run as worker
from portable_producer import process_once, set_aside, set_aside_entries, head_operation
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
    """(A) SystemExit from the writer, and a misconfigured embedding dimension. The first cycle saved
    the selector's answer, so the second advanced and does not alert; the third saved nothing new
    since the second began and raises the alert, naming set-aside; set-aside works; it withdraws."""
    memory, inbox, state, propose, binding, calls, raw = setup
    real = memory.add_text
    monkeypatch.setattr(memory, 'add_text', lambda *a, **k: (_ for _ in ()).throw(SystemExit('title exists')))
    with pytest.raises(SystemExit):
        cycle(memory, inbox, state, propose, binding)
    assert open_alerts(inbox) == []
    monkeypatch.setattr(memory, 'add_text', lambda *a, **k: (_ for _ in ()).throw(ValueError('dimension 7')))
    status = cycle(memory, inbox, state, propose, binding)
    assert open_alerts(inbox) == [] and 'stopped' not in status  # a step was saved since the first began
    status = cycle(memory, inbox, state, propose, binding)
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['sequence'] == 1 and stopped['cycles'] == 3 and stopped['reason'] == 'no_new_steps'
    assert stopped['ended'] == 'phase_failed' and stopped['error_type'] == 'ValueError'
    assert stopped['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'" and status['stopped'] == stopped
    assert 'dimension' not in json.dumps(open_alerts(inbox))  # a safe reason, never raw text
    set_aside(memory, inbox, state, 1, 'the writer fails; looking into it')
    monkeypatch.setattr(memory, 'add_text', real)
    status = cycle(memory, inbox, state, forbidden, binding)
    assert open_alerts(inbox) == [] and 'stopped' not in status
    assert status['set_aside'] == [dict(sequence=1, state='set_aside', reason='requested')]
    assert len(calls) == 1 and chapters(memory) == []


def test_a_damaged_head_gets_out_with_set_aside_and_later_input_is_learned(setup, monkeypatch):
    """(B, without reselect) An inbox revision of the head batch changes: the head stops, the alert
    names set-aside, which needs no original, its record keeps the fingerprints, and later input
    is learned."""
    memory, inbox, state, propose, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    real = inbox.restore
    monkeypatch.setattr(inbox, 'restore', lambda revision: b'tampered')
    cycle(memory, inbox, state, propose, binding)
    status = cycle(memory, inbox, state, propose, binding)
    assert status['stopped']['sequence'] == 1 and status['stopped']['operation'].endswith("--sequence 1 --reason '<why>'")
    answer = set_aside(memory, inbox, state, 1, 'its source cannot be restored')
    assert answer['state'] == 'recorded' and 'cannot be reconsidered with a command today' in answer['note']
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'
    entry = set_aside_entries(state)[0]
    job = json.loads((state/'batch-1.json').read_text())
    assert entry['revisions'] == job['inputs']['revisions'] and entry['note'] == 'its source cannot be restored'
    assert entry['job'] == 'batch-1.json' and entry['input_hash'] == job['input_hash'] and entry['event_key']
    monkeypatch.setattr(inbox, 'restore', real)
    next_input(inbox, raw)
    assert again(memory, inbox, state, newest(), binding)['receipt']['state'] == 'applied'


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
    assert stopped['reason'] == 'no_new_steps' and stopped['ended'] == 'cycle_interrupted'
    assert stopped['cycles'] == 2 and stopped['sequence'] == 1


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
    return 1


STATES = ['awaiting the model', 'between lookups', 'after a correction', 'corrections spent',
          'proposed, not staged', 'staged, uncommitted', 'writer refusals spent', 'failed in the surroundings',
          'deferred', 'begun by another version']


@pytest.mark.parametrize('name', STATES)
def test_set_aside_gets_the_head_out_of_every_state_it_can_stand_in(setup, monkeypatch, name):
    memory, inbox, state, _, binding, _, _ = setup
    sequence = state_of(setup, monkeypatch, name)
    before = chapters(memory)
    assert head_operation(memory, state, sequence, COMMAND)[0] == 'prepared'
    assert set_aside(memory, inbox, state, sequence, 'chosen by the being')['state'] == 'recorded'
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


# SabioAstra's second round on #161 (dbe29fa).

LONG = dict(max_steps=6, capture_limit=1, retrieval='lexical', set_aside_command=COMMAND)


def two_batches(setup):
    memory, inbox, state, _, binding, _, raw = setup
    # A second session: with capture_limit=1 each is its own batch.
    inbox.observe('session-b', {'hook_event_name': 'Stop'}, raw.replace(b'Jo taught', b'Ana showed'))
    return memory, inbox, state, binding


def missing(field):
    return lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[
        record(s, title='Jo'), {k: v for k, v in record(s, key='two', title='Two').items() if k != field}])


def test_the_second_batch_of_a_cycle_is_its_own_head_with_its_own_alert(setup):
    """Batch 1 is decided, batch 2 spends its corrections in the same cycle: the alert names batch 2
    and stays open; batch 2 was recorded as the head before it was worked on."""
    memory, inbox, state, binding = two_batches(setup)
    calls = []
    good = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])
    status = worker(memory, inbox, state, answers(calls, good, missing('kind')), binding, **LONG)['status']
    assert status['stopped']['sequence'] == 2 and status['stopped']['reason'] == 'corrections_exhausted'
    assert [a['stopped']['sequence'] for a in open_alerts(inbox)] == [2]
    head = json.loads((state/'capture-head.json').read_text())
    assert head['sequence'] == 2 and head['cycles'] == 1 and head['waiting']
    assert chapters(memory) == ['Jo'] and len(calls) == 4


def test_a_cycle_cut_during_the_second_batch_alerts_at_the_next_start(setup):
    memory, inbox, state, binding = two_batches(setup)
    calls = []
    good = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])
    def cut(s):
        raise SystemExit('cut')
    with pytest.raises(SystemExit):
        worker(memory, inbox, state, answers(calls, good, cut), binding, **LONG)
    assert json.loads((state/'capture-head.json').read_text())['sequence'] == 2
    failing = lambda request, path: (_ for _ in ()).throw(RuntimeError('still failing'))
    status = worker(memory, inbox, state, failing, binding, **LONG)['status']
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['sequence'] == 2 and stopped['cycles'] == 2 and stopped['reason'] == 'no_new_steps'
    assert stopped['ended'] == 'cycle_interrupted'
    assert status['stopped']['sequence'] == 2


def test_alerts_receives_the_batch_the_safe_reason_and_the_exact_operation(setup):
    """Through safe_projection, the entry point the Alerts observer reads, within its contract."""
    from provider_status import safe_projection
    memory, inbox, state, binding = two_batches(setup)
    good = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])
    worker(memory, inbox, state, answers([], good, missing('why_durable')), binding, **LONG)
    item = next(i for i in safe_projection(inbox)['items'] if i['processing_state'] == 'open'
                and i['problem_code'] == 'worker_stalled')
    assert 'batch 2' in item['summary'] and 'corrections_exhausted' in item['summary']
    assert item['action'].endswith(f"{COMMAND} --sequence 2 --reason '<why>'")
    contract(item)


def contract(item):
    import re
    from pathlib import Path
    limits = dict(summary=280, action=500)
    schema = Path(__file__).resolve().parents[2]/'daimon-alerts'/'schemas'/'daimon-alerts-v1.json'
    if schema.is_file():
        fields = json.loads(schema.read_text())['$defs']['IncidentInput']['properties']
        limits = {k: fields[k]['maxLength'] for k in limits}
    for field, limit in limits.items():
        assert 1 <= len(item[field]) <= limit and not re.search(r'[\x00-\x1f\x7f]', item[field])


def set_aside_first(setup):
    memory, inbox, state, _, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    set_aside(memory, inbox, state, 1, 'first')
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'
    return memory, inbox, state, binding, raw


def failing_write(monkeypatch, name, *, after_rename=False):
    """The producer's checkpoint of `name` fails: before the rename (nothing written) or, like an
    fsync error on the directory, after it (written, durability unknown)."""
    import portable_producer
    real = portable_producer.checkpoint
    def checkpoint(path, value):
        if path.name == name:
            if after_rename:
                real(path, value)
            raise OSError('fsync failed')
        return real(path, value)
    monkeypatch.setattr(portable_producer, 'checkpoint', checkpoint)
    return lambda: monkeypatch.setattr(portable_producer, 'checkpoint', real)


def good(s):
    return dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])


def unreadable(monkeypatch, name, times=None):
    """Reading the state file `name` fails (EIO), always or for the next `times` reads."""
    import pathlib
    real, left = pathlib.Path.read_bytes, dict(n=times)
    def read_bytes(self, *a, **k):
        if self.name == name and (left['n'] is None or left['n'] > 0):
            if left['n'] is not None:
                left['n'] -= 1
            raise OSError(5, 'Input/output error')
        return real(self, *a, **k)
    monkeypatch.setattr(pathlib.Path, 'read_bytes', read_bytes)
    return lambda: monkeypatch.setattr(pathlib.Path, 'read_bytes', real)


def prepared_head(setup):
    memory, inbox, state, propose, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    return memory, inbox, state, propose, binding


def test_set_aside_answers_recorded_when_its_write_errs_after_the_rename_and_reads_back(setup, monkeypatch):
    memory, inbox, state, propose, binding = prepared_head(setup)
    restore = failing_write(monkeypatch, 'batch-1.json', after_rename=True)
    answer = set_aside(memory, inbox, state, 1, 'first')
    restore()
    assert answer['state'] == 'recorded' and answer['durable'] is False
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'


def test_set_aside_answers_not_recorded_only_when_it_is_proven(setup, monkeypatch):
    memory, inbox, state, propose, binding = prepared_head(setup)
    restore = failing_write(monkeypatch, 'batch-1.json')
    assert set_aside(memory, inbox, state, 1, 'first') == dict(sequence=1, state='not_recorded', note='nothing will happen')
    restore()
    assert again(memory, inbox, state, propose, binding)['receipt']['state'] == 'applied'


def test_set_aside_answers_unknown_when_the_write_errs_and_it_cannot_be_read_back(setup, monkeypatch):
    """SabioAstra r4 (1) on set-aside: fsync fails after the rename and the read-back fails too. The
    answer is unknown, naming where to look, never "nothing will happen"."""
    memory, inbox, state, propose, binding = prepared_head(setup)
    restore_write = failing_write(monkeypatch, 'batch-1.json', after_rename=True)
    import portable_producer
    real_read = portable_producer.read_state
    def read_state(path):
        if Path(path).name == 'batch-1.json' and seen['written']:
            raise portable_producer.StateUnreadable('batch-1.json')
        return real_read(path)
    from pathlib import Path
    seen = dict(written=False)
    real_ckpt = portable_producer.checkpoint
    def checkpoint(path, value):
        seen['written'] = True
        return real_ckpt(path, value)
    monkeypatch.setattr(portable_producer, 'checkpoint', checkpoint)
    monkeypatch.setattr(portable_producer, 'read_state', read_state)
    answer = set_aside(memory, inbox, state, 1, 'first')
    assert answer['state'] == 'unknown' and 'batch-1.json' in answer['look'] and 'nothing will happen' not in json.dumps(answer)
    monkeypatch.setattr(portable_producer, 'read_state', real_read)
    restore_write()
    # SabioAstra r5 (1): repeated with a failure before the rename, the answer describes the file
    # on disk after the attempt: the earlier mark is there, so it is recorded.
    restore_write = failing_write(monkeypatch, 'batch-1.json')
    answer = set_aside(memory, inbox, state, 1, 'again')
    restore_write()
    assert answer['state'] == 'recorded' and answer['durable'] is False
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'


@pytest.mark.parametrize('name', ['index.json', 'batch-1.json'])
def test_set_aside_changes_nothing_when_the_state_it_depends_on_cannot_be_read(setup, monkeypatch, name):
    """SabioAstra r4 (2) on set-aside: a transient read failure is never taken for "no such batch"."""
    from portable_producer import StateUnreadable
    memory, inbox, state, propose, binding = prepared_head(setup)
    before = (state/'batch-1.json').read_text()
    restore = unreadable(monkeypatch, name)
    with pytest.raises(StateUnreadable, match=name):
        set_aside(memory, inbox, state, 1, 'first')
    restore()
    assert (state/'batch-1.json').read_text() == before


@pytest.mark.parametrize('name', ['index.json', 'capture-head.json', 'batch-1.json'])
def test_a_worker_state_file_that_cannot_be_read_stops_capture_in_place_and_alerts(setup, monkeypatch, name):
    """SabioAstra r4 (2) on the worker: a read error is never absence. Nothing is decided or written
    from it; the alert goes out at once naming the file; once it reads, capture goes on."""
    memory, inbox, state, propose, binding = prepared_head(setup)
    cycle(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    files = {p.name: p.read_bytes() for p in state.glob('*.json') if p.name != 'worker-status.json'}
    restore = unreadable(monkeypatch, name)
    status = cycle(memory, inbox, state, forbidden, binding)
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['state'] == 'unreadable' and stopped['file'] == name and stopped['reason'] == 'state_unreadable'
    assert status['stopped'] == stopped and status['phases']['capture']['reason_code'] == 'state_unreadable'
    assert chapters(memory) == [] and not (state/'batch-2.json').exists()
    assert {p.name: open(p, 'rb').read() for p in state.glob('*.json') if p.name not in ('worker-status.json',)} \
        .get(name) == files.get(name)  # never written over
    restore()
    status = cycle(memory, inbox, state, propose, binding)
    assert chapters(memory) == ['Jo'] and open_alerts(inbox) == [] and 'stopped' not in status


def test_a_set_aside_registry_that_cannot_be_read_is_not_reported_as_none(setup, monkeypatch, tmp_path):
    import session_harvest
    memory, inbox, state, propose, binding = prepared_head(setup)
    set_aside(memory, inbox, state, 1, 'first')
    again(memory, inbox, state, forbidden, binding)
    restore = unreadable(monkeypatch, 'set-aside.json')
    status = cycle(memory, inbox, state, forbidden, binding)
    assert status['set_aside_unreadable'] is True and 'set_aside' not in status
    result = dict(being='fixture', planned_at='2026-12-23T03:00:00', mode='live', quota=dict(state='ok'),
                  requests=[], deferred_by_quota=[], skipped=[])
    report = session_harvest.night_report(result, dict(budget={}, state_dir=str(tmp_path / 'harvest'),
                                                       capture_worker_state=str(state)))
    assert 'set-aside.json in the capture worker state cannot be read now' in report
    restore()


def test_the_status_never_keeps_the_operation_of_a_decided_batch(setup, tmp_path):
    """SabioAstra r3 (3): batch 1 recovers and batch 2 fails for the first time in the same cycle:
    the alert, the worker status and the night report agree that nothing is stopped."""
    import session_harvest
    memory, inbox, state, binding = two_batches(setup)
    failing = lambda request, path: (_ for _ in ()).throw(RuntimeError('transport'))
    worker(memory, inbox, state, failing, binding, **LONG)
    status = worker(memory, inbox, state, failing, binding, **LONG)['status']
    assert status['stopped']['sequence'] == 1 and status['stopped']['state'] == 'prepared'
    calls = []
    def once_then_fail(request, path):
        calls.append(request)
        if len(calls) > 1:
            raise RuntimeError('transport')
        return {'selection': good(json.loads(request['messages'][1]['content'])['sources']), 'dispatch': {'model': 'f', 'calls': 1}}
    status = worker(memory, inbox, state, once_then_fail, binding, **LONG)['status']
    head = json.loads((state/'capture-head.json').read_text())
    assert head['sequence'] == 2 and 'stopped' not in head and 'stopped' not in status
    assert open_alerts(inbox) == [] and json.loads((state/'worker-status.json').read_text()).get('stopped') is None
    result = dict(being='fixture', planned_at='2026-12-23T03:00:00', mode='live', quota=dict(state='ok'),
                  requests=[], deferred_by_quota=[], skipped=[])
    report = session_harvest.night_report(result, dict(budget={}, state_dir=str(tmp_path / 'harvest'),
                                                       capture_worker_state=str(state)))
    assert 'Capture stopped' not in report


@pytest.mark.parametrize('field', ['kind', 'why_durable'])
def test_a_missing_declaration_is_corrected_before_any_record_of_the_selection_is_written(setup, field):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    def both(s):
        assert chapters(memory) == []  # nothing of the malformed selection was written
        return dict(outcome='applied', reason='Encounter', links=[], records=[record(s, title='Jo')])
    result = again(memory, inbox, state, answers(calls, missing(field), both), binding)
    assert result['receipt']['state'] == 'applied' and len(calls) == 2
    reply = json.loads(calls[1]['messages'][-1]['content'])
    feedback = reply.get('selection_feedback', reply)['selection_error']
    assert f'records[1] must declare {field}' in feedback and chapters(memory) == ['Jo']


def test_a_declared_kind_outside_dmk_is_still_held_and_reported_not_corrected(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    project = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[
        record(s, title='Jo'), record(s, key='two', title='Two', kind='project')])
    result = again(memory, inbox, state, answers(calls, project), binding)
    assert len(calls) == 1 and result['held_from_dmk'] == 1 and chapters(memory) == ['Jo']


def fresh(root, monkeypatch):
    """The setup fixture's world, under `root` (one per fault point)."""
    import importlib.util
    from pathlib import Path
    from capture_inbox import Inbox
    monkeypatch.setenv('HMK_AGENT_MEMORY_BASE', str(root/'canon'))
    monkeypatch.setenv('HMK_DB_PATH', str(root/'canon/library.db'))
    spec = importlib.util.spec_from_file_location('producer_memory', Path(__file__).resolve().parents[1]/'scripts'/'memoryctl.py')
    memory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(memory)
    memory.init_db()
    binding = {'subject': 'fixture:ilex', 'source_instance': 'fixture:desk'}
    inbox = Inbox(root/'capture.sqlite', binding)
    raw = (json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [
        {'type': 'input_text', 'text': 'Jo taught a clamp technique on June 3.'}]}})+'\n').encode()
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw)
    return memory, inbox, root/'processor', binding


def prepared(root, monkeypatch, kind):
    memory, inbox, state, binding = fresh(root, monkeypatch)
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    set_aside(memory, inbox, state, 1, 'first')
    return memory, inbox, state, binding


def outcome(memory, state):
    return (chapters(memory), set_aside_entries(state)[0]['state'], json.loads((state/'index.json').read_text())['sequence'])


@pytest.mark.parametrize('after_rename', [False, True])
@pytest.mark.parametrize('kind', ['set_aside'])
def test_every_write_while_a_set_aside_batch_is_decided_is_recovered_by_running_again(tmp_path, monkeypatch, kind, after_rename):
    """A fault at each checkpoint and at each ledger step: the next run finishes with the same
    decision, no further model call, and the registry and cursor where a clean run leaves them."""
    import portable_producer
    good = lambda s: dict(outcome='applied', reason='Encounter', links=[], records=[record(s)])
    real, seen, fail = portable_producer.checkpoint, [], dict(at=None)
    def checkpoint(path, value):
        seen.append(path.name)
        if len(seen) == fail['at']:
            if after_rename:  # an fsync error on the directory after the rename
                real(path, value)
            raise OSError('disk full')
        return real(path, value)
    monkeypatch.setattr(portable_producer, 'checkpoint', checkpoint)
    memory, inbox, state, binding = prepared(tmp_path/'clean', monkeypatch, kind)
    del seen[:]
    calls = []
    again(memory, inbox, state, answers(calls, good), binding)
    expected, total, model = outcome(memory, state), len(seen), len(calls)
    assert total >= 3 and expected[1] == 'set_aside'
    points = [('write', n) for n in range(1, total+1)] + [
        ('ledger', p) for p in ('before_stage', 'after_stage', 'after_canon_commit')]
    for point in points:
        memory, inbox, state, binding = prepared(tmp_path/f'{point[0]}-{point[1]}', monkeypatch, kind)
        del seen[:]
        fail['at'] = point[1] if point[0] == 'write' else None
        def ledger(at, point=point):
            if point == ('ledger', at):
                raise OSError('interrupted')
        calls = []
        with pytest.raises(OSError):
            again(memory, inbox, state, answers(calls, good), binding, _fault=ledger)
        fail['at'] = None
        # complete, or idle when the faulted write was the cursor's and its rename happened
        assert again(memory, inbox, state, answers(calls, good), binding)['state'] in ('complete', 'idle'), point
        assert outcome(memory, state) == expected and len(calls) == model, point




def test_the_night_report_says_a_set_aside_batch_cannot_be_reconsidered_with_a_command_today(setup, tmp_path):
    import session_harvest
    memory, inbox, state, binding, raw = set_aside_first(setup)
    result = dict(being='fixture', planned_at='2026-12-23T03:00:00', mode='live', quota=dict(state='ok'),
                  requests=[], deferred_by_quota=[], skipped=[])
    report = session_harvest.night_report(result, dict(budget={}, state_dir=str(tmp_path / 'harvest'),
                                                       capture_worker_state=str(state)))
    assert 'batch 1: set aside on request' in report and 'cannot be reconsidered with a command today' in report
    assert 'reselect' not in report


def test_alerts_receives_which_state_file_cannot_be_read(setup, monkeypatch):
    from provider_status import safe_projection
    memory, inbox, state, propose, binding = prepared_head(setup)
    cycle(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    unreadable(monkeypatch, 'index.json')
    cycle(memory, inbox, state, forbidden, binding)
    item = next(i for i in safe_projection(inbox)['items'] if i['processing_state'] == 'open'
                and i['problem_code'] == 'worker_stalled')
    assert 'index.json cannot be read now' in item['summary'] and 'index.json' in item['action']
    contract(item)



# SabioAstra r5 (2): one reader for every state file. Present with a wrong shape is unreadable.

DAMAGE = {
    'null': b'null', 'list': b'[]', 'string': b'""', 'zero': b'0', 'false': b'false', 'empty file': b'',
    'truncated': b'{"seq', 'wrong field types': None, 'permission error': 'chmod',
}
WRONG_TYPES = {
    'index.json': {'owner': [], 'after': '0', 'sequence': True, 'source_revisions': {}},
    'capture-head.json': {'sequence': '1', 'cycles': 1, 'since_ns': 0, 'waiting': 1, 'reason': 'x'},
    'batch-1.json': {'owner': {}, 'inputs': [], 'input_hash': 1, 'code_hash': 'x', 'state': 'prepared', 'sequence': 1},
    'source-group-after-0.json': {'group': [], 'hash': 1},
    'set-aside.json': {'schema': 'dmk.capture-set-aside/v1', 'batches': {'1': {'sequence': '1', 'state': 0}}},
}


def world_with(setup, name, monkeypatch):
    """A world where `name` is a state file the next cycle reads before deciding anything."""
    memory, inbox, state, propose, binding, _, raw = setup
    failing = lambda r, p: (_ for _ in ()).throw(RuntimeError('transport'))
    if name == 'index.json':  # batch 1 decided; new input waits
        cycle(memory, inbox, state, propose, binding)
        next_input(inbox, raw)
    elif name == 'source-group-after-0.json':  # the group is frozen, its batch file not yet written
        restore = failing_write(monkeypatch, 'batch-1.json')
        cycle(memory, inbox, state, failing, binding)
        restore()
        assert not (state/'batch-1.json').exists()
    elif name == 'set-aside.json':  # batch 1 set aside and recorded; batch 2 set aside, not yet decided
        cycle(memory, inbox, state, failing, binding)
        set_aside(memory, inbox, state, 1, 'first')
        cycle(memory, inbox, state, forbidden, binding)
        next_input(inbox, raw)
        cycle(memory, inbox, state, failing, binding)
        set_aside(memory, inbox, state, 2, 'second')
    else:  # batch 1 prepared, its head recorded
        cycle(memory, inbox, state, failing, binding)
    assert (state/name).exists(), name
    return memory, inbox, state, binding


@pytest.mark.parametrize('damage', list(DAMAGE))
@pytest.mark.parametrize('name', list(WRONG_TYPES))
def test_every_state_file_damaged_in_every_way_stops_capture_in_place(setup, monkeypatch, name, damage):
    import os
    memory, inbox, state, binding = world_with(setup, name, monkeypatch)
    path = state/name
    original = path.read_bytes()
    others = {p.name: p.read_bytes() for p in state.glob('*.json') if p.name not in (name, 'worker-status.json')}
    titles = chapters(memory)
    if DAMAGE[damage] == 'chmod':
        if os.geteuid() == 0:
            pytest.skip('root reads any file')
        path.chmod(0)
    else:
        path.write_bytes(json.dumps(WRONG_TYPES[name]).encode() if DAMAGE[damage] is None else DAMAGE[damage])
    damaged = path.read_bytes() if DAMAGE[damage] != 'chmod' else None
    propose = answers([], lambda s: dict(outcome='applied', reason='Encounter', links=[],
                                         records=[record(s, key='later', title='A later lesson', source_ids=[s[-1]['id']])]))
    status = cycle(memory, inbox, state, propose, binding)
    stopped = [a['stopped'] for a in open_alerts(inbox) if a['stopped'].get('file')]
    assert stopped and stopped[-1]['file'] == name and stopped[-1]['state'] == 'unreadable', status['phases']
    assert status['phases']['capture']['reason_code'] == 'state_unreadable'
    assert chapters(memory) == titles  # nothing admitted
    if damaged is not None:
        assert path.read_bytes() == damaged  # never written over
    else:
        path.chmod(0o600)
        assert path.read_bytes() == original
    for other, data in others.items():
        if other != 'capture-head.json':
            assert (state/other).read_bytes() == data, other
    path.chmod(0o600)
    path.write_bytes(original)
    status = cycle(memory, inbox, state, propose, binding)
    assert 'stopped' not in status or not status['stopped'].get('file')
    assert not [a for a in open_alerts(inbox) if a["stopped"].get("file")], (status["phases"], json.loads((state/"capture-head.json").read_text()))


# SabioAstra r6 (1): every nested object that orders something is validated in the file's shape.
# A wrong set-aside mark is never read as "skip this batch"; it stops capture in place.

def _set(path, value):
    def change(v):
        target = v
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        return v
    return change


def _entry(field, value):
    def change(v):
        next(iter(v['batches'].values()))[field] = value
        return v
    return change


NESTED = {
    'batch-1.json': {
        'mark empty': _set(['set_aside'], {}),
        'mark wrong types': _set(['set_aside'], {'note': [], 'at': False}),
        'mark without time': _set(['set_aside'], {'note': 'a note'}),
        'mark blank note': _set(['set_aside'], {'note': ' ', 'at': 1}),
        'mark zero time': _set(['set_aside'], {'note': 'a note', 'at': 0}),
        'mark extra field': _set(['set_aside'], {'note': 'a note', 'at': 1, 'reselect': True}),
        'mark null': _set(['set_aside'], None),
        'proposal selection list': _set(['proposal'], {'selection': []}),
        'proposal set_aside other': _set(['proposal'], {'selection': {}, 'set_aside': 'later'}),
        'decision unknown outcome': _set(['decision'], {'outcome': 'maybe', 'records': [], 'links': []}),
        'decision records not objects': _set(['decision'], {'outcome': 'applied', 'records': ['x'], 'links': []}),
        'navigation steps text': _set(['navigation'], {'steps': 'x'}),
        'revision wrong types': _set(['inputs', 'revisions'], {'k': {'revision': '1', 'sha256': ''}}),
        'state unknown': _set(['state'], 'reselected'),
    },
    'capture-head.json': {
        'stopped empty': _set(['stopped'], {}),
        'stopped unknown state': _set(['stopped'], {'state': 'elsewhere', 'sequence': 1}),
        'error_type blank': _set(['error_type'], ' '),
        'sequence zero': _set(['sequence'], 0),
    },
    'set-aside.json': {
        'entry note list': _entry('note', []),
        'entry time text': _entry('at', '1'),
        'entry state other': _entry('state', 'reselected'),
        'entry without job': _entry('job', ''),
        'entry key mismatch': lambda v: dict(v, batches={'9': next(iter(v['batches'].values()))}),
    },
    'index.json': {
        'revision text': _set(['source_revisions'], {'k': '1'}),
        'window progress text': _set(['window_progress'], {'k': 'x'}),
    },
    'source-group-after-0.json': {
        'latest list': _set(['group', 'latest'], []),
        'observations object': _set(['group', 'observations'], {}),
    },
}


@pytest.mark.parametrize('name,case', [(n, c) for n, cases in NESTED.items() for c in cases])
def test_every_nested_order_damaged_stops_capture_in_place(setup, monkeypatch, name, case):
    memory, inbox, state, binding = world_with(setup, name, monkeypatch)
    path = state/name
    original = path.read_bytes()
    others = {p.name: p.read_bytes() for p in state.glob('*.json') if p.name not in (name, 'worker-status.json')}
    titles = chapters(memory)
    path.write_bytes(json.dumps(NESTED[name][case](json.loads(original))).encode())
    damaged = path.read_bytes()
    propose = answers([], lambda s: dict(outcome='applied', reason='Encounter', links=[],
                                         records=[record(s, key='later', title='A later lesson', source_ids=[s[-1]['id']])]))
    status = cycle(memory, inbox, state, propose, binding)
    stopped = [a['stopped'] for a in open_alerts(inbox) if a['stopped'].get('file')]
    assert stopped and stopped[-1]['file'] == name and stopped[-1]['state'] == 'unreadable', status['phases']
    assert chapters(memory) == titles  # nothing admitted, no batch skipped
    assert path.read_bytes() == damaged  # never written over
    for other, data in others.items():
        if other != 'capture-head.json':
            assert (state/other).read_bytes() == data, other
    path.write_bytes(original)
    status = cycle(memory, inbox, state, propose, binding)
    assert not [a for a in open_alerts(inbox) if a['stopped'].get('file')], status['phases']


# SabioAstra r7: a batch with a confirmed set-aside mark is only ever decided as omitted.

def marked_with_answer(setup, *, keep_decision):
    """Mark confirmed, omission proposal saved, interrupted before the writer; then only
    proposal.selection is damaged back to an applied answer, `set_aside: requested` kept."""
    memory, inbox, state, _, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    assert set_aside(memory, inbox, state, 1, 'first')['state'] == 'recorded'
    with pytest.raises(OSError):
        again(memory, inbox, state, forbidden, binding,
              _fault=lambda at: (_ for _ in ()).throw(OSError('cut')) if at == 'before_stage' else None)
    path = state/'batch-1.json'
    job = json.loads(path.read_text())
    assert job['proposal']['set_aside'] == 'requested' and 'set_aside' in job
    job['proposal']['selection'] = dict(outcome='applied', reason='Encounter', links=[],
                                        records=[record(job['inputs']['sources'])])
    if not keep_decision:
        for key in ('decision', 'decision_for', 'decision_hash'):
            job.pop(key, None)
    path.write_text(json.dumps(job))
    return memory, inbox, state, binding


@pytest.mark.parametrize('keep_decision', [False, True])
@pytest.mark.parametrize('reader', ['coherence check', 'writer check only'])
def test_a_marked_batch_is_never_applied_whatever_its_proposal_says(setup, monkeypatch, reader, keep_decision):
    import state_files
    memory, inbox, state, binding = marked_with_answer(setup, keep_decision=keep_decision)
    if reader == 'writer check only':  # the reader's second line removed: the writer still refuses
        monkeypatch.setattr(state_files, 'omission_only', lambda job: True)
    damaged = (state/'batch-1.json').read_bytes()
    cursor = lambda: (state/'index.json').read_bytes() if (state/'index.json').exists() else None
    before = cursor()
    with pytest.raises(state_files.StateUnreadable, match='batch-1.json'):
        again(memory, inbox, state, forbidden, binding)
    status = cycle(memory, inbox, state, forbidden, binding)
    stopped = open_alerts(inbox)[-1]['stopped']
    assert stopped['file'] == 'batch-1.json' and stopped['reason'] == 'state_unreadable'
    assert status['phases']['capture']['reason_code'] == 'state_unreadable'
    assert chapters(memory) == []  # nothing written for a batch listed as set aside
    assert (state/'batch-1.json').read_bytes() == damaged and cursor() == before  # not advanced
    with memory.connect() as con:
        assert con.execute("SELECT count(*) FROM capture_events WHERE state='applied'").fetchone()[0] == 0


def test_the_version_switch_refuses_while_a_marked_batch_is_undecided_and_names_what_to_do(setup, tmp_path):
    memory, inbox, state, _, binding, _, raw = setup
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, lambda r, p: (_ for _ in ()).throw(RuntimeError('transport')), binding)
    set_aside(memory, inbox, state, 1, 'first')
    value = dict(state_dir=str(state), database=memory.DB_PATH, inbox=str(inbox.path))
    report = version_switch.inspect(value, tmp_path/'profile.json')
    assert report['state'] == 'refused' and report['items'][0]['set_aside'] is True
    assert 'capture batch 1 is set aside on request and not yet decided' in report['message']
    assert "let this version's worker finish it" in report['message'] and 'memory_runtime.py run' in report['message']
    assert '--sequence 1' not in report['message']  # no second set-aside offered
    assert again(memory, inbox, state, forbidden, binding)['set_aside'] == 'requested'
    assert version_switch.inspect(value, tmp_path/'profile.json')['state'] == 'clear'


# Direction ruling (stopped means no progress): progress is the consultation steps a batch has
# saved, compared at the start of each cycle with the start of the previous one.

def search(n):
    return dict(outcome='lookup', requests=[dict(action='search', query=f'clamp {n}', record_uid='', offset=0,
                                                 expected_revision=0)])


def runs(memory, inbox, state, propose, binding, **kw):
    """One run: a start that is not continued (each call stands for one daily start)."""
    from memory_worker import run_once
    return run_once(memory, inbox, state, propose, binding, max_steps=3, retrieval='lexical',
                    set_aside_command=COMMAND, **dict(dict(navigation_steps=2), **kw))['status']


def healthy(calls):
    """A batch that consults five times, then decides: three runs of two steps."""
    return answers(calls, *[lambda s, n=n: search(n) for n in range(5)], good)


def test_a_healthy_batch_that_needs_three_runs_never_alerts(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    for _ in range(2):
        status = runs(memory, inbox, state, healthy(calls), binding)
        assert status['phases']['capture']['reason_code'] == 'navigation_budget_exhausted'
        assert open_alerts(inbox) == [] and 'stopped' not in status
    status = runs(memory, inbox, state, healthy(calls), binding)
    assert status['phases']['capture']['state'] == 'complete' and chapters(memory) == ['Jo']
    assert open_alerts(inbox) == [] and len(calls) == 6


def test_a_run_without_new_steps_alerts_at_the_start_of_the_next(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    failing = lambda request, path: (_ for _ in ()).throw(RuntimeError('transport'))
    runs(memory, inbox, state, healthy(calls), binding)          # saves two steps
    status = runs(memory, inbox, state, failing, binding)        # advanced since the first began: quiet
    assert open_alerts(inbox) == [] and 'stopped' not in status
    status = runs(memory, inbox, state, failing, binding)        # nothing saved since the second began
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'no_new_steps' and stopped['ended'] == 'phase_failed' and stopped['cycles'] == 3
    assert stopped['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'" and status['stopped'] == stopped
    # It advances again: the run after the one that saved steps withdraws the alert; the batch finishes.
    status = runs(memory, inbox, state, healthy(calls), binding)
    assert open_alerts(inbox)  # this run began with no new steps since the last began
    status = runs(memory, inbox, state, healthy(calls), binding)
    assert open_alerts(inbox) == [] and 'stopped' not in status


def test_a_cut_mid_cycle_without_saved_steps_counts(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    cut = lambda request, path: (_ for _ in ()).throw(KeyboardInterrupt())
    runs(memory, inbox, state, healthy(calls), binding)
    with pytest.raises(KeyboardInterrupt):
        runs(memory, inbox, state, cut, binding)                # began after a run that saved steps
    assert open_alerts(inbox) == []
    with pytest.raises(KeyboardInterrupt):
        runs(memory, inbox, state, cut, binding)                # the cut run saved nothing
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'no_new_steps' and stopped['ended'] == 'cycle_interrupted'


def test_the_total_step_limit_alerts_in_the_same_cycle_and_names_set_aside(setup, monkeypatch):
    memory, inbox, state, _, binding, _, _ = setup
    monkeypatch.setattr(selection_navigation, 'MAX_BATCH_STEPS', 3)
    calls = []
    status = runs(memory, inbox, state, answers(calls, *[lambda s, n=n: search(n) for n in range(9)]), binding,
                  navigation_steps=8)
    assert len(calls) == 3 and status['phases']['capture']['reason_code'] == 'step_limit_reached'
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'step_limit_reached' and stopped['cycles'] == 1
    assert stopped['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'" and status['stopped'] == stopped
    status = runs(memory, inbox, state, forbidden, binding)       # spent: stays stopped, no model call
    assert open_alerts(inbox)[0]['stopped']['reason'] == 'step_limit_reached'
    assert set_aside(memory, inbox, state, 1, 'consults without converging')['state'] == 'recorded'
    status = runs(memory, inbox, state, forbidden, binding)
    assert open_alerts(inbox) == [] and chapters(memory) == []
    assert status['set_aside'] == [dict(sequence=1, state='set_aside', reason='requested')]


def test_the_batch_count_spans_reopened_attempts_and_counts_each_answer_once():
    assert selection_navigation.MAX_BATCH_STEPS == 64
    a, b, c = (dict(request={'n': n}, proposal={'p': n}, results=[]) for n in range(3))
    unanswered = dict(request={'n': 9})
    job = dict(prior_attempts=[dict(reason='CanonicalTitleConflict', proposal={}, navigation=dict(steps=[a, b]))],
               navigation=dict(steps=[dict(a), c, unanswered],  # `a` reused after reopening: counted once
                               source_limit_recoveries=[dict(responses=[b, dict(request={'n': 4}, proposal={})])]))
    assert selection_navigation.batch_answers(job) == 4
    assert selection_navigation.batch_answers({}) == 0


def reopen(state):
    """What reopening on a title conflict does to the batch file: the navigation is archived."""
    path = state/'batch-1.json'
    job = json.loads(path.read_text())
    job.setdefault('prior_attempts', []).append(dict(reason='CanonicalTitleConflict', proposal=job.pop('proposal', {}),
                                                     navigation=job.pop('navigation', {})))
    job['context_attempt'] = job.get('context_attempt', 0) + 1
    job['state'] = 'prepared'
    path.write_text(json.dumps(job))


def endless(calls):
    return answers(calls, *[lambda s, n=n: search(n) for n in range(200)])


def test_progress_and_the_limit_count_the_whole_batch_across_a_reopening(setup, monkeypatch):
    memory, inbox, state, _, binding, _, _ = setup
    monkeypatch.setattr(selection_navigation, 'MAX_BATCH_STEPS', 5)
    calls = []
    runs(memory, inbox, state, endless(calls), binding)      # two answers
    reopen(state)
    status = runs(memory, inbox, state, endless(calls), binding)  # two new answers in a new attempt
    assert open_alerts(inbox) == [] and 'stopped' not in status
    status = runs(memory, inbox, state, endless(calls), binding)  # began after new answers: quiet; fifth answer
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'step_limit_reached' and stopped['cycles'] == 3 and len(calls) == 5
    assert json.loads((state/'capture-head.json').read_text())['steps'] == 4  # the batch's count at this start


@pytest.mark.parametrize('per_run,total,alerting_run', [
    (8, 8, 1),     # the two limits equal
    (8, 7, 1),     # total one below the run's budget
    (8, 9, 2),     # total one above
    (8, 64, 8),    # the default pair, where they always coincide
])
def test_the_total_limit_alerts_in_the_run_that_reaches_it(setup, monkeypatch, per_run, total, alerting_run):
    memory, inbox, state, _, binding, _, _ = setup
    monkeypatch.setattr(selection_navigation, 'MAX_BATCH_STEPS', total)
    # Only the total limit is under test: the other guards that ask for a final answer are lifted.
    monkeypatch.setattr(selection_navigation, 'MAX_NAVIGATION_INVOCATIONS', 1000)
    monkeypatch.setattr(selection_navigation, 'MAX_COMPLETED_LOOKUP_ROUNDS', 1000)
    calls = []
    for run in range(1, alerting_run + 1):
        status = runs(memory, inbox, state, endless(calls), binding, navigation_steps=per_run)
        if run < alerting_run:
            assert status['phases']['capture']['reason_code'] == 'navigation_budget_exhausted'
            assert open_alerts(inbox) == [], run
    assert status['phases']['capture']['reason_code'] == 'step_limit_reached' and len(calls) == total
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'step_limit_reached' and stopped['cycles'] == alerting_run
    assert stopped['operation'] == f"{COMMAND} --sequence 1 --reason '<why>'"


def test_a_head_recorded_before_the_step_count_sets_its_baseline_without_alerting(setup):
    memory, inbox, state, _, binding, _, _ = setup
    failing = lambda request, path: (_ for _ in ()).throw(RuntimeError('transport'))
    runs(memory, inbox, state, failing, binding)
    head = json.loads((state/'capture-head.json').read_text())
    del head['steps']  # as v3.20.0 wrote it
    (state/'capture-head.json').write_text(json.dumps(head))
    status = runs(memory, inbox, state, failing, binding)
    assert open_alerts(inbox) == [] and 'stopped' not in status
    assert json.loads((state/'capture-head.json').read_text())['steps'] == 0
    runs(memory, inbox, state, failing, binding)
    assert open_alerts(inbox)[0]['stopped']['reason'] == 'no_new_steps'


def test_a_head_that_cannot_be_prepared_for_its_source_budget_alerts_at_the_next_start(setup):
    """Oliva's state: the source closure exceeds the window, so no batch is ever prepared. No step
    is saved, so the second cycle with that head alerts (not_prepared, nothing to set aside)."""
    memory, inbox, state, _, binding, _, _ = setup
    small = dict(source_budget_bytes=200, source_max_bytes=200)
    status = runs(memory, inbox, state, forbidden, binding, **small)
    assert status['phases']['capture']['reason_code'] == 'source_context_budget_exceeded'
    assert open_alerts(inbox) == [] and not (state/'batch-1.json').exists()
    status = runs(memory, inbox, state, forbidden, binding, **small)
    stopped = open_alerts(inbox)[0]['stopped']
    assert stopped['reason'] == 'no_new_steps' and stopped['ended'] == 'source_context_budget_exceeded'
    assert stopped['state'] == 'not_prepared' and stopped['operation'] is None and status['stopped'] == stopped


# Direction ruling, proposal 2: while the batch advances, the worker starts another run at once,
# keeping its per-run step budget and the host's daily call cap untouched.

def start(memory, inbox, state, propose, binding, **kw):
    """One daily start: capture runs continue at once while it advances (and a run fits in time)."""
    return worker(memory, inbox, state, propose, binding, max_steps=3, retrieval='lexical',
                  set_aside_command=COMMAND, **dict(dict(navigation_steps=2, worst_run_seconds=1), **kw))['status']


def capped(calls, allowed):
    """A provider refusal (here a rate limit) after `allowed` calls today."""
    from provider_status import ProviderProblem
    inner = healthy(calls)
    def propose(request, path):
        if len(calls) >= allowed:
            raise ProviderProblem('pool', 'selection', dict(code='rate_limited', limit='daily_cap'))
        return inner(request, path)
    return propose


def test_a_three_run_batch_completes_in_one_start(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    status = start(memory, inbox, state, healthy(calls), binding)
    assert status['phases']['capture']['state'] == 'complete' and status['run'] == 3
    assert chapters(memory) == ['Jo'] and len(calls) == 6 and open_alerts(inbox) == []


def test_a_start_ended_by_the_daily_cap_with_progress_is_not_a_stop(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    status = start(memory, inbox, state, capped(calls, 3), binding)   # two runs: 2 answers, then 1 and the cap
    assert status['run'] == 2 and status['phases']['capture']['reason_code'] == 'rate_limited'
    assert open_alerts(inbox) == [] and 'stopped' not in status
    status = start(memory, inbox, state, healthy(calls), binding)     # next day: the start advanced, no stop
    assert open_alerts(inbox) == [] and 'stopped' not in status
    assert status['phases']['capture']['state'] == 'complete' and chapters(memory) == ['Jo']


def test_a_start_refused_by_the_cap_before_any_answer_alerts_at_the_next_start(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    start(memory, inbox, state, capped(calls, 2), binding)     # run 1 saves 2; run 2 is refused at once
    status = start(memory, inbox, state, capped(calls, 2), binding)   # began after progress: quiet; refused
    assert open_alerts(inbox) == [] and status['run'] == 1
    start(memory, inbox, state, capped(calls, 2), binding)     # nothing since the last start began
    assert open_alerts(inbox)[0]['stopped']['reason'] == 'no_new_steps'


def test_a_kill_between_two_runs_of_a_start_loses_nothing_and_does_not_alert(setup, monkeypatch):
    import memory_worker
    memory, inbox, state, _, binding, _, _ = setup
    real, seen = memory_worker.run_once, []
    def killed(*a, **k):
        seen.append(k.get('_run', 1))
        if len(seen) == 2:
            raise KeyboardInterrupt()  # the process dies after run 1, before run 2 begins
        return real(*a, **k)
    monkeypatch.setattr(memory_worker, 'run_once', killed)
    calls = []
    with pytest.raises(KeyboardInterrupt):
        start(memory, inbox, state, healthy(calls), binding)
    monkeypatch.setattr(memory_worker, 'run_once', real)
    assert len(calls) == 2
    status = start(memory, inbox, state, healthy(calls), binding)
    assert open_alerts(inbox) == [] and status['phases']['capture']['state'] == 'complete'
    assert chapters(memory) == ['Jo'] and len(calls) == 6  # every answer used once


def test_set_aside_between_starts_is_decided_in_one_run_without_a_model_call(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    start(memory, inbox, state, capped(calls, 3), binding)
    assert set_aside(memory, inbox, state, 1, 'not worth it')['state'] == 'recorded'
    status = start(memory, inbox, state, forbidden, binding)
    assert status['run'] == 1 and chapters(memory) == [] and open_alerts(inbox) == []
    assert status['set_aside'] == [dict(sequence=1, state='set_aside', reason='requested')]


def test_the_step_limit_ends_the_start_and_alerts_in_it(setup, monkeypatch):
    memory, inbox, state, _, binding, _, _ = setup
    monkeypatch.setattr(selection_navigation, 'MAX_BATCH_STEPS', 5)
    calls = []
    status = start(memory, inbox, state, endless(calls), binding)
    assert status['run'] == 3 and len(calls) == 5
    assert open_alerts(inbox)[0]['stopped']['reason'] == 'step_limit_reached'


def test_a_start_runs_at_most_eight_times_and_the_next_start_goes_on(setup, monkeypatch):
    import memory_worker
    memory, inbox, state, _, binding, _, _ = setup
    monkeypatch.setattr(selection_navigation, 'MAX_NAVIGATION_INVOCATIONS', 1000)
    monkeypatch.setattr(selection_navigation, 'MAX_COMPLETED_LOOKUP_ROUNDS', 1000)
    calls = []
    status = start(memory, inbox, state, endless(calls), binding)
    assert memory_worker.MAX_RUNS_PER_START == 8 and status['run'] == 8 and len(calls) == 16
    status = start(memory, inbox, state, endless(calls), binding)
    assert open_alerts(inbox) == [] and len(calls) == 32


def test_only_capture_continues_a_start_and_the_start_keeps_every_hold(setup):
    """SabioAstra r1 on #165: organization ran again after each continuation, and a hold reported
    by the first run vanished from the start's report."""
    memory, inbox, state, _, binding, _, _ = setup
    organized = []
    def organize():
        organized.append(1)
        return dict(state='pending', reason_code='rate_limited', held_from_dmk=1, event_key='organization:e1')
    calls = []
    status = start(memory, inbox, state, healthy(calls), binding, organize=organize)
    assert status['run'] == 3 and len(organized) == 1  # once per start, though refused
    assert status['phases']['organization']['reason_code'] == 'rate_limited'
    assert status['held_from_dmk']['count'] == 1 and len(status['held_from_dmk']['receipts']) == 1
    assert 'index' in status['phases'] and status['phases']['capture']['state'] == 'complete'
    assert json.loads((state/'worker-status.json').read_text()) == status


def test_a_start_begins_another_run_only_if_a_whole_worst_case_run_fits(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    status = start(memory, inbox, state, healthy(calls), binding, start_seconds=1500, worst_run_seconds=1500)
    assert status['run'] == 1 and len(calls) == 2   # 8 steps x 300 s would not fit: one run only
    assert open_alerts(inbox) == [] and 'stopped' not in status
    status = start(memory, inbox, state, healthy(calls), binding, start_seconds=1500, worst_run_seconds=1500)
    assert open_alerts(inbox) == [] and 'stopped' not in status  # ending for time after progress is normal


def test_a_continuing_run_never_begins_the_next_batch(setup):
    memory, inbox, state, binding = two_batches(setup)
    calls = []
    status = start(memory, inbox, state, healthy(calls), binding, capture_limit=1)
    assert status['phases']['capture']['state'] == 'complete' and status['run'] == 3
    assert not (state/'batch-2.json').exists()  # the next batch waits for the next start
    start(memory, inbox, state, healthy([]), binding, capture_limit=1)
    assert (state/'batch-2.json').exists()
