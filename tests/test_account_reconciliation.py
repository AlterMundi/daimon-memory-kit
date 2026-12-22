"""Account replay/conflict/index mechanics; fabricated reviewer is not quality evidence."""
import json
import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once as capture, maintain_index_once
from account_reconciliation import process_once


def prepare(fixture):
    memory,inbox,state,propose,context,*_=fixture
    capture(memory,inbox,state,propose,context)
    original=memory.add_text('episodes','Delivery report','The human reported a successful delivery.')
    row=memory._read_chapter(original)
    target=memory.add_text('library','Delivery account','The human reported successful delivery.',metadata={
        'mode':'inferred','evidence':[f"mem:{row['record_uid']}@1"]})
    memory.update_chapter(original,content='Human correction: delivery failed; no receipt was observed.')
    return memory,inbox,state,context,original,target


def client(calls, *, reject=False, change=None, scope=None):
    def invoke(request,path):
        calls.append(request['phase'])
        packet=json.loads(request['messages'][1]['content'])
        if request['phase']=='consolidation':
            source=packet['manifest']['supports'][0]
            value={'claims':[dict(text=source['raw'],support=[source['id']])],
                   'scope':scope or dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account')}
        else:
            text=packet['candidate']['claims'][0]['text']
            cid=packet['evidence'][0]['id']
            passage=next(p['passage'] for p in packet['evidence'][0]['proof_passages'] if text in p['quote'])
            verdict='unsupported' if reject else 'supported'
            value=dict(claims=[dict(index=0,verdict=verdict,reason='Fixture source assessment.',
                assertions=[dict(span=text,verdict=verdict,reason='Fixture comparison.',basis='memory',
                    source_fact=packet['evidence'][0]['text'],binding_fields=[],proof=[dict(id=cid,passage=passage)])])],missing=[])
            if change:
                change()
        return dict(selection=value,dispatch=dict(model='fixture',usage=None))
    return invoke


def test_commit_crash_replays_without_model_and_indexes_organization_stream(setup,monkeypatch):  # noqa: F811
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    model=client(calls)
    def crash(stage):
        raise RuntimeError(stage)
    with pytest.raises(RuntimeError,match='after_canon_commit'):
        process_once(memory,inbox,state,model,context,model_policy='fixture',_fault=crash)
    row=memory._read_chapter(target)
    assert row['revision']==2 and row['support_status']=='current'
    assert 'successful delivery' in memory.history(target)[0]['raw']
    assert process_once(memory,inbox,state,model,context,model_policy='fixture')['replayed']
    assert process_once(memory,inbox,state,model,context,model_policy='fixture')['state']=='idle'
    assert calls==['consolidation','consolidation_review']
    embeddings=[]
    monkeypatch.setattr(memory,'embeddings_runtime_config',lambda **kw:dict(provider='local',model='fixture',output_dimensionality=None))
    def embed(provider,texts,**kw):
        embeddings.extend(texts)
        return [[1.0,0.0] for _ in texts]
    monkeypatch.setattr(memory,'embed_texts',embed)
    result=maintain_index_once(memory,inbox,state,kind='organization')
    assert result['state']=='complete' and result['processed']==1
    assert maintain_index_once(memory,inbox,state,kind='organization')['state']=='idle'
    assert len(embeddings)==1
    assert not (state/'embedding-index.json').exists()


def test_rejected_review_retains_work_without_repeated_requests(setup):  # noqa: F811
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    for _ in range(2):
        result=process_once(memory,inbox,state,client(calls,reject=True),context,model_policy='fixture',max_revisions=0)
        assert result['reason_code']=='account_review_rejected'
    assert memory._read_chapter(target)['revision']==1
    assert calls==['consolidation','consolidation_review']
    assert (state/'organization-1.json').exists()


def test_changed_source_archives_candidate_then_regenerates_from_current_revision(setup):  # noqa: F811
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    def changed():
        memory.update_chapter(original,content='The human later confirmed delivery; preserve the earlier failed attempt.')
    result=process_once(memory,inbox,state,client(calls,change=changed),context,model_policy='fixture')
    assert result['reason_code']=='canonical_context_changed'
    assert memory._read_chapter(target)['revision']==1
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['reason_code']=='canonical_context_changed'
    assert (state/'organization-1-superseded-0.json').exists()
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['state']=='complete' and len(calls)==4
    assert memory._read_chapter(target)['support_status']=='current'


def test_context_budget_preserves_whole_sources_without_model_or_acknowledgment(setup):  # noqa: F811
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture',source_budget_bytes=1)
    assert result['reason_code']=='source_context_budget_exceeded' and not calls
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture',
                        source_budget_bytes=result['minimum_required_bytes'])
    assert result['state']=='complete' and len(calls)==2


