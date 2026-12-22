"""DMK's scope governs every path that writes DMK by itself (scripts/dmk_scope.py).

One scope text: the harvest questionnaire, the worker's capture proposer, the worker's organization
and the sleep triage all state dmk_scope.SCOPE, never a copy. One admission check: the harvest's
`route` and the capture ledger (every automatic write: capture, organization, consolidation, sleep
review, projection) hold with dmk_scope. A record outside the scope is reported, never written."""
import json

import pytest

import account_reconciliation
import dmk_scope
import portable_capture
import session_harvest
import sleep_triage
from tests.test_durable_memory_foundation import SCRIPTS, load, mc  # noqa: F401 - fixture

IN = dict(kind='experience', why_durable='it shapes the shared story')
CORRECTS = dict(IN, corrects='the earlier account said it succeeded')


def test_every_writer_states_the_one_scope_text():
    assert dmk_scope.SCOPE in session_harvest.QUESTIONNAIRE
    assert dmk_scope.SCOPE in portable_capture.BLOCK_POLICY
    assert dmk_scope.SCOPE in account_reconciliation.GENERATE
    assert dmk_scope.SCOPE in sleep_triage.ROUTES['memory']


def test_there_is_one_admission_check_and_no_second_copy():
    assert session_harvest.TECHNICAL is dmk_scope.TECHNICAL
    assert session_harvest.technical_words is dmk_scope.technical_words
    assert session_harvest.DMK_KINDS is dmk_scope.DMK_KINDS
    item = dict(IN, kind='lesson', text='Restart with `systemctl --user restart relay` after /srv/x/y.db')
    assert session_harvest.dmk_scope_hold(item) == dmk_scope.hold(item)
    for path in SCRIPTS.glob('*.py'):
        if path.name != 'dmk_scope.py':
            text = path.read_text()
            assert 'TECHNICAL = re.compile(' not in text and "DMK_KINDS = ('milestone'" not in text, path.name


def test_the_worker_proposer_must_declare_kind_and_why_durable():
    record = portable_capture.block_schema()['properties']['records']['items']
    assert {'kind', 'why_durable'} <= set(record['required'])
    assert record['properties']['kind']['enum'] == list(dmk_scope.KINDS)
    assert set(account_reconciliation.ACCOUNT_SCHEMA['required']) == {'claims', 'scope'}


def ledger_for(mc, name, content='Mara proposed a replay queue.'):
    capture = load(name, SCRIPTS / 'capturectl.py')
    ledger = capture.CaptureLedger(mc)
    event = dict(stream_id='fixture:' + name, sequence=1, event_id=name, source_version='1',
                 content=content, metadata={'mode': 'reported'})
    return ledger, ledger.stage(event)['event_key']


def titles(mc):
    with mc.connect() as con:
        return sorted(r[0] for r in con.execute('SELECT title FROM chapters'))


def test_a_project_record_is_reported_never_written_and_its_links_are_not_made(mc):
    ledger, key = ledger_for(mc, 'scope_project')
    decision = dict(outcome='applied', reason='Batch', selection_version='fixture:v1', records=[
        dict(key='kept', operation='add', shelf='episodes', title='Mara proposed a queue', raw='Mara proposed.',
             scope=IN),
        dict(key='indexing', operation='add', shelf='episodes', title='CompAII ya terminó la indexación',
             raw='Indexing finished.', scope=dict(kind='project', why_durable='status')),
        dict(key='undeclared', operation='add', shelf='episodes', title='No declaration', raw='Something.')],
        links=[dict(source='kept', target='indexing', link_type='concerns')])
    receipt = ledger.assess(key, decision)
    assert titles(mc) == ['Mara proposed a queue']
    held = {h['key']: h for h in receipt['held']}
    assert set(held) == {'indexing', 'undeclared'} and 'project-specific' in held['indexing']['reason']
    assert 'no DMK scope declared' in held['undeclared']['reason']
    assert receipt['records']['kept']['scope'] == IN and receipt['state'] == 'applied'
    assert ledger.assess(key, decision) == receipt  # an identical replay: the same receipt, nothing more


