"""Recovery changes only titles the shared rule refuses, never selected meaning."""
# ruff: noqa: F811
import copy
import json

import pytest
from tests.test_portable_producer import setup  # noqa: F401
from tests.test_memory_runtime import configuration
from portable_producer import process_once
from repair_selection_titles import repair


TECHNICAL='/srv/a/b.py --flag 0123456789abcdef ~/x/y.json'


def halted(setup,tmp_path):
    memory,inbox,state,propose,binding,_,_=setup
    value=configuration(tmp_path,memory,inbox,state,binding)
    def invalid(request,directory):
        result=propose(request,directory)
        result['selection']['records'][0]['title']=TECHNICAL  # refused by dmk_scope.title_hold
        return result
    result=process_once(memory,inbox,state,invalid,binding,retrieval='lexical')
    assert result['state']=='pending'
    job=json.loads((state/'batch-1.json').read_text())
    assert job['navigation']['halted_reason']
    assert 'records[0].title' in job['navigation']['steps'][-1]['feedback']['selection_error']
    return value,job


def fixed(job):
    result=copy.deepcopy(job['navigation']['steps'][-1]['proposal'])
    result['selection']['records'][0]['title']='Jo'
    return result


def test_title_recovery_preserves_halt_and_admits_once_after_explicit_resume(setup,tmp_path):
    value,job=halted(setup,tmp_path);calls=[]
    def native(request,directory):
        calls.append(request)
        assert request['phase']=='consolidation_review'
        return fixed(job)
    assert repair(value,1,'Repair unsupported title only.',models=native)['state']=='repaired_for_validation'
    assert repair(value,1,'Repair unsupported title only.',models=native)['state']=='replayed'
    assert len(calls)==1
    memory,inbox,state,_,binding,_,_=setup
    saved=json.loads((state/'batch-1.json').read_text())
    assert saved['navigation']==job['navigation']
    with memory.connect() as c:assert c.execute('select count(*) from chapters').fetchone()[0]==0
    def forbidden(*a):pytest.fail('retained proposal must be reused')
    result=process_once(memory,inbox,state,forbidden,binding,retrieval='lexical')
    assert result['state']=='complete' and result['receipt']['state']=='applied'
    assert process_once(memory,inbox,state,forbidden,binding,retrieval='lexical')['state']=='idle'
    assert repair(value,1,'Repair unsupported title only.',models=native)['state']=='replayed'
    with memory.connect() as c:
        assert c.execute('select count(*) from chapters').fetchone()[0]==1
        assert c.execute('select count(*) from capture_events').fetchone()[0]==1


@pytest.mark.parametrize('change',['omit','source','link','reason','unsupported_title'])
def test_review_cannot_drop_work_or_change_meaning_and_rejected_result_is_reused(setup,tmp_path,change):
    value,job=halted(setup,tmp_path);result=fixed(job);s=result['selection']
    if change=='omit':s.update(outcome='omitted',records=[],links=[])
    if change=='source':s['records'][0]['source_ids']=['guessed']
    if change=='link':s['links']=[dict(source='jo',target='jo',link_type='changed')]
    if change=='reason':s['reason']='Different interpretation'
    if change=='unsupported_title':s['records'][0]['title']=TECHNICAL
    calls=[]
    def native(*a):calls.append(1);return result
    for _ in range(2):
        with pytest.raises(ValueError,match='retained title repair rejected'):
            repair(value,1,'One correction.',models=native)
    assert len(calls)==1
    assert json.loads((setup[2]/'batch-1.json').read_text())==job


def test_changed_sources_or_reason_cannot_authorize_another_review(setup,tmp_path):
    value,job=halted(setup,tmp_path)
    repair(value,1,'Original reason.',models=lambda *a:fixed(job))
    with pytest.raises(ValueError,match='recovery differs'):
        repair(value,1,'New reason.',models=lambda *a:pytest.fail('no redispatch'))
    with setup[1].connect() as c:c.execute('update revisions set delta=?',(b'changed',))
    with pytest.raises(ValueError,match='altered'):
        repair(value,1,'Original reason.',models=lambda *a:pytest.fail('no redispatch'))