def test_source_race_inside_application_preserves_failed_event_and_resumes_new_sources(setup,monkeypatch):  # noqa: F811
    import account_reconciliation as module
    memory,inbox,state,context,original,target=prepare(setup)
    apply=module.consolidation.apply
    raced=[]
    def concurrent(*args,**kwargs):
        if not raced:
            raced.append(True)
            memory.update_chapter(original,content='New human correction: delivery still unconfirmed after retry.')
        return apply(*args,**kwargs)
    monkeypatch.setattr(module.consolidation,'apply',concurrent)
    calls=[]
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['reason_code']=='canonical_context_changed'
    assert memory._read_chapter(target)['revision']==1
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['reason_code']=='canonical_context_changed' and result['organized_through']==1
    with memory.connect() as con:
        row=con.execute("SELECT state,reason FROM capture_events WHERE stream_id LIKE 'organization:%' AND sequence=1").fetchone()
    assert row['state']=='omitted' and 'sources changed' in row['reason']
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['state']=='complete' and result['organized_through']==2
    assert len(calls)==4 and memory._read_chapter(target)['support_status']=='current'


def test_explicit_reviewer_change_preserves_generation_and_prior_verdict(setup):  # noqa: F811
    from account_reconciliation import reprepare_review
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    assert process_once(memory,inbox,state,client(calls,reject=True),context,
                        model_policy='first',max_revisions=0)['reason_code']=='account_review_rejected'
    reprepare_review(memory,inbox,state,context,model_policy='second',max_revisions=0,reason='Compare a different reviewer after a retained rejection.')
    result=process_once(memory,inbox,state,client(calls),context,model_policy='second',max_revisions=0)
    assert result['state']=='complete'
    assert calls==['consolidation','consolidation_review','consolidation_review']
    prior=json.loads(next(state.glob('organization-1-reprepared-*.json')).read_text())
    assert prior['job']['review']['selection']['claims'][0]['verdict']=='unsupported'


def test_one_review_guided_revision_is_bounded_and_plain_sources_remain_quotable(setup):  # noqa: F811
    from account_reconciliation import source_evidence
    from assertion_review import proof_passages
    memory,inbox,state,context,original,target=prepare(setup)
    source=memory._read_chapter(original)
    assert source['raw'] in [p['quote'] for p in proof_passages(source_evidence(source))]
    calls=[]
    assert process_once(memory,inbox,state,client(calls,reject=True),context,
                        model_policy='fixture')['reason_code']=='account_revision_pending'
    assert process_once(memory,inbox,state,client(calls,reject=True),context,
                        model_policy='fixture')['reason_code']=='account_review_rejected'
    assert process_once(memory,inbox,state,client(calls,reject=True),context,
                        model_policy='fixture')['reason_code']=='account_review_rejected'
    assert len(calls)==4 and memory._read_chapter(target)['revision']==1


PROJECT=dict(kind='project',why_durable='delivery status',corrects='the earlier account')