def test_a_decision_entirely_outside_the_scope_is_omitted_and_reported(mc):
    ledger, key = ledger_for(mc, 'scope_all_held')
    decision = dict(outcome='applied', reason='Batch', selection_version='fixture:v1', records=[
        dict(key='cmd', operation='add', shelf='library', title='Run scripts/repair.py --force on /srv/a/b.db',
             raw='Ran it.', scope=dict(kind='lesson', why_durable='useful'))], links=[])
    receipt = ledger.assess(key, decision)
    assert titles(mc) == [] and receipt['state'] == 'omitted'
    assert receipt['held'][0]['reason'].startswith('title is dominated by paths')


def test_an_update_is_judged_as_the_record_it_leaves_and_says_what_it_corrects(mc):
    cid = mc.add_text('episodes', 'Jo delivered the invitation', 'Jo delivered the invitation.')
    for name, scope, written in (('scope_update_project', dict(kind='project', why_durable='x', corrects='y'), False),
                                 ('scope_update_silent', IN, False),
                                 ('scope_update_correction', CORRECTS, True)):
        ledger, key = ledger_for(mc, name, 'Jo later said the invitation failed.')
        revision = mc._read_chapter(cid)['revision']
        receipt = ledger.assess(key, dict(outcome='applied', reason='Correction', selection_version='fixture:v1',
            records=[dict(key='jo', operation='update', chapter_id=cid, expected_revision=revision,
                          raw='Jo later said the invitation failed.', title='Jo delivered the invitation',
                          scope=scope)], links=[]))
        assert (mc._read_chapter(cid)['revision'] == revision + 1) is written, name
        if not written:
            assert receipt['state'] == 'omitted' and receipt['held'][0]['chapter_id'] == cid
    assert 'failed' in mc._read_chapter(cid)['raw']


@pytest.mark.parametrize('already_in', ['see /srv/app/plan.md and PR #142', '00000000-0000-0000-0000-000000000000'])
def test_the_ledger_applies_the_same_already_in_rule_as_the_harvest(mc, already_in):
    ledger, key = ledger_for(mc, 'scope_already_in_' + str(len(already_in)))
    receipt = ledger.assess(key, dict(outcome='applied', reason='Batch', selection_version='fixture:v1', records=[
        dict(key='a', operation='add', shelf='episodes', title='Mara proposed a queue', raw='Mara proposed.',
             scope=dict(IN, already_in=already_in))], links=[]))
    assert titles(mc) == [] and 'already_in' in receipt['held'][0]['reason']


def test_the_worker_proposer_declaration_reaches_the_ledger_as_scope():
    sources = [dict(id='s1', status='new', content='Ada brought the lamp to the workshop.', channel='human_message',
                    received_at='2026-12-01', originating_body='fixture:body')]
    decision = portable_capture.selected_decision(dict(outcome='applied', reason='Encounter', links=[], records=[
        dict(key='lamp', operation='add', shelf='episodes', title='Ada brought the lamp', source_ids=['s1'],
             kind='experience', why_durable='a place and a person that matter')]), sources, [])
    [record] = decision['records']
    assert record['scope'] == dict(kind='experience', why_durable='a place and a person that matter')
    assert dmk_scope.admit_record(record) is None
    assert json.dumps(record).count('why_durable') == 1  # moved into scope, not duplicated


def test_a_held_capture_input_is_never_proposed_again(tmp_path, monkeypatch):
    """The worker's batch whose only record is held completes: its cursor moves on, so the same
    input is never offered to the proposer again, and the hold is reported once."""
    from tests.test_portable_producer import setup as producer_setup
    from portable_producer import process_once
    memory, inbox, state, _, binding, _, _ = producer_setup.__wrapped__(tmp_path, monkeypatch)
    calls = []

    def propose(request, path):
        calls.append(request)
        sources = json.loads(request['messages'][1]['content'])['sources']
        return {'selection': dict(outcome='applied', reason='Status', links=[], records=[
            dict(key='jo', operation='add', shelf='episodes', title='Jo', source_ids=[sources[0]['id']],
                 kind='project', why_durable='status')]), 'dispatch': {'model': 'fixture', 'calls': 1}}
    first = process_once(memory, inbox, state, propose, binding)
    assert first['state'] == 'complete' and first['held_from_dmk'] == 1 and first['receipt']['state'] == 'omitted'
    assert process_once(memory, inbox, state, propose, binding)['state'] == 'idle'
    assert len(calls) == 1
    with memory.connect() as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0] == 0


