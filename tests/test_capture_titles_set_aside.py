"""Capture titles name the knowledge; a batch still invalid after its corrections is set aside
whole, retried once by the worker, then kept visible until selected again; the writer alone
decides identity, on the evidence in its final form (#157, rumbo ruling)."""
# ruff: noqa: F811
import copy
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once, reselect, set_aside_entries
from memory_worker import run, observe
import capturectl
import dmk_scope
import portable_capture
import selection_navigation
import source_selection


def record(sources, **fields):
    return dict(dict(key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[sources[0]['id']],
                     kind='experience', why_durable='it shapes the shared story'), **fields)


def answers(calls, *builders):
    """A proposer answering call n with builders[n-1] (the last one repeats), from the supplied sources."""
    def propose(request, path):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        build = builders[min(len(calls), len(builders)) - 1]
        return {'selection': build(sources), 'dispatch': {'model': 'fixture', 'calls': 1}}
    return propose


def applied(*records, links=()):
    return lambda s: dict(outcome='applied', reason='Encounter', records=[r(s) for r in records], links=list(links))


def chapters(memory):
    with memory.connect() as con:
        return [r[0] for r in con.execute('SELECT title FROM chapters ORDER BY id')]


def again(memory, inbox, state, propose, binding, **kw):
    return process_once(memory, inbox, state, propose, binding, retrieval='lexical', **kw)


# The title rule.

def test_todays_case_a_good_title_that_is_not_a_quotation_is_admitted_and_capture_goes_on(setup):
    memory, inbox, state, _, binding, _, raw = setup
    calls = []
    title = 'Verify file access as the user who consumes it'  # no such phrase in the source
    first = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, title=title))), binding)
    assert first['state'] == 'complete' and len(calls) == 1 and 'set_aside' not in first
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw + raw.replace(b'June 3', b'June 4'))
    second = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, key='b', title='A later lesson',
                                                                                  source_ids=[s[-1]['id']]))), binding)
    assert second['state'] == 'complete' and second['processed_through'] == 2
    assert chapters(memory) == [title, 'A later lesson']


DERIVED = 'Check access as the user who reads the file'


@pytest.mark.parametrize('title,held,harvested', [('', 'name the knowledge', DERIVED),
    ('Jo\x00', 'control characters', 'Jo'),  # the harvest removes them when it accepts the answer
    ('/srv/a/b.py --flag 0123456789abcdef ~/x/y.json', 'dominated by paths', DERIVED)])
def test_one_title_rule_for_the_worker_the_ledger_and_the_harvest(title, held, harvested):
    import session_harvest
    assert held in dmk_scope.title_hold(title)
    item = dict(kind='lesson', destination='dmk', text='Check access as the user who reads the file.', title=title)
    assert session_harvest.parse_answer('<harvest>' + json.dumps(dict(items=[item])) + '</harvest>')[0]['title'] == harvested
    scope = dict(kind='lesson', why_durable='it changes how every daimon checks files')
    written = dict(operation='add', scope=scope, raw='Check access.', raw_origin=dmk_scope.SOURCE_EXCERPT)
    assert held in dmk_scope.admit_record(dict(written, title=title))
    assert dmk_scope.admit_record(dict(written, title=DERIVED)) is None


def test_an_add_to_a_shelf_that_does_not_exist_is_refused_not_a_crash(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    result = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, shelf='nowhere'))), binding)
    assert result['state'] == 'complete' and result['set_aside'] == 'missing_shelf' and len(calls) == 3


# Identity: the writer, on the evidence in its final form.

def final_raw(memory, inbox, state, binding, refs=None):
    """The evidence the writer would store for the first source block, as the selection builds it."""
    probe = []
    again(memory, inbox, state, answers(probe, lambda s: dict(outcome='deferred', reason='probe', records=[], links=[])),
          binding)
    job = json.loads((state / 'batch-1.json').read_text())
    sources = selection_navigation.effective_sources(job)
    decision = portable_capture.selected_decision(
        dict(outcome='applied', reason='x', links=[], records=[record(sources, source_ids=refs or [sources[0]['id']])]),
        sources, [], reuse_source_envelopes=True)
    return decision['records'][0]['raw']


