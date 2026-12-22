"""The capture worker's titles name the knowledge, and an invalid selection never stops capture."""
# ruff: noqa: F811
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once
from memory_worker import run, observe
import dmk_scope


def record(sources, **fields):
    return dict(dict(key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[sources[0]['id']],
                     kind='experience', why_durable='it shapes the shared story'), **fields)


def selector(calls, *extra, title='Jo'):
    def propose(request, path):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        return {'selection': dict(outcome='applied', reason='Significant encounter', links=[],
                                  records=[record(sources, title=title), *extra]),
                'dispatch': {'model': 'fixture', 'calls': 1}}
    return propose


def chapters(memory):
    with memory.connect() as con:
        return [r[0] for r in con.execute('SELECT title FROM chapters ORDER BY id')]


def test_a_title_that_names_the_knowledge_need_not_be_a_quotation(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    title = 'Clamp technique learned from a peer'  # no such phrase in the source
    result = process_once(memory, inbox, state, selector(calls, title=title), binding, retrieval='lexical')
    assert result['state'] == 'complete' and len(calls) == 1 and 'set_aside' not in result
    assert chapters(memory) == [title]


DERIVED = 'Check access as the user who reads the file'


@pytest.mark.parametrize('title,held,harvested', [('', 'name the knowledge', DERIVED),
    ('Jo\x00', 'control characters', 'Jo'),  # the harvest removes them when it accepts the answer
    ('/srv/a/b.py --flag 0123456789abcdef ~/x/y.json', 'dominated by paths', DERIVED)])
def test_one_title_rule_for_the_worker_the_ledger_and_the_harvest(title, held, harvested):
    import session_harvest
    assert held in dmk_scope.title_hold(title)
    item = dict(kind='lesson', destination='dmk', text='Check access as the user who reads the file.', title=title)
    answer = '<harvest>' + json.dumps(dict(items=[item])) + '</harvest>'
    assert session_harvest.parse_answer(answer)[0]['title'] == harvested
    scope = dict(kind='lesson', why_durable='it changes how every daimon checks files')
    record = dict(operation='add', scope=scope, raw='Check access.', raw_origin=dmk_scope.SOURCE_EXCERPT)
    assert held in dmk_scope.admit_record(dict(record, title=title))
    assert dmk_scope.admit_record(dict(record, title=DERIVED)) is None


def test_records_still_invalid_after_the_corrections_are_set_aside_and_capture_goes_on(setup):
    memory, inbox, state, _, binding, _, raw = setup
    calls = []
    ghost = dict(key='ghost', operation='add', shelf='episodes', title='Unsupported', source_ids=['nowhere'],
                 kind='experience', why_durable='invented')
    first = process_once(memory, inbox, state, selector(calls, ghost), binding, retrieval='lexical')
    assert first['state'] == 'complete' and len(calls) == 3  # two corrections, then no halt
    assert first['set_aside']['batch'] == 1 and len(first['set_aside']['reasons']) == 1
    assert 'new source' in first['set_aside']['reasons'][0]
    assert chapters(memory) == ['Jo'] and first['receipt']['state'] == 'applied'
    job = json.loads((state / 'batch-1.json').read_text())
    kept = job['proposal']['set_aside']
    assert [r['record']['key'] for r in kept['records']] == ['ghost'] and kept['original']['records'][1] == ghost
    assert sum('feedback' in step for step in job['navigation']['steps']) == 3  # evidence of each try
    # The cursor moved on: the next batch needs no person.
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw + raw.replace(b'June 3', b'June 4'))
    second = process_once(memory, inbox, state, selector([], title='Jo again'), binding, retrieval='lexical')
    assert second['state'] == 'complete' and second['processed_through'] == 2