def test_a_target_held_again_is_not_rewritten_and_is_reported_once(mc, monkeypatch):
    """Batch 138-140 shape: later batches keep proposing to retitle the same record. Each is held,
    the record keeps its revision and title, and the hold is reported once per target revision and
    scope text."""
    cid = mc.add_text('episodes', 'CompAII ya terminó la indexación', 'Indexing finished.')
    receipts = []

    def propose_retitle(name, title):
        ledger, key = ledger_for(mc, name, 'More repair detail.')
        receipts.append(ledger.assess(key, dict(outcome='applied', reason='Retitle', selection_version='fixture:v1',
            records=[dict(key='r', operation='update', chapter_id=cid, expected_revision=1, title=title,
                          raw='More repair detail.', scope=dict(kind='project', why_durable='x', corrects='y'))],
            links=[])))
    for n, title in enumerate(['Recover halted recognition titles', 'La reparación cambió sólo el título',
                               'original navigation/input preserved']):
        propose_retitle(f'scope_retitle_{n}', title)
    row = mc._read_chapter(cid)
    assert (row['revision'], row['title']) == (1, 'CompAII ya terminó la indexación')
    assert [bool(r['held'][0].get('reported_before')) for r in receipts] == [False, True, True]
    monkeypatch.setattr(dmk_scope, 'SCOPE', dmk_scope.SCOPE + '\nA changed scope.')
    propose_retitle('scope_retitle_new_scope', 'Another title')
    assert 'reported_before' not in receipts[-1]['held'][0]  # judged anew under the changed text


def graph(mc):
    with mc.connect() as con:
        return sorted(tuple(r) for r in con.execute(
            'SELECT src_chapter_id,dst_chapter_id,link_type,weight,note,created_at FROM chapter_links'))


def test_a_held_update_leaves_the_support_graph_identical(mc):
    """SabioAstra #147 finding 1: validation is pure. A held organization update must not retire
    its target's support edges; only an admitted update replaces them."""
    from consolidationctl import preview, apply
    a = mc.add_text('episodes', 'April proposal', 'Mara proposed replay on April 12.')
    b = mc.add_text('episodes', 'Workshop encounter', 'Jo taught a beat-listening method.')
    opts = dict(stream_id='fixture:organization', selection_version='fixture:v2', memory=mc)
    receipt = apply(preview([a], mc, profile='native'), {'outcome': 'applied', 'reason': 'Account', 'records': [
        dict(key='c', operation='add', shelf='library', title='Replay account', raw='Mara proposed replay.',
             scope=IN)]}, supports_by_record={'c': [a]}, sequence=1, event_id='pass:1', **opts)
    c = receipt['records']['c']['chapter_id']
    before = graph(mc)
    assert (c, a, 'supported-by') in {e[:3] for e in before}
    held = apply(preview([b], mc, profile='native'), {'outcome': 'applied', 'reason': 'Status', 'records': [
        dict(key='c', operation='update', chapter_id=c, expected_revision=1, raw='Workshop status moved on.',
             scope=dict(kind='project', why_durable='status', corrects='old status'))]},
        supports_by_record={'c': [b]}, sequence=2, event_id='pass:2', **opts)
    assert held['state'] == 'omitted' and held['held'][0]['chapter_id'] == c
    assert graph(mc) == before and mc._read_chapter(c)['revision'] == 1


def test_no_link_reaches_a_held_update_by_its_chapter_id(mc):
    """Finding 1: link endpoints are filtered by record key and by integer chapter ID."""
    target = mc.add_text('episodes', 'Indexing status', 'Indexing finished.')
    ledger, key = ledger_for(mc, 'scope_link_by_id')
    receipt = ledger.assess(key, dict(outcome='applied', reason='Batch', selection_version='fixture:v1', records=[
        dict(key='kept', operation='add', shelf='episodes', title='Mara proposed a queue', raw='Mara proposed.',
             scope=IN),
        dict(key='status', operation='update', chapter_id=target, expected_revision=1, raw='Indexing resumed.',
             scope=dict(kind='project', why_durable='status', corrects='old status'))],
        links=[dict(source='kept', target=target, link_type='concerns'),
               dict(source=target, target='kept', link_type='concerns')]))
    assert receipt['state'] == 'applied' and [h['key'] for h in receipt['held']] == ['status']
    assert graph(mc) == []


