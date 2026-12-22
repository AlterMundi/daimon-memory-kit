"""Capture titles name the knowledge under one rule for every writer; the writer decides
identity on the evidence in its final form. The halt after exhausted corrections is unchanged."""
# ruff: noqa: F811
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once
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


def applied(*records):
    return lambda s: dict(outcome='applied', reason='Encounter', records=[r(s) for r in records], links=[])


def chapters(memory):
    with memory.connect() as con:
        return [r[0] for r in con.execute('SELECT title FROM chapters ORDER BY id')]


def again(memory, inbox, state, propose, binding):
    return process_once(memory, inbox, state, propose, binding, retrieval='lexical')


def last_feedback(state):
    return json.loads((state / 'batch-1.json').read_text())['navigation']['steps'][-1]['feedback']['selection_error']


# The title rule.

def test_todays_case_a_good_title_that_is_not_a_quotation_is_admitted_and_capture_goes_on(setup):
    memory, inbox, state, _, binding, _, raw = setup
    calls = []
    title = 'Verify file access as the user who consumes it'  # no such phrase in the source
    first = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, title=title))), binding)
    assert first['state'] == 'complete' and first['receipt']['state'] == 'applied' and len(calls) == 1
    inbox.observe('session-a', {'hook_event_name': 'Stop'}, raw + raw.replace(b'June 3', b'June 4'))
    second = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, key='b', title='A later lesson',
                                                                                  source_ids=[s[-1]['id']]))), binding)
    assert second['state'] == 'complete' and second['processed_through'] == 2
    assert chapters(memory) == [title, 'A later lesson']


DERIVED = 'Check access as the user who reads the file'
TECHNICAL = '/srv/a/b.py --flag 0123456789abcdef ~/x/y.json'


@pytest.mark.parametrize('title,held,harvested', [('', 'name the knowledge', DERIVED),
    ('Jo\x00', 'control characters', 'Jo'),  # the harvest removes them when it accepts the answer
    (TECHNICAL, 'dominated by paths', DERIVED)])
def test_one_title_rule_for_the_worker_the_ledger_and_the_harvest(title, held, harvested):
    import session_harvest
    from repair_selection_titles import invalid_titles
    assert held in dmk_scope.title_hold(title)
    item = dict(kind='lesson', destination='dmk', text='Check access as the user who reads the file.', title=title)
    assert session_harvest.parse_answer('<harvest>' + json.dumps(dict(items=[item])) + '</harvest>')[0]['title'] == harvested
    scope = dict(kind='lesson', why_durable='it changes how every daimon checks files')
    written = dict(operation='add', scope=scope, raw='Check access.', raw_origin=dmk_scope.SOURCE_EXCERPT)
    assert held in dmk_scope.admit_record(dict(written, title=title))
    assert dmk_scope.admit_record(dict(written, title=DERIVED)) is None
    assert invalid_titles(dict(records=[dict(title=DERIVED), dict(title=title)])) == [1]


def test_a_refused_title_is_corrected_then_admitted(setup):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    result = again(memory, inbox, state, answers(calls, applied(lambda s: record(s, title=TECHNICAL)),
                                                 applied(lambda s: record(s, title=DERIVED))), binding)
    assert result['state'] == 'complete' and len(calls) == 2 and chapters(memory) == [DERIVED]
    assert 'records[0].title' in calls[1]['messages'][-1]['content']


@pytest.mark.parametrize('hidden', [False, True])
def test_an_add_to_a_missing_shelf_is_a_correction_not_a_crash(setup, hidden):
    memory, inbox, state, _, binding, _, _ = setup
    calls = []
    bad = (applied(lambda s: record(s, key='a', title='Kept'), lambda s: record(s, key='b', title='Hidden', shelf='nowhere'))
           if hidden else applied(lambda s: record(s, shelf='nowhere')))
    result = again(memory, inbox, state, answers(calls, bad), binding)
    assert result['state'] == 'pending' and len(calls) == 3 and chapters(memory) == []
    assert 'shelf that does not exist' in last_feedback(state)


# Identity: the writer, on the evidence in its final form.

def final_raw(memory, inbox, state, binding):
    """The evidence the writer would store for the first source block, as the selection builds it."""
    again(memory, inbox, state, answers([], lambda s: dict(outcome='deferred', reason='probe', records=[], links=[])),
          binding)
    job = json.loads((state / 'batch-1.json').read_text())
    sources = selection_navigation.effective_sources(job)
    decision = portable_capture.selected_decision(
        dict(outcome='applied', reason='x', links=[], records=[record(sources)]),
        sources, [], reuse_source_envelopes=True)
    (state / 'batch-1.json').unlink()
    return decision['records'][0]['raw']


@pytest.mark.parametrize('variant', ['renamed', 'new key', 'repeated source'])
def test_an_add_with_the_evidence_of_a_current_record_is_refused_naming_it(setup, variant):
    """SabioAstra: a renamed collision, a new key, and [A] against [A,A] are one evidence."""
    memory, inbox, state, _, binding, _, _ = setup
    existing = memory.add_text('episodes', 'Jo', final_raw(memory, inbox, state, binding))
    change = dict(title='Jo invented the telescope') if variant == 'renamed' else dict(key='scope', title='Telescope')
    def build(s):
        extra = dict(change, source_ids=[s[0]['id'], s[0]['id']]) if variant == 'repeated source' else change
        return dict(outcome='applied', reason='Encounter', links=[], records=[record(s, **extra)])
    calls = []
    result = again(memory, inbox, state, answers(calls, build), binding)
    assert result['state'] == 'pending' and len(calls) == 3 and chapters(memory) == ['Jo']
    assert f'current record {existing}' in last_feedback(state)