def test_a_held_account_is_recorded_against_its_input_and_not_offered_again(setup,monkeypatch):  # noqa: F811
    import dmk_scope
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    model=client(calls,scope=PROJECT)
    held=process_once(memory,inbox,state,model,context,model_policy='fixture')
    assert held['held_from_dmk']==1 and held['reason_code']=='account_held_outside_dmk_scope'
    assert memory._read_chapter(target)['revision']==1  # reported, never written
    assert calls==['consolidation','consolidation_review']
    for _ in range(2):  # the same input is not offered again, and the hold is not reported again
        again=process_once(memory,inbox,state,model,context,model_policy='fixture')
        assert again['state']=='idle' and 'held_from_dmk' not in again
    assert calls==['consolidation','consolidation_review']
    monkeypatch.setattr(dmk_scope,'SCOPE',dmk_scope.SCOPE+'\nA changed scope.')  # the scope text changed
    assert process_once(memory,inbox,state,model,context,model_policy='fixture')['held_from_dmk']==1
    assert len(calls)==4
    memory.update_chapter(original,content='Human correction: delivery failed twice; no receipt.')  # new evidence
    assert process_once(memory,inbox,state,client(calls),context,model_policy='fixture')['state']=='complete'
    assert len(calls)==6 and memory._read_chapter(target)['revision']==2


def test_a_restart_after_the_canonical_commit_restores_the_held_decision(setup):  # noqa: F811
    """SabioAstra #147 finding 3: a crash between the canonical commit and the local checkpoints
    is replayed from the retained job and the committed receipt. The hold is reported once and
    recorded against its input, so the next unchanged run makes no model call."""
    memory,inbox,state,context,original,target=prepare(setup)
    calls=[]
    model=client(calls,scope=PROJECT)
    def crash(stage):
        raise RuntimeError(stage)
    with pytest.raises(RuntimeError,match='after_canon_commit'):
        process_once(memory,inbox,state,model,context,model_policy='fixture',_fault=crash)
    replay=process_once(memory,inbox,state,model,context,model_policy='fixture')
    assert replay['replayed'] and replay['held_from_dmk']==1 and replay['reason_code']=='account_held_outside_dmk_scope'
    assert replay['event_key'] and replay['account_uid']==memory._read_chapter(target)['record_uid']
    job=json.loads((state/'organization-1.json').read_text())
    assert job['state']=='complete' and job['receipt']['held'][0]['chapter_id']==target
    index=json.loads((state/'organization-index.json').read_text())
    assert index['held']=={job['account_record_uid']:job['held_fingerprint']}
    for _ in range(2):
        again=process_once(memory,inbox,state,model,context,model_policy='fixture')
        assert again['state']=='idle' and 'held_from_dmk' not in again
    assert calls==['consolidation','consolidation_review'] and memory._read_chapter(target)['revision']==1


V3_18_1=dict(path='compat/account_reconciliation-v3.18.1.py.txt',
             sha256='df2c5e132a73ab9ba7fb534b5b922dd50572bd7e62062ff2206fabc92d71a51f')  # git v3.18.1


def predecessor_module():
    """The exact v3.18.1 organization module (retained for its pending jobs). Its policy hashed
    its own text, which __file__ names here."""
    import hashlib
    import importlib.util
    from pathlib import Path
    import account_reconciliation
    path=Path(account_reconciliation.__file__).with_name('compat')/Path(V3_18_1['path']).name
    text=path.read_text()
    assert hashlib.sha256(text.encode()).hexdigest()==V3_18_1['sha256']
    module=importlib.util.module_from_spec(importlib.util.spec_from_loader('account_reconciliation_v3_18_1',loader=None))
    module.__file__=str(path)
    exec(compile(text,module.__file__,'exec'),module.__dict__)
    return module


