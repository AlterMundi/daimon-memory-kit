"""Any model answer, however malformed, moves the capture cursor with a reason kept and no extra
model call; a recorded collision is resolved only by the one rule (SabioAstra #157, round 2)."""
# ruff: noqa: F811
import copy
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once

BAD = [None, 7, 2.5, True, 'x', [], {}, [[{}]], {'a': {'b': [None]}}]


def valid(sources):
    return dict(outcome='applied', reason='Encounter', links=[dict(source='jo', target='jo2', link_type='related')],
                records=[dict(key=key, operation='add', shelf='episodes', title=title, source_ids=[sources[0]['id']],
                              kind='experience', why_durable='it shapes the shared story')
                         for key, title in (('jo', 'Clamp technique'), ('jo2', 'A second account'))])


def lookup(sources):
    return dict(outcome='lookup', requests=[dict(action='search', query='Jo', record_uid='', offset=0,
                                                 expected_revision=0)])


PATHS = ([(valid, ()), (lookup, ())]
         + [(valid, (field,)) for field in ('outcome', 'reason', 'records', 'links')]
         + [(valid, ('records', 0))] + [(valid, ('links', 0))]
         + [(valid, ('records', 0, field)) for field in ('key', 'operation', 'title', 'shelf', 'source_ids',
            'kind', 'why_durable', 'chapter_id', 'expected_revision', 'engram_type', 'corrects')]
         + [(valid, ('records', 0, 'source_ids', 0))]
         + [(valid, ('links', 0, field)) for field in ('source', 'target', 'link_type', 'weight', 'note')]
         + [(lookup, ('requests',)), (lookup, ('requests', 0))]
         + [(lookup, ('requests', 0, field)) for field in ('action', 'query', 'record_uid', 'offset',
                                                           'expected_revision')])


def mutate(value, path, bad):
    if not path:
        return copy.deepcopy(bad)
    value = copy.deepcopy(value)
    target = value
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = copy.deepcopy(bad)
    return value


@pytest.mark.parametrize('build,path', PATHS, ids=lambda p: '.'.join(map(str, p)) if isinstance(p, tuple) else p.__name__)
@pytest.mark.parametrize('bad', BAD, ids=repr)
def test_any_malformed_answer_moves_the_cursor_with_a_reason_and_no_extra_call(setup, build, path, bad):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []

    def propose(request, directory):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        return {'selection': mutate(build(sources), path, bad), 'dispatch': {'model': 'fixture', 'calls': 1}}

    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    for _ in range(3):  # a lookup that stays valid navigates; nothing ever raises
        if result['state'] != 'pending':
            break
        result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['state'] == 'complete' and result['processed_through'] == 1
    job = json.loads((state / 'batch-1.json').read_text())
    if job['proposal'].get('set_aside'):
        assert all(isinstance(r['reason'], str) and r['reason'] for r in job['proposal']['set_aside']['records'])
        assert job['proposal']['set_aside']['records'] and len(calls) <= 3 + 32
    else:  # the mutation left a valid selection: applied at the first answer
        assert len(calls) == 1
    used = len(calls)
    assert process_once(memory, inbox, state, propose, binding, retrieval='lexical')['state'] == 'idle'
    assert len(calls) == used


@pytest.mark.parametrize('bad', [None, [], 7, 'x'])
def test_a_malformed_answer_in_the_history_never_stops_navigation(setup, bad):
    """A JSON null or [] retained as a step's selection is read through the same entry check."""
    memory, inbox, state, _, binding, _, _ = setup
    calls = []

    def propose(request, directory):
        calls.append(request)
        return {'selection': bad}

    result = process_once(memory, inbox, state, propose, binding, navigation_steps=1, retrieval='lexical')
    while result['state'] == 'pending':
        result = process_once(memory, inbox, state, propose, binding, navigation_steps=1, retrieval='lexical')
    assert result['state'] == 'complete' and len(calls) == 3
    assert json.loads((state / 'batch-1.json').read_text())['proposal']['set_aside']['records'][0]['reason']


def two_sources(setup):
    memory, inbox, state, _, binding, _, _ = setup
    line = lambda text: json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                                    'content': [{'type': 'input_text', 'text': text}]}}) + '\n'
    inbox.observe('session-a', {'hook_event_name': 'Stop'},
                  (line('Jo taught a clamp technique on June 3.') + line('Jo also showed a vise.')).encode())


