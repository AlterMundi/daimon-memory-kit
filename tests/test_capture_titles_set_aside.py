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
    assert json.loads((state / 'batch-1.json').read_text())['proposal']['set_aside']['records'][0]['record'] == {}
    assert process_once(memory, inbox, state, invalid, binding, retrieval='lexical')['state'] == 'idle'
    assert len(calls) == 3 and chapters(memory) == []


def test_a_colliding_add_is_set_aside_never_renamed(setup):
    memory, inbox, state, _, binding, _, _ = setup
    memory.add_text('episodes', 'Jo', 'An earlier account of Jo.')
    calls = []
    result = process_once(memory, inbox, state, selector(calls), binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['receipt']['state'] == 'omitted'
    assert 'already exists' in result['set_aside']['reasons'][0] and chapters(memory) == ['Jo']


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
