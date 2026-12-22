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
    assert result['state'] == 'complete' and 'shelf' in result['set_aside'] and len(calls) == 3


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
    assert f'current record {existing}' in result['set_aside'] and 'revise' in result['set_aside']
    assert chapters(memory) == ['Jo']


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
    assert result['state'] == 'pending' and chapters(memory) == ['Jo']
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
    assert entry['state'] == 'reselected' and entry['admitted_by'] == 3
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