def add(sources, key='jo', title='Jo', refs=(0,)):
    return dict(key=key, operation='add', shelf='episodes', title=title,
                source_ids=[sources[i]['id'] for i in refs], kind='experience', why_durable='it shapes the story')


def update(sources, cid, key='jo', refs=(0,)):
    return dict(key=key, operation='update', chapter_id=cid, expected_revision=1, title='Jo',
                source_ids=[sources[i]['id'] for i in refs], kind='experience', why_durable='it shapes the story',
                corrects='adds the clamp technique')


CASES = {
    'same key, new title': (lambda s, c: add(s, title='Jo invented the telescope', refs=(0, 1)), 'set_aside'),
    'new key, same sources': (lambda s, c: add(s, key='scope', title='Telescope', refs=(0, 1)), 'set_aside'),
    'new key, repeated sources': (lambda s, c: add(s, key='scope', title='Telescope', refs=(0, 1, 0)), 'set_aside'),
    'new key, reordered sources': (lambda s, c: add(s, key='scope', title='Telescope', refs=(1, 0)), 'set_aside'),
    'update of the right record': (lambda s, c: update(s, c['Jo'], refs=(0, 1)), 'applied'),
    'update of another record, same key': (lambda s, c: update(s, c['Other'], refs=(0, 1)), 'set_aside'),
    'update of another record, same sources': (lambda s, c: update(s, c['Other'], key='o', refs=(0, 1)), 'set_aside'),
    'omission': (None, 'omitted'),
}


@pytest.mark.parametrize('case', CASES)
def test_one_rule_decides_whether_a_collision_is_resolved(setup, case):
    memory, inbox, state, _, binding, _, _ = setup
    two_sources(setup)
    ids = {title: memory.add_text('episodes', title, f'{title} was mentioned before.') for title in ('Jo', 'Other')}
    uids = {t: memory._read_chapter(c)['record_uid'] for t, c in ids.items()}
    build, expected = CASES[case]
    calls = []

    def propose(request, directory):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        if len(calls) == 1:  # collides with "Jo"
            return {'selection': dict(outcome='applied', reason='Encounter', links=[], records=[add(s := sources, refs=(0, 1))])}
        if build is None:
            return {'selection': dict(outcome='omitted', reason='Already remembered', records=[], links=[])}
        if len(calls) == 2:  # read both originals completely before any update
            return {'selection': dict(outcome='lookup', requests=[
                dict(action='read', query='', record_uid=uids[t], offset=0, expected_revision=1) for t in uids])}
        return {'selection': dict(outcome='applied', reason='Encounter', links=[], records=[build(sources, ids)])}

    result = process_once(memory, inbox, state, propose, binding, limit=2, retrieval='lexical')
    assert result['state'] == 'complete'
    revisions = {t: memory._read_chapter(c)['revision'] for t, c in ids.items()}
    with memory.connect() as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 2  # never a duplicate
    if expected == 'applied':
        assert result['receipt']['state'] == 'applied' and revisions == {'Jo': 2, 'Other': 1}
    elif expected == 'omitted':
        assert result['receipt']['state'] == 'omitted' and 'set_aside' not in result
    else:
        assert revisions == {'Jo': 1, 'Other': 1} and result['receipt']['state'] == 'omitted'
        assert 'collided' in result['set_aside']['reasons'][0]


@pytest.mark.parametrize('proposal', [None, [], 7, 'x', {}, {'dispatch': {}}])
def test_a_proposal_that_is_not_an_object_is_set_aside(setup, proposal):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []

    def propose(request, directory):
        calls.append(request)
        return copy.deepcopy(proposal)

    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['state'] == 'complete' and len(calls) == 3 and result['set_aside']['reasons'][0]


def test_applied_with_nothing_selected_ends_omitted_with_a_reason(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []

    def propose(request, directory):
        calls.append(request)
        return {'selection': dict(outcome='applied', reason='Encounter', records=[], links=[])}

    result = process_once(memory, inbox, state, propose, binding, retrieval='lexical')
    assert result['receipt']['state'] == 'omitted' and len(calls) == 3
    assert result['set_aside']['reasons'] == ['only applied outcomes may contain records or links; '
                                              'applied needs selected work']