def test_an_ambiguous_batch_fails_explicitly_and_stays_retryable(mc):
    """Finding 2: key uniqueness is checked over the original selection, before the scope filters
    it. A duplicate key is an explicit error, nothing is written and the input stays pending."""
    ledger, key = ledger_for(mc, 'scope_duplicate_key')
    decision = dict(outcome='applied', reason='Batch', selection_version='fixture:v1', records=[
        dict(key='one', operation='add', shelf='episodes', title='First meeting', raw='We met Ada.', scope=IN),
        dict(key='one', operation='add', shelf='episodes', title='Status', raw='Status moved.',
             scope=dict(kind='project', why_durable='status'))], links=[])
    with pytest.raises(ValueError, match='duplicate selected record key'):
        ledger.assess(key, decision)
    assert titles(mc) == []
    [pending] = ledger.pending('fixture:scope_duplicate_key')
    assert pending['event_key'] == key and pending['state'] == 'failed'
    fixed = dict(decision, records=[decision['records'][0]])
    assert ledger.assess(key, fixed)['state'] == 'applied' and titles(mc) == ['First meeting']


COMMANDS = 'scripts/run.py --force /srv/p/q /tmp/a/b'


def test_an_update_without_title_or_summary_is_judged_by_its_raw(mc):
    """Finding 5: the author-selected raw is checked on its own (it also becomes the summary)."""
    cid = mc.add_text('episodes', 'Jo delivered the invitation', 'Jo delivered the invitation.')
    ledger, key = ledger_for(mc, 'scope_update_raw')
    receipt = ledger.assess(key, dict(outcome='applied', reason='Correction', selection_version='fixture:v1',
        records=[dict(key='jo', operation='update', chapter_id=cid, expected_revision=1, raw=COMMANDS,
                      scope=CORRECTS)], links=[]))
    assert receipt['state'] == 'omitted' and receipt['held'][0]['reason'].startswith('raw is dominated')
    assert mc._read_chapter(cid)['revision'] == 1


def test_an_update_is_judged_by_the_title_it_leaves(mc):
    """Finding 5: an update that gives no title keeps the current one, which is checked."""
    cid = mc.add_text('library', 'Run scripts/repair.py --force on /srv/a/b.db', 'Ran it.')
    ledger, key = ledger_for(mc, 'scope_update_current_title')
    receipt = ledger.assess(key, dict(outcome='applied', reason='Correction', selection_version='fixture:v1',
        records=[dict(key='r', operation='update', chapter_id=cid, expected_revision=1,
                      raw='Jo later said the repair failed.', scope=CORRECTS)], links=[]))
    assert receipt['state'] == 'omitted' and receipt['held'][0]['reason'].startswith('title is dominated')


def test_a_quoted_source_dialogue_with_commands_does_not_drop_a_real_lesson(mc):
    """Finding 5: only the writer that quotes source blocks establishes the verbatim origin; its
    lesson is kept although the dialogue contains commands. A summary is still checked, and no
    other writer can claim the origin."""
    sources = [dict(id='s1', status='new', channel='human_conversation', received_at='2026-12-01',
                    originating_body='fixture:body',
                    content=f'we lost a night of work: {COMMANDS} --all /var/x/y --yes /etc/z/w.conf run.sh #142 3f9a2c1 PR#7')]
    decision = portable_capture.selected_decision(dict(outcome='applied', reason='Lesson', links=[], records=[
        dict(key='ask', operation='add', shelf='library', title='we lost a night of work', source_ids=['s1'],
             kind='lesson', why_durable='ask before a destructive step')]), sources, [])
    [record] = decision['records']
    assert record['raw_origin'] == dmk_scope.SOURCE_EXCERPT
    assert dmk_scope.technical_hold('raw', record['raw'])  # the quotation alone would be held
    assert dmk_scope.admit_record(record) is None
    assert dmk_scope.admit_record(dict(record, summary=COMMANDS)).startswith('summary is dominated')
    ledger, key = ledger_for(mc, 'scope_source_excerpt')
    payload = dict(outcome='applied', reason='Lesson', selection_version='fixture:v1', records=[
        dict(record, key='ask')], links=[])
    with pytest.raises(ValueError, match='raw_origin'):
        ledger.assess(key, payload)
    assert ledger.assess(key, payload, _source_excerpts=True)['state'] == 'applied'
    assert titles(mc) == ['we lost a night of work']