@pytest.mark.parametrize('variant', ['renamed', 'new key', 'repeated source'])
def test_an_add_with_the_evidence_of_a_current_record_is_refused_naming_it(setup, variant):
    """SabioAstra r1 (a renamed collision) and r2 ([A] against [A,A])."""
    memory, inbox, state, _, binding, _, _ = setup
    raw = final_raw(memory, inbox, state, binding)
    (state / 'batch-1.json').unlink()
    existing = memory.add_text('episodes', 'Jo', raw)
    change = {'renamed': dict(title='Jo invented the telescope'), 'new key': dict(key='scope', title='Telescope'),
              'repeated source': dict(key='scope', title='Telescope')}[variant]
    def build(s):
        extra = dict(change, source_ids=[s[0]['id'], s[0]['id']]) if variant == 'repeated source' else change
        return dict(outcome='applied', reason='Encounter', links=[], records=[record(s, **extra)])
    calls = []
    result = again(memory, inbox, state, answers(calls, build), binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted'
    assert result['set_aside'] == 'identical_evidence' and chapters(memory) == ['Jo']
    feedback = json.loads((state / 'batch-1.json').read_text())['navigation']['steps'][-1]['feedback']
    assert f'current record {existing}' in feedback['selection_error']  # named to the selector only


def test_two_names_of_the_same_memory_give_the_same_evidence():
    """SabioAstra r3: memory:<id> and memory:<UID> of one original are one evidence."""
    canon = [dict(id=1, record_uid='u-1', revision=1, raw='Jo taught a clamp technique.')]
    sources = [dict(id='s', content='Jo again.', channel='human_message', received_at='t', originating_body='b')]
    def raw(ref):
        value = dict(records=[dict(key='k', operation='add', title='T', source_ids=[ref, 's'])])
        return source_selection.source_decision(value, sources, canon)['records'][0]['raw']
    assert raw('memory:1') == raw('memory:u-1')


def test_the_writer_alone_refuses_identical_evidence_even_unvalidated(setup, monkeypatch):
    """With the selection's early check removed, the writer still refuses; the batch is not
    acknowledged and nothing is written twice."""
    memory, inbox, state, _, binding, _, _ = setup
    raw = final_raw(memory, inbox, state, binding)
    (state / 'batch-1.json').unlink()
    memory.add_text('episodes', 'Jo', raw)
    monkeypatch.setattr(selection_navigation, 'identical_evidence', lambda con, record: None)
    result = again(memory, inbox, state, answers([], applied(lambda s: record(s, key='scope', title='Telescope'))),
                   binding)
    assert result['state'] == 'pending' and result['reason_code'] == 'identical_evidence'
    assert chapters(memory) == ['Jo']
    with memory.connect() as con:
        assert capturectl.identical_evidence(con, dict(operation='add', raw=raw))


def test_an_update_that_would_copy_another_records_evidence_is_refused(setup):
    """SabioAstra r2 (the wrong record updated): an update may not make one record the copy of another."""
    memory, *_ = setup
    jo = memory.add_text('episodes', 'Jo', 'Jo taught a clamp technique.')
    other = memory.add_text('episodes', 'Other', 'Something else.')
    with memory.connect() as con:
        same = capturectl.identical_evidence(con, dict(operation='update', chapter_id=other,
                                                       raw='Jo taught a clamp technique.'))
        assert same['id'] == jo
        assert capturectl.identical_evidence(con, dict(operation='update', chapter_id=jo,
                                                       raw='Jo taught a clamp technique.')) is None


# Whole-answer validity.

MALFORMED = {
    'null': lambda s: None, 'list': lambda s: [], 'outcome=[]': lambda s: dict(outcome=[], reason='x', records=[], links=[]),
    'links=42': lambda s: dict(outcome='applied', reason='x', records=[record(s)], links=42),
    'record null title': lambda s: dict(outcome='applied', reason='x', links=[], records=[record(s), record(s, key='b', title=None)]),
    'record without sources': lambda s: dict(outcome='applied', reason='x', links=[], records=[record(s), {'key': 'b'}]),
    'bad link': lambda s: dict(outcome='applied', reason='x', records=[record(s)], links=[dict(source=[], target='jo', link_type=1)]),
    'invalid omitted': lambda s: dict(outcome='omitted', reason='x', records=[record(s)], links=[]),
    'invalid deferred': lambda s: dict(outcome='deferred', reason='x', records=[record(s)], links=[]),
    'lookup null requests': lambda s: dict(outcome='lookup', requests=None),
    'lookup bad request': lambda s: dict(outcome='lookup', requests=[dict(action='read', query=None, record_uid=3,
                                                                          offset='0', expected_revision=[])]),
    'applied nothing': lambda s: dict(outcome='applied', reason='x', records=[], links=[]),
}


@pytest.mark.parametrize('case', MALFORMED)
def test_a_batch_still_invalid_is_set_aside_whole_and_the_cursor_moves(setup, case):
    """SabioAstra r1-r3: no shape stops capture, nothing in an invalid answer is applied (no
    partial rescue, an omitted or deferred never becomes applied), and a reason is always kept."""
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    result = again(memory, inbox, state, answers(calls, MALFORMED[case]), binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted' and len(calls) == 3
    assert result['processed_through'] == 1 and result['set_aside'] and chapters(memory) == []
    entry, = set_aside_entries(state)
    assert entry['state'] == 'retry' and entry['job'] == 'batch-1.json' and entry['reason'] == result['set_aside']
    assert 'original' not in json.dumps(entry)  # a reference to the archived job, not a copy


def test_a_valid_deferral_stays_exactly_as_today(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    deferral = lambda s: dict(outcome='deferred', reason='Evidence is missing', records=[], links=[])
    result = again(memory, inbox, state, answers(calls, deferral), binding)
    assert result['state'] == 'deferred' and len(calls) == 1 and not (state / 'index.json').exists()
    assert again(memory, inbox, state, answers(calls, deferral), binding)['state'] == 'deferred' and len(calls) == 1
    assert set_aside_entries(state) == []


def test_retry_once_then_visible_then_selected_again(setup, monkeypatch):
    monkeypatch.setattr('memory_worker.maintain_index_once', lambda *a, **k: dict(state='idle'))
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    bad = MALFORMED['null']
    first = again(memory, inbox, state, answers(calls, bad), binding)
    assert first['set_aside'] and len(calls) == 3
    retried = again(memory, inbox, state, answers(calls, bad), binding)  # the worker's own cycle, once
    assert retried['state'] == 'complete' and len(calls) == 6 and retried['processed_through'] == 1
    entry, = set_aside_entries(state)
    assert entry['state'] == 'set_aside' and entry['selections'] == [1, 2]
    assert again(memory, inbox, state, answers(calls, bad), binding)['state'] == 'idle' and len(calls) == 6
    status = run(memory, inbox, state, answers(calls, bad), binding, organize=lambda: dict(state='idle'))['status']
    assert status['set_aside'] == [dict(sequence=1, state='set_aside', reason=entry['reason'], selections=[1, 2])]
    assert observe(state)['set_aside'] == status['set_aside'] and len(calls) == 6
    with pytest.raises(ValueError, match='reason'):
        reselect(inbox, state, 1, ' ')
    assert reselect(inbox, state, 1, 'the selector was fixed')['state'] == 'retry'
    good = applied(lambda s: record(s, title='Clamp technique'))
    result = again(memory, inbox, state, answers(calls, good), binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'applied'
    assert chapters(memory) == ['Clamp technique'] and result['processed_through'] == 1
    entry, = set_aside_entries(state)
    assert entry['state'] == 'reselected' and entry['admitted_by'] == 3 and entry['outcome'] == 'applied'
    assert run(memory, inbox, state, answers(calls, good), binding, organize=lambda: dict(state='idle'))['status'].get('set_aside') is None
    with pytest.raises(ValueError, match='no batch set aside'):
        reselect(inbox, state, 1, 'again')


def test_a_crash_after_the_third_diagnosis_makes_no_fourth_call(setup, monkeypatch):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    original = selection_navigation.checkpoint
    def crash(path, job):
        original(path, job)
        if 'disposition' in job.get('navigation', {}):
            raise RuntimeError('interrupted after the third diagnosis')
    monkeypatch.setattr(selection_navigation, 'checkpoint', crash)
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, answers(calls, MALFORMED['links=42']), binding)
    monkeypatch.setattr(selection_navigation, 'checkpoint', original)
    result = again(memory, inbox, state, answers(calls, MALFORMED['links=42']), binding)
    assert len(calls) == 3 and result['state'] == 'complete' and result['set_aside']


@pytest.mark.parametrize('point', ['before_stage', 'after_canon_commit'])
def test_crashes_around_setting_aside_and_selecting_again_record_each_once(setup, point):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    def crash(at):
        if at == point:
            raise RuntimeError(at)
    bad = MALFORMED['outcome=[]']
    with pytest.raises(RuntimeError):
        again(memory, inbox, state, answers(calls, bad), binding, _fault=crash)
    assert again(memory, inbox, state, answers(calls, bad), binding)['state'] == 'complete' and len(calls) == 3
    entry, = set_aside_entries(state)
    assert entry['selections'] == [1] and entry['state'] == 'retry'
    with pytest.raises(RuntimeError):  # the worker's retry, interrupted at the same point
        again(memory, inbox, state, answers(calls, bad), binding, _fault=crash)
    again(memory, inbox, state, answers(calls, bad), binding)
    entry, = set_aside_entries(state)
    assert entry['selections'] == [1, 2] and entry['state'] == 'set_aside' and len(calls) == 6
    with memory.connect() as con:
        assert con.execute('SELECT count(*) FROM capture_events').fetchone()[0] == 2


def test_the_night_report_says_what_could_not_be_learned(setup, tmp_path):
    import session_harvest
    memory, inbox, state, _, binding, _, _ = setup
    again(memory, inbox, state, answers([], MALFORMED['null']), binding)
    result = dict(being='fixture', planned_at='2026-12-23T03:00:00', mode='live', quota=dict(state='ok'),
                  requests=[], deferred_by_quota=[], skipped=[])
    profile = dict(budget={}, state_dir=str(tmp_path / 'harvest'), capture_worker_state=str(state))
    report = session_harvest.night_report(result, profile)
    assert '## Could not be learned (capture batches set aside)' in report
    assert 'batch 1: ' in report and 'the worker selects it again' in report


# SabioAstra on #159: every refusal of the answer takes one exit; the surroundings retry.

@pytest.mark.parametrize('requests', [42, True, None, 'x', {}])
def test_a_malformed_lookup_is_refused_before_anything_reads_it_history_included(setup, requests):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    bad = answers(calls, lambda s: dict(outcome='lookup', requests=requests))
    for _ in range(3):
        result = again(memory, inbox, state, bad, binding, navigation_steps=1)
    assert result['state'] == 'complete' and result['set_aside'] == 'malformed_answer' and len(calls) == 3


def read_then(memory, final):
    """A proposer that reads the first record completely, then answers `final(sources, cid, uid)`."""
    cid = memory.add_text('episodes', 'Earlier', 'An earlier account of the clamp.')
    uid = memory._read_chapter(cid)['record_uid']
    def build(calls):
        def propose(request, path):
            calls.append(request)
            sources = json.loads(request['messages'][1]['content'])['sources']
            if len(calls) == 1:
                return {'selection': dict(outcome='lookup', requests=[dict(action='read', query='', record_uid=uid,
                                                                             offset=0, expected_revision=1)])}
            return {'selection': final(sources, cid, uid)}
        return propose
    return build


@pytest.mark.parametrize('early', [True, False])
def test_two_adds_naming_one_memory_two_ways_are_identical_evidence(setup, monkeypatch, early):
    memory, inbox, state, _, binding, _, _ = setup
    if not early:  # the writer alone, inside its transaction
        monkeypatch.setattr(selection_navigation, 'identical_evidence', lambda con, record: None)
    def final(s, cid, uid):
        return dict(outcome='applied', reason='Encounter', links=[], records=[
            record(s, key='a', title='One', source_ids=[f'memory:{cid}', s[0]['id']]),
            record(s, key='b', title='Two', source_ids=[f'memory:{uid}', s[0]['id']])])
    calls = []
    propose = read_then(memory, final)(calls)
    for _ in range(6):
        result = again(memory, inbox, state, propose, binding)
        if result['state'] == 'complete':
            break
    assert result['set_aside'] == 'identical_evidence' and chapters(memory) == ['Earlier']
    assert set_aside_entries(state)[0]['reason'] == 'identical_evidence'  # named as such, not a title


def test_a_self_link_that_vanishes_leaves_no_empty_applied(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    final = lambda s, cid, uid: dict(outcome='applied', reason='Link', records=[],
                                     links=[dict(source=cid, target=cid, link_type='related')])
    result = again(memory, inbox, state, read_then(memory, final)(calls), binding)
    assert result['state'] == 'complete' and result['set_aside'] == 'invalid_selection' and len(calls) == 4


def test_a_missing_shelf_cannot_hide_behind_a_merge(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    both = applied(lambda s: record(s, key='a', title='Kept'), lambda s: record(s, key='b', title='Hidden', shelf='nowhere'))
    result = again(memory, inbox, state, answers(calls, both), binding)
    assert result['set_aside'] == 'missing_shelf' and chapters(memory) == []


@pytest.mark.parametrize('tamper', ['inputs', 'inputs and hash'])
def test_a_changed_archive_is_never_selected_again(setup, tamper, monkeypatch):
    monkeypatch.setattr('memory_worker.maintain_index_once', lambda *a, **k: dict(state='idle'))
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    again(memory, inbox, state, answers(calls, MALFORMED['null']), binding)
    path = state / 'batch-1.json'
    job = json.loads(path.read_text())
    job['inputs']['sources'][0]['content'] = 'Substituted text.'
    if tamper == 'inputs and hash':
        job['input_hash'] = capturectl.digest(job['inputs'])
    path.write_text(json.dumps(job))
    good = applied(lambda s: record(s, title='Clamp technique'))
    result = again(memory, inbox, state, answers(calls, good), binding)
    assert result['reason_code'] == 'archived_input_changed' and len(calls) == 3 and chapters(memory) == []
    assert set_aside_entries(state)[0]['state'] == 'refused'
    assert again(memory, inbox, state, answers(calls, good), binding)['state'] == 'idle' and chapters(memory) == []
    status = run(memory, inbox, state, answers(calls, good), binding, organize=lambda: dict(state='idle'))['status']
    assert status['set_aside'] == [dict(sequence=1, state='refused', selections=[1], reason='archived_input_changed')]


def test_status_agrees_after_a_retry_in_the_same_cycle_and_never_shows_the_answer(setup, monkeypatch, tmp_path):
    import session_harvest
    monkeypatch.setattr('memory_worker.maintain_index_once', lambda *a, **k: dict(state='idle'))
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    leaky = lambda s: dict(outcome='applied', reason='x', links=[], records=[dict(record(s), SECRET_FIELD_NAME='x')])
    omit = lambda s: dict(outcome='omitted', reason='Nothing durable', records=[], links=[])
    status = run(memory, inbox, state, answers(calls, leaky, leaky, leaky, omit), binding,
                 organize=lambda: dict(state='idle'), max_steps=8)['status']
    entry, = set_aside_entries(state)
    assert entry['state'] == 'reselected' and entry['outcome'] == 'omitted' and 'admitted_by' not in entry
    assert 'set_aside' not in status and 'SECRET_FIELD_NAME' not in json.dumps(status)
    with memory.connect() as con:
        assert [r[0] for r in con.execute('SELECT state FROM capture_events ORDER BY sequence')] == ['omitted', 'omitted']
    calls.clear()
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, b'')  # nothing new to select
    leak_again = run(memory, inbox, state, answers(calls, leaky), binding, organize=lambda: dict(state='idle'))['status']
    assert 'SECRET_FIELD_NAME' not in json.dumps(leak_again)
    report = session_harvest.night_report(dict(being='f', planned_at='2026-12-23T03:00', mode='live', quota=dict(state='ok'),
                                               requests=[], deferred_by_quota=[], skipped=[]),
                                          dict(budget={}, state_dir=str(tmp_path), capture_worker_state=str(state)))
    assert 'SECRET_FIELD_NAME' not in report


GENERATED_BAD = [None, 0, -1, 2.5, True, '', 'x', [], [None], {}, {'a': [{}]}, 'lookup', 'applied']


def generated_answers(seed):
    """Deterministic random answers: a valid one with up to three fields replaced at random depths."""
    import random
    rng = random.Random(seed)
    def build(s):
        base = rng.choice([
            dict(outcome='applied', reason='E', links=[dict(source='jo', target='b', link_type='r')],
                 records=[record(s), record(s, key='b', title='Second', source_ids=[s[0]['id'], s[0]['id']])]),
            dict(outcome='omitted', reason='Nothing', records=[], links=[]),
            dict(outcome='lookup', requests=[dict(action='search', query='Jo', record_uid='', offset=0, expected_revision=0)])])
        value = copy.deepcopy(base)
        for _ in range(rng.randint(0, 3)):
            target, key = None, None
            node = value
            for _ in range(rng.randint(1, 3)):
                if isinstance(node, dict) and node:
                    target, key = node, rng.choice(sorted(node))
                elif isinstance(node, list) and node:
                    target, key = node, rng.randrange(len(node))
                else:
                    break
                node = target[key]
            if target is None:
                value = rng.choice(GENERATED_BAD)
                break
            target[key] = copy.deepcopy(rng.choice(GENERATED_BAD))
        return value
    return build


@pytest.mark.parametrize('seed', range(60))
def test_any_generated_answer_ends_the_batch_and_the_next_batch_goes_through(setup, seed):
    """Through the whole path to the ledger: the batch ends applied, omitted, deferred or set
    aside, nothing raises, and (unless it validly deferred) the next batch is processed."""
    memory, inbox, state, _, binding, _, raw = setup
    calls = []
    propose = answers(calls, generated_answers(seed))
    for _ in range(12):
        result = again(memory, inbox, state, propose, binding, navigation_steps=2)
        if result['state'] != 'pending':
            break
    assert result['state'] in {'complete', 'deferred'}, result
    if result['state'] == 'deferred':
        return
    assert result['receipt']['state'] in {'applied', 'omitted'} and len(calls) <= 3 * 4
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw + raw.replace(b'June 3', b'June 9'))
    good = answers([], applied(lambda s: record(s, key='n', title='Next lesson', source_ids=[s[-1]['id']])))
    for _ in range(3):  # a set-aside batch is selected again once first
        nxt = again(memory, inbox, state, good, binding)
        if nxt['state'] == 'complete' and nxt['processed_through'] == 2:
            break
    assert nxt['processed_through'] == 2