def test_uncertain_review_keeps_original_job_and_uses_same_dispatch_directory(setup,tmp_path):
    value,job=halted(setup,tmp_path);paths=[]
    def uncertain(request,directory):
        paths.append(directory);raise ConnectionError('retained uncertain transport')
    for _ in range(2):
        with pytest.raises(ConnectionError):repair(value,1,'Original reason.',models=uncertain)
    assert paths[0]==paths[1]  # Models owns no-implicit-retry receipts at this path.
    assert json.loads((setup[2]/'batch-1.json').read_text())==job


def test_repaired_title_collision_is_not_renamed_away(setup,tmp_path):
    value,job=halted(setup,tmp_path)
    setup[0].add_text('episodes','Jo','An existing retained encounter.')
    with pytest.raises(ValueError,match='retained title repair rejected'):
        repair(value,1,'Repair title.',models=lambda *a:fixed(job))
    assert json.loads((setup[2]/'batch-1.json').read_text())==job


def collided(setup,tmp_path):
    memory,inbox,state,propose,binding,_,_=setup
    cid=memory.add_text('episodes','Jo','Jo met us earlier; the earlier result remains uncertain.')
    result=process_once(memory,inbox,state,propose,binding,retrieval='lexical')
    assert result['state']=='pending'
    job=json.loads((state/'batch-1.json').read_text())
    assert job['navigation']['halted_reason']
    return configuration(tmp_path,memory,inbox,state,binding),job,cid


def reconciled(job,cid):
    result=copy.deepcopy(job['navigation']['steps'][-1]['proposal'])
    r=result['selection']['records'][0];r.pop('shelf')
    r.update(operation='update',chapter_id=cid,expected_revision=1,corrects='the earlier uncertain result')
    r['source_ids'].append('memory:'+str(cid))
    return result


def test_collision_reads_original_and_preserves_both_experiences_without_duplicate(setup,tmp_path):
    value,job,cid=collided(setup,tmp_path);calls=[]
    def native(request,directory):
        calls.append(request)
        canon=json.loads(request['messages'][1]['content'])['current_canon']
        assert len(canon)==1 and 'earlier result remains uncertain' in canon[0]['raw']
        return reconciled(job,cid)
    repair(value,1,'Reconcile demonstrated collision.',mode='collision',models=native)
    assert repair(value,1,'Reconcile demonstrated collision.',mode='collision',models=native)['state']=='replayed'
    assert len(calls)==1
    memory,inbox,state,_,binding,_,_=setup
    current=json.loads((state/'batch-1.json').read_text())
    assert current['navigation']['steps']==job['navigation']['steps']
    assert current['navigation']['halted_reason']==job['navigation']['halted_reason']
    assert process_once(memory,inbox,state,lambda *a:pytest.fail('no new selection'),binding,retrieval='lexical')['state']=='complete'
    record=memory._read_chapter(cid)
    assert record['revision']==2 and 'June 3' in record['raw'] and 'earlier result remains uncertain' in record['raw']
    with memory.connect() as c:assert c.execute('select count(*) from chapters').fetchone()[0]==1
    assert repair(value,1,'Reconcile demonstrated collision.',mode='collision',models=native)['state']=='replayed'


@pytest.mark.parametrize('change',['omit','drop_original','rename'])
def test_collision_cannot_drop_original_or_evade_duplication(setup,tmp_path,change):
    value,job,cid=collided(setup,tmp_path);result=reconciled(job,cid)
    if change=='omit':result['selection'].update(outcome='omitted',records=[],links=[])
    if change=='drop_original':result['selection']['records'][0]['source_ids'].pop()
    if change=='rename':result['selection']['records'][0]['title']='June 3'
    calls=[]
    def native(*a):calls.append(1);return result
    for _ in range(2):
        with pytest.raises(ValueError,match='retained title repair rejected'):
            repair(value,1,'Reconcile collision.',mode='collision',models=native)
    assert len(calls)==1 and json.loads((setup[2]/'batch-1.json').read_text())==job