def test_two_names_of_the_same_memory_give_the_same_evidence():
    """memory:<id> and memory:<UID> of one original are one evidence."""
    canon = [dict(id=1, record_uid='u-1', revision=1, raw='Jo taught a clamp technique.')]
    sources = [dict(id='s', content='Jo again.', channel='human_message', received_at='t', originating_body='b')]
    def raw(ref):
        value = dict(records=[dict(key='k', operation='add', title='T', source_ids=[ref, 's'])])
        return source_selection.source_decision(value, sources, canon)['records'][0]['raw']
    assert raw('memory:1') == raw('memory:u-1')


def test_the_writer_alone_refuses_identical_evidence(setup, monkeypatch):
    """With the selection's early check removed, the writer still refuses inside its transaction;
    nothing is written twice and the batch is not acknowledged."""
    memory, inbox, state, _, binding, _, _ = setup
    raw = final_raw(memory, inbox, state, binding)
    memory.add_text('episodes', 'Jo', raw)
    monkeypatch.setattr(selection_navigation, 'identical_evidence', lambda con, record: None)
    result = again(memory, inbox, state, answers([], applied(lambda s: record(s, key='scope', title='Telescope'))),
                   binding)
    assert result['state'] != 'complete' and chapters(memory) == ['Jo']
    with memory.connect() as con:
        assert capturectl.identical_evidence(con, dict(operation='add', raw=raw))
        assert con.execute("SELECT reason FROM capture_events WHERE state='failed'").fetchone()[0] \
            == 'CanonicalEvidenceConflict'


def test_an_update_that_would_copy_another_records_evidence_is_refused(setup):
    """An update may not make one record the copy of another; updating a record to its own evidence is fine."""
    memory, *_ = setup
    jo = memory.add_text('episodes', 'Jo', 'Jo taught a clamp technique.')
    other = memory.add_text('episodes', 'Other', 'Something else.')
    with memory.connect() as con:
        assert capturectl.identical_evidence(con, dict(operation='update', chapter_id=other,
                                                       raw='Jo taught a clamp technique.'))['id'] == jo
        assert capturectl.identical_evidence(con, dict(operation='update', chapter_id=jo,
                                                       raw='Jo taught a clamp technique.')) is None



# One name per read original, and a supported exit for a refusal inside the writer.

def read_then(memory, final):
    """A proposer that reads one earlier record completely, then answers `final(sources, cid, uid)`."""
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


def test_two_adds_naming_one_memory_two_ways_are_one_record(setup):
    """SabioAstra on #160: distinct titles, the same new source and the same memory, once as
    memory:<id> and once as memory:<UID>. Both names resolve to one before records merge."""
    memory, inbox, state, _, binding, _, _ = setup
    def final(s, cid, uid):
        return dict(outcome='applied', reason='Encounter', links=[], records=[
            record(s, key='a', title='One name', source_ids=[f'memory:{cid}', s[0]['id']]),
            record(s, key='b', title='Another name', source_ids=[f'memory:{uid}', s[0]['id']])])
    calls = []
    result = again(memory, inbox, state, read_then(memory, final)(calls), binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'applied'
    assert result['processed_through'] > 0 and len(calls) == 2
    assert chapters(memory) == ['Earlier', 'One name']


def test_identical_evidence_refused_inside_the_writer_has_a_supported_exit(setup, monkeypatch):
    """With every check before the writer bypassed, the writer refuses each attempt; after its two
    reconciliations the batch stops, and reconcile_failed_title reopens it whatever the titles."""
    import portable_producer
    memory, inbox, state, _, binding, _, _ = setup
    memory.add_text('episodes', 'Jo', final_raw(memory, inbox, state, binding))
    monkeypatch.setattr(selection_navigation, 'identical_evidence', lambda con, record: None)
    titles = iter(f'Telescope {n}' for n in range(10))
    propose = answers([], lambda s: dict(outcome='applied', reason='Encounter', links=[],
                                         records=[record(s, key='scope', title=next(titles))]))
    for _ in range(6):
        try:
            assert again(memory, inbox, state, propose, binding)['state'] == 'pending'
        except ValueError as error:
            assert 'reconcile_failed_title' in str(error)
            break
    else:
        pytest.fail('the writer refusal was expected to stop the batch')
    with memory.connect() as con:
        assert con.execute('SELECT reason FROM capture_events').fetchone()[0] == 'CanonicalEvidenceConflict'
    receipt = portable_producer.reconcile_failed_title(memory, inbox, state)
    assert receipt['state'] == 'reconciliation_prepared' and not receipt['cursor_advanced']
    def omit(request, path):
        assert json.loads(request['messages'][1]['content'])['title_conflicts']
        return {'selection': dict(outcome='omitted', reason='Already retained.', records=[], links=[])}
    result = again(memory, inbox, state, omit, binding)
    assert result['state'] == 'complete' and result['processed_through'] > 0
    assert chapters(memory) == ['Jo']