def test_nothing_valid_omits_the_batch_with_its_records_kept(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    def invalid(request, directory):
        calls.append(request)
        return {'selection': {'outcome': 'applied', 'reason': 'Invalid shape', 'records': [{}], 'links': []}}
    result = process_once(memory, inbox, state, invalid, binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted' and len(calls) == 3
    assert result['processed_through'] == 1 and len(result['set_aside']['reasons']) == 1
    kept = json.loads((state / 'batch-1.json').read_text())['proposal']['set_aside']['records']
    assert kept[0]['selection']['records'] == [{}] and 'wrong type' in kept[0]['reason']
    assert process_once(memory, inbox, state, invalid, binding, retrieval='lexical')['state'] == 'idle'
    assert len(calls) == 3 and chapters(memory) == []


def test_a_colliding_add_is_set_aside_never_renamed(setup):
    memory, inbox, state, _, binding, _, _ = setup
    memory.add_text('episodes', 'Jo', 'An earlier account of Jo.')
    calls = []
    result = process_once(memory, inbox, state, selector(calls), binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted'
    assert 'collided' in result['set_aside']['reasons'][0] and chapters(memory) == ['Jo']


def test_the_worker_status_shows_what_was_set_aside(setup, monkeypatch):
    import memory_worker
    monkeypatch.setattr(memory_worker, 'maintain_index_once', lambda *a, **k: dict(state='idle'))
    memory, inbox, state, _, binding, _, _ = setup
    ghost = dict(key='ghost', operation='add', shelf='episodes', title='Unsupported', source_ids=['nowhere'],
                 kind='experience', why_durable='invented')
    result = run(memory, inbox, state, selector([], ghost), binding, organize=lambda: dict(state='idle'), max_steps=6)
    aside = result['status']['set_aside']
    assert aside['count'] == 1 and aside['receipts'][0]['batch'] == 1 and aside['receipts'][0]['phase'] == 'capture'
    assert result['status']['phases']['capture']['state'] == 'idle'
    assert observe(state)['set_aside'] == aside


def sequence(calls, *selections):
    """A proposer answering each call with the next selection built from the supplied sources."""
    def propose(request, path):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        return {'selection': selections[min(len(calls), len(selections)) - 1](sources),
                'dispatch': {'model': 'fixture', 'calls': 1}}
    return propose


@pytest.mark.parametrize('outcome', ['omitted', 'deferred'])
def test_only_an_applied_decision_has_records_rescued(setup, outcome):
    """SabioAstra #157: an invalid omitted or deferred selection never becomes applied."""
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    propose = sequence(calls, lambda s: dict(outcome=outcome, reason='Not now', records=[record(s)], links=[]))
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert len(calls) == 3 and chapters(memory) == []
    job = json.loads((state / 'batch-1.json').read_text())
    assert job['proposal']['selection'] == dict(outcome=outcome, reason='Not now', records=[], links=[])
    assert job['proposal']['set_aside']['records'][0]['selection']['records'][0]['key'] == 'jo'
    if outcome == 'omitted':
        assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted'
    else:
        assert result['state'] == 'deferred' and not (state / 'index.json').exists()


def test_a_deferral_without_arrays_stays_a_deferral(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    propose = sequence(calls, lambda s: dict(outcome='deferred', reason='Evidence is missing'))
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    # Absent arrays of a non-applied selection are read as empty: a deferral, at once.
    assert result['state'] == 'deferred' and result['reason'] == 'Evidence is missing' and len(calls) == 1
    assert not (state / 'index.json').exists()


@pytest.mark.parametrize('rename', [dict(title='Jo invented the telescope'),
                                    dict(title='Jo invented the telescope', key='telescope')])
def test_a_renamed_collision_is_not_accepted_without_reconciling(setup, rename):
    """SabioAstra #157: after a collision with "Jo", the same proposal renamed is still the same
    collision (bound by key or source_ids, not wording); it is set aside, never added."""
    memory, inbox, state, _, binding, _, _ = setup
    memory.add_text('episodes', 'Jo', 'Jo previously discussed clamps.')
    calls = []
    propose = sequence(calls, lambda s: dict(outcome='applied', reason='Encounter', records=[record(s)], links=[]),
                       lambda s: dict(outcome='applied', reason='Encounter', records=[record(s, **rename)], links=[]))
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted' and len(calls) == 3
    assert chapters(memory) == ['Jo']
    assert 'collided' in result['set_aside']['reasons'][0]


def test_a_malformed_selection_is_set_aside_whole_and_capture_goes_on(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    propose = sequence(calls, lambda s: dict(outcome='applied', reason='Encounter', records=[record(s)], links=42))
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted' and len(calls) == 3
    kept = json.loads((state / 'batch-1.json').read_text())['proposal']['set_aside']['records']
    assert kept[0]['selection']['links'] == 42 and kept[0]['reason']
    assert process_once(memory, inbox, state, propose, binding, retrieval='lexical')['state'] == 'idle'
    assert len(calls) == 3


def test_an_invalid_link_is_set_aside_with_its_own_reason(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    link = dict(source='jo', target='ghost', link_type='related')
    propose = sequence(calls, lambda s: dict(outcome='applied', reason='Encounter', records=[record(s)], links=[link]))
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['receipt']['state'] == 'applied' and chapters(memory) == ['Jo'] and len(calls) == 3
    kept = json.loads((state / 'batch-1.json').read_text())['proposal']['set_aside']['records']
    assert kept == [dict(link=link, reason=kept[0]['reason'])] and 'link' in kept[0]['reason']


def test_a_crash_after_the_third_diagnosis_makes_no_fourth_call(setup, monkeypatch):
    import selection_navigation
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    propose = sequence(calls, lambda s: dict(outcome='applied', reason='Shape', records=[{}], links=[]))
    original = selection_navigation.checkpoint

    def crash(path, job):
        original(path, job)
        if sum('feedback' in step for step in job.get('navigation', {}).get('steps', [])) == 3:
            raise RuntimeError('interrupted after the third diagnosis')

    monkeypatch.setattr(selection_navigation, 'checkpoint', crash)
    with pytest.raises(RuntimeError):
        process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    monkeypatch.setattr(selection_navigation, 'checkpoint', original)
    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert len(calls) == 3 and result['state'] == 'complete' and result['set_aside']['reasons']