def test_collision_replay_refuses_changed_canonical_evidence_without_new_call(setup,tmp_path):
    value,job,cid=collided(setup,tmp_path);calls=[]
    def rejected(*a):
        calls.append(1)
        return dict(selection=dict(outcome='deferred',reason='Not established',records=[],links=[]))
    with pytest.raises(ValueError,match='retained title repair rejected'):
        repair(value,1,'Reconcile collision.',mode='collision',models=rejected)
    with setup[0].connect() as c:c.execute('update chapters set revision=revision+1 where id=?',(cid,))
    with pytest.raises(ValueError,match='canonical evidence changed'):
        repair(value,1,'Reconcile collision.',mode='collision',models=rejected)
    assert len(calls)==1


def test_missing_original_is_reviewed_once_before_admission(setup, tmp_path):
    memory, inbox, state, propose, binding, _, _ = setup
    cid = memory.add_text('episodes', 'Existing encounter', 'The retained encounter.')
    value = configuration(tmp_path, memory, inbox, state, binding)

    def ungrounded(request, directory):
        return reconciled({'navigation': {'steps': [
            {'proposal': propose(request, directory)}]}}, cid)

    assert process_once(memory, inbox, state, ungrounded, binding,
                        retrieval='lexical')['state'] == 'pending'
    job = json.loads((state/'batch-1.json').read_text())
    calls = []

    def native(request, directory):
        calls.append(request)
        canon = json.loads(request['messages'][1]['content'])['current_canon']
        assert canon[0]['raw'] == 'The retained encounter.'
        return job['navigation']['steps'][-1]['proposal']

    assert repair(value, 1, 'Read the exact original.', mode='missing-original',
                  models=native)['state'] == 'repaired_for_validation'
    assert repair(value, 1, 'Read the exact original.', mode='missing-original',
                  models=native)['state'] == 'replayed'
    assert len(calls) == 1 and memory._read_chapter(cid)['revision'] == 1
    assert process_once(memory, inbox, state, lambda *_: pytest.fail('no generation'),
                        binding, retrieval='lexical')['state'] == 'complete'
    assert memory._read_chapter(cid)['revision'] == 2


def test_deferred_update_can_admit_distinct_source_without_changing_original(setup, tmp_path):
    memory, inbox, state, propose, binding, _, _ = setup
    cid = memory.add_text('episodes', 'Unrelated saved experience', 'Earlier original.')
    value = configuration(tmp_path, memory, inbox, state, binding)

    def update(request, directory):
        return reconciled({'navigation': {'steps': [
            {'proposal': propose(request, directory)}]}}, cid)

    assert process_once(memory, inbox, state, update, binding,
                        retrieval='lexical')['state'] == 'pending'
    job = json.loads((state/'batch-1.json').read_text())
    with pytest.raises(ValueError, match='retained title repair rejected'):
        repair(value, 1, 'Read exact original.', mode='missing-original',
               models=lambda *_: dict(selection=dict(outcome='deferred', reason='Distinct',
                                                       records=[], links=[])))
    original = job['navigation']['steps'][-1]['proposal']['selection']

    def new_record(request, directory):
        target = json.loads(request['messages'][-1]['content'])
        assert len(target['exact_new_evidence']) == 1
        record = copy.deepcopy(original['records'][0])
        record.pop('chapter_id')
        record.pop('expected_revision')
        record.update(operation='add', shelf='episodes',
                      source_ids=target['exact_new_evidence'])
        return dict(selection=dict(outcome='applied', reason='New episode supported',
                                   records=[record], links=[]))

    assert repair(value, 1, 'Assess new evidence.', mode='independent-add',
                  models=new_record)['state'] == 'repaired_for_validation'
    assert process_once(memory, inbox, state, lambda *_: pytest.fail('no generation'),
                        binding, retrieval='lexical')['state'] == 'complete'
    assert memory._read_chapter(cid)['revision'] == 1
    with memory.connect() as conn:
        assert conn.execute('SELECT count(*) FROM chapters').fetchone()[0] == 2