JO = dict(key='jo', operation='add', shelf='episodes', title='Jo', kind='experience',
          why_durable='it shapes the shared story')
CLAMP = dict(key='clamp', operation='add', shelf='library', title='clamp technique', kind='project',
             why_durable='a workshop procedure')


@pytest.mark.parametrize('order', ['experience_first', 'project_first'])
def test_a_held_record_on_the_same_source_neither_absorbs_nor_is_absorbed(tmp_path, monkeypatch, order):
    """SabioAstra #147 round 2, finding 3: two adds with distinct keys on one source, one in the
    scope and one not. In either order the eligible record is written on its own (the held
    title is not folded into its tags) and the held one is reported."""
    from tests.test_portable_producer import setup as producer_setup
    from portable_producer import process_once
    memory, inbox, state, _, binding, _, _ = producer_setup.__wrapped__(tmp_path, monkeypatch)

    def propose(request, path):
        source = json.loads(request['messages'][1]['content'])['sources'][0]['id']
        records = [dict(JO, source_ids=[source]), dict(CLAMP, source_ids=[source])]
        if order == 'project_first':
            records.reverse()
        return {'selection': dict(outcome='applied', reason='Workshop', links=[
            dict(source='jo', target='clamp', link_type='taught')], records=records),
            'dispatch': {'model': 'fixture', 'calls': 1}}
    result = process_once(memory, inbox, state, propose, binding)
    assert result['state'] == 'complete' and result['receipt']['state'] == 'applied'
    assert [h['key'] for h in result['receipt']['held']] == ['clamp'] and result['held_from_dmk'] == 1
    with memory.connect() as con:
        rows = con.execute('SELECT title,tags_json FROM chapters').fetchall()
        assert con.execute('SELECT count(*) FROM chapter_links').fetchone()[0] == 0
    assert len(rows) == 1 and rows[0]['title'] == 'Jo' and 'clamp technique' not in rows[0]['tags_json']


def two_sources():
    return [dict(id=f's{n}', status='new', channel='human_message', received_at='2026-12-01',
                 originating_body='fixture:body', content=text)
            for n, text in ((1, 'Jo taught a clamp technique on June 3.'), (2, 'Ada watched Jo teach.'))]


def merged(records, sources):
    decision = portable_capture.selected_decision(dict(outcome='applied', reason='Batch', links=[],
                                                       records=records), sources, [])
    return sorted((r['key'], sorted(r.get('tags', []))) for r in decision['records'])


def test_merging_is_order_independent_and_only_among_admitted_records():
    """Finding 3: equal sources and a strict subset of source IDs, in every order."""
    import itertools
    sources = two_sources()
    eligible_subset = dict(JO, source_ids=['s1'])
    project_superset = dict(CLAMP, source_ids=['s1', 's2'])
    eligible_superset = dict(JO, key='ada', title='Ada watched Jo teach', source_ids=['s1', 's2'])
    project_subset = dict(CLAMP, source_ids=['s1'])
    for records, expected in (
            # an eligible record covered by a held one stays separate
            ([eligible_subset, project_superset], [('clamp', []), ('jo', [])]),
            # a held record covered by an eligible one is not folded into it
            ([eligible_superset, project_subset], [('ada', []), ('clamp', [])]),
            # equal sources, one held: separate
            ([dict(JO, source_ids=['s1']), dict(CLAMP, source_ids=['s1'])], [('clamp', []), ('jo', [])]),
            # admitted records still merge: equal sources and a strict subset
            ([dict(JO, source_ids=['s1']), dict(JO, key='june', title='June 3', source_ids=['s1'])],
             [('jo', ['June 3'])]),
            ([eligible_subset, eligible_superset], [('ada', ['Jo'])])):
        for permutation in itertools.permutations(records):
            assert merged([dict(r) for r in permutation], sources) == expected, permutation
