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
    assert receipt['held'][0]['reason'].startswith('text is dominated by paths')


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


def test_a_job_retained_by_the_previous_producer_still_resumes():
    import portable_producer
    assert portable_producer.compatible_code_hash(portable_producer.COMPATIBLE_DMK_SCOPE_PREDECESSOR)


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