def test_a_prepared_v3_18_1_job_resumes_under_dmk_scope(setup):  # noqa: F811
    """Finding 4, prepared: a job v3.18.1 prepared (stopped by its source budget, no dispatch)
    resumes at this head and is asked under DMK's scope."""
    import account_reconciliation as current
    memory,inbox,state,context,original,target=prepare(setup)
    old=predecessor_module()
    calls=[]
    pending=old.process_once(memory,inbox,state,client(calls),context,model_policy='fixture',source_budget_bytes=1)
    assert pending['reason_code']=='source_context_budget_exceeded' and not calls
    job=json.loads((state/'organization-1.json').read_text())
    assert job['policy']!=current._policy('fixture',1)
    requests=[]
    def recording(request,path):
        requests.append(request)
        return client(calls)(request,path)
    result=process_once(memory,inbox,state,recording,context,model_policy='fixture')
    assert result['state']=='complete' and memory._read_chapter(target)['revision']==2
    assert current.dmk_scope.SCOPE in requests[0]['messages'][0]['content']


def test_a_staged_v3_18_1_job_resumes_with_its_retained_work_and_reports_without_writing(setup,monkeypatch):  # noqa: F811
    """Finding 4, staged: v3.18.1 generated, reviewed and staged its scope-less proposal, and the
    application failed. At this head the retained dispatches are reused (no model call), the
    same staged event is assessed and the proposal is reported, never written. It was not
    judged under DMK's scope, so the account is asked again under it."""
    import capturectl
    memory,inbox,state,context,original,target=prepare(setup)
    old=predecessor_module()
    calls=[]
    def old_client(request,path):  # the v3.18.1 prompt asked for claims only
        reply=client(calls)(request,path)
        reply['selection'].pop('scope',None)
        return reply
    assess=capturectl.CaptureLedger.assess
    def interrupted(self,key,decision,**kwargs):  # the application fails before its commit
        def fault(stage):
            if stage=='before_commit':
                raise ValueError('interrupted')
        return assess(self,key,decision,**dict(kwargs,_fault_hook=fault))
    monkeypatch.setattr(capturectl.CaptureLedger,'assess',interrupted)
    assert old.process_once(memory,inbox,state,old_client,context,model_policy='fixture')['reason_code']=='account_application_failed'
    monkeypatch.setattr(capturectl.CaptureLedger,'assess',assess)
    with memory.connect() as con:
        [event]=con.execute("SELECT event_key,state FROM capture_events WHERE stream_id LIKE 'organization:%'").fetchall()
    assert event['state']=='failed' and calls==['consolidation','consolidation_review']
    result=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert result['state']=='complete' and result['held_from_dmk']==1 and result['event_key']==event['event_key']
    assert calls==['consolidation','consolidation_review'] and memory._read_chapter(target)['revision']==1
    index=json.loads((state/'organization-index.json').read_text())
    assert not index.get('held')
    again=process_once(memory,inbox,state,client(calls),context,model_policy='fixture')
    assert again['state']=='complete' and 'held_from_dmk' not in again and memory._read_chapter(target)['revision']==2


def test_a_v3_18_1_request_that_may_have_been_sent_is_repeated_byte_for_byte(setup):  # noqa: F811
    """Finding 4: prior dispatches are preserved. When the v3.18.1 attempt already holds dispatch
    work, the generation request is the predecessor's own, so the retained dispatch answers it."""
    memory,inbox,state,context,original,target=prepare(setup)
    old=predecessor_module()
    old.process_once(memory,inbox,state,client([]),context,model_policy='fixture',source_budget_bytes=1)
    work=state/'organization-1-calls-0'
    work.mkdir(mode=0o700)
    (work/'dispatch-retained.json').write_text('{}')
    requests=[]
    def recording(request,path):
        requests.append(request)
        reply=client([])(request,path)
        reply['selection'].pop('scope',None)
        return reply
    result=process_once(memory,inbox,state,recording,context,model_policy='fixture')
    assert requests[0]['messages'][0]['content']==old.GENERATE
    assert requests[0]['response_schema']==dict(type='object',required=['claims'])
    assert result['held_from_dmk']==1 and memory._read_chapter(target)['revision']==1
