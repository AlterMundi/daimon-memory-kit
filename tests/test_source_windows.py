"""Long captures make finite progress without losing source dependencies."""
# ruff: noqa: F811
import json

import pytest

from tests.test_portable_producer import setup  # noqa: F401
from portable_producer import process_once
from source_windows import select


def block(key, text, *, status='new', dependencies=()):
    return dict(id=key,content=text,status=status,dependencies=list(dependencies))


def message(text, turn):
    return (json.dumps(dict(type='turn_context',payload=dict(turn_id=turn)))+'\n'+
        json.dumps(dict(type='response_item',payload=dict(type='message',role='user',
        content=[dict(type='input_text',text=text)])))+'\n').encode()


def omitted(request,path):
    return dict(selection=dict(outcome='omitted',reason='Fictional mechanical noise.',records=[],links=[]))


def test_dependencies_survive_across_windows_as_context_and_no_block_is_truncated():
    groups={'s':[block('opener','Why did it fail?'),block('call','send invitation',dependencies=['opener']),
                 block('result','delivery failed',dependencies=['call'])]}
    first=select(groups,{},120)
    assert [s['id'] for s in first['sources']]==['opener'] and not first['complete']
    second=select(groups,first['progress'],1000)
    assert second['complete']
    assert [(s['id'],s['status']) for s in second['sources']]==[
        ('opener','earlier_context'),('call','new'),('result','new')]
    assert second['sources'][2]['content']=='delivery failed'
    assert groups['s'][0]['status']=='new'  # Frozen source evidence never mutated.


def test_large_dependency_requests_adjustable_budget_not_a_total_source_limit():
    groups={'s':[block('a','A'*5000),block('b','Result',dependencies=['a'])]}
    too_small=select(groups,{},1000)
    assert too_small['minimum_required_bytes']>5000 and too_small['progress']=={}
    first=select(groups,{},too_small['minimum_required_bytes'])
    assert [s['id'] for s in first['sources']]==['a']
    pending=select(groups,first['progress'],1000)
    assert pending['minimum_required_bytes']>5000
    done=select(groups,first['progress'],pending['minimum_required_bytes'])
    assert done['complete'] and done['sources'][0]['status']=='earlier_context'


def test_old_unrelated_source_is_not_sent_again_but_causal_context_is():
    groups={'s':[block('old','x'*1000000,status='earlier_context'),
                 block('request','Question',status='earlier_context'),
                 block('new','Correction',dependencies=['request'])]}
    win=select(groups,{},1000)
    assert win['complete'] and [s['id'] for s in win['sources']]==['request','new']
    assert win['used_bytes']<1000


def test_missing_dependency_is_never_silently_dropped():
    with pytest.raises(ValueError,match='missing source dependency'):
        select({'s':[block('x','result',dependencies=['missing'])]}, {},1000)


def test_long_first_capture_progresses_after_crash_and_concurrent_capture(setup):
    memory,inbox,state,_,binding,_,raw=setup
    # Reuse the ordinary first observation, then a >1MiB selected source.
    large=raw+b''.join(message('Routine fixture '+str(i)+' '+'x'*20000,str(i)) for i in range(55))
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'large'},large)
    seen=[]
    def consume(request,path):
        sources=json.loads(request['messages'][1]['content'])['sources']
        assert len(json.dumps(sources).encode())<65000
        seen.extend(s['id'] for s in sources if s['status']=='new')
        return omitted(request,path)
    def crash(point):
        if point=='after_canon_commit':
            raise RuntimeError('power loss')
    with pytest.raises(RuntimeError,match='power loss'):
        process_once(memory,inbox,state,consume,binding,_fault=crash)
    first_ids=list(seen)
    # New capture does not alter the prepared group or redo its paid work.
    later=large+message('New report after the frozen batch','later')
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'later'},later)
    recovered=process_once(memory,inbox,state,consume,binding)
    assert not recovered['proposer_invoked'] and seen==first_ids
    assert recovered['processed_through']==0 and not recovered['source_group_complete']
    windows=1
    while not recovered['source_group_complete']:
        recovered=process_once(memory,inbox,state,consume,binding)
        windows+=1
        assert windows<30
    assert recovered['processed_through']==2
    assert len(seen)==len(set(seen))==56
    # Later work remains visible and is processed after the pinned group.
    recovered=process_once(memory,inbox,state,consume,binding)
    assert recovered['processed_through']==3 and recovered['source_group_complete']
    assert len(seen)==len(set(seen))==57
    assert process_once(memory,inbox,state,consume,binding)['state']=='idle'
    assert inbox.restore(3)==later
    with memory.connect() as c:
        assert c.execute('select count(*) from chapters').fetchone()[0]==0
        assert c.execute('select count(*) from capture_events').fetchone()[0]==windows+1


def test_new_delta_ignores_large_already_processed_history(setup):
    memory,inbox,state,_,binding,_,raw=setup
    large=raw+message('Old context '+'x'*1100000,'old')
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'large'},large)
    pending=process_once(memory,inbox,state,omitted,binding)
    assert not pending['source_group_complete']
    pending=process_once(memory,inbox,state,omitted,binding)
    assert pending['state']=='pending' and pending['minimum_required_bytes']>1100000
    done=process_once(memory,inbox,state,omitted,binding,source_budget_bytes=pending['minimum_required_bytes'])
    assert done['source_group_complete']
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'new'},large+message('Jo corrected the encounter.','new'))
    def select_correction(request,path):
        sources=json.loads(request['messages'][1]['content'])['sources']
        assert len(sources)==1 and sources[0]['content']=='Jo corrected the encounter.'
        return dict(selection=dict(outcome='applied',reason='Correction',records=[
            dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account',key='jo',operation='add',shelf='episodes',title='Jo',source_ids=[sources[0]['id']])],links=[]))
    result=process_once(memory,inbox,state,select_correction,binding)
    assert result['state']=='complete' and result['source_group_complete']
    assert (state/'batch-3-before.sqlite').exists()


def test_pending_group_loss_is_detected_without_replaying_or_skipping(setup):
    memory,inbox,state,_,binding,_,raw=setup
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'large'},raw+message('x'*5000,'second'))
    result=process_once(memory,inbox,state,omitted,binding,source_budget_bytes=1000)
    assert not result['source_group_complete']
    path=state/'source-group-after-0.json'
    original=path.read_bytes()
    path.unlink()
    with pytest.raises(ValueError,match='missing frozen source group'):
        process_once(memory,inbox,state,omitted,binding)
    path.write_bytes(original)
    assert process_once(memory,inbox,state,omitted,binding)['source_group_complete']


def test_prior_context_navigation_resumes_without_relearning_old_experience(setup):
    memory,inbox,state,_,binding,_,raw=setup
    process_once(memory,inbox,state,omitted,binding)
    newer=raw+message('That encounter was on June 4, not June 3.','correction')
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'correction'},newer)
    seen=[]
    def proposer(request,path):
        payload=json.loads(request['messages'][1]['content'])
        sources=payload['sources']
        seen.append(sources)
        if len(seen)==1:
            assert len(sources)==1 and 'That encounter' in sources[0]['content']
            return dict(selection=dict(outcome='lookup',requests=[dict(action='source_before',
                record_uid=sources[0]['id'],query='',offset=0,expected_revision=0)]))
        context=next(s for s in sources if s['status']=='earlier_context')
        new=next(s for s in sources if s['status']=='new')
        assert context['content']=='Jo taught a clamp technique on June 3.'
        assert sources.index(context)<sources.index(new)
        return dict(selection=dict(outcome='applied',reason='Dated correction with its original referent',
            records=[dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account',key='correction',operation='add',shelf='episodes',title='That encounter',
                source_ids=[context['id'],new['id']])],links=[]))
    pending=process_once(memory,inbox,state,proposer,binding,navigation_steps=1)
    assert pending['state']=='pending' and pending['processed_through']==1
    # Another foreground invocation resumes the exact saved read context.
    done=process_once(memory,inbox,state,proposer,binding,navigation_steps=1)
    assert done['state']=='complete' and done['processed_through']==2 and len(seen)==2
    with memory.connect() as c:
        rows=c.execute('select raw from chapters').fetchall()
    assert len(rows)==1 and 'Jo taught' in rows[0][0] and 'June 4' in rows[0][0]
    assert rows[0][0].index('Jo taught')<rows[0][0].index('That encounter')
    assert process_once(memory,inbox,state,proposer,binding)['state']=='idle'


def test_source_context_reader_cannot_cross_into_unbound_or_future_data():
    from source_windows import ContextReader
    reader=ContextReader({'a':[block('old','Jo'),block('new','Correction'),block('future','Later')],
                          'other':[block('private','Other source')]},1000)
    assert reader.before('private',{'new'})['status']=='unknown_source_anchor'
    assert reader.before('future',{'new'})['status']=='unknown_source_anchor'
    answer=reader.before('new',{'new'})
    assert [s['id'] for s in answer['sources']]==['old']
    assert answer['sources'][0]['status']=='earlier_context'


def test_source_context_budget_applies_to_accumulated_evidence(setup):
    memory,inbox,state,_,binding,_,raw=setup
    process_once(memory,inbox,state,omitted,binding)
    inbox.observe('session-a',{'hook_event_name':'Stop','turn_id':'correction'},raw+message('That encounter was later.','correction'))
    calls=[]
    def proposer(request,path):
        sources=json.loads(request['messages'][1]['content'])['sources']
        calls.append(request)
        if len(calls)==1:
            return dict(selection=dict(outcome='lookup',requests=[dict(action='source_before',
                record_uid=sources[0]['id'],query='',offset=0,expected_revision=0)]))
        result=json.loads(request['messages'][-1]['content'])['lookup_results'][0]
        assert result['status']=='ok'
        assert len(sources)==2 and sources[0]['status']=='earlier_context'
        return omitted(request,path)
    pending=process_once(memory,inbox,state,proposer,binding,source_budget_bytes=500)
    assert pending['state']=='pending' and pending['processed_through']==1
    assert pending['minimum_required_bytes']>500 and len(calls)==1
    again=process_once(memory,inbox,state,proposer,binding,source_budget_bytes=500)
    assert again['state']=='pending' and not again['proposer_invoked'] and len(calls)==1
    done=process_once(memory,inbox,state,proposer,binding,source_budget_bytes=pending['minimum_required_bytes'])
    assert done['state']=='complete' and len(calls)==2


def test_elastic_window_admits_only_exact_first_dependency_closure(setup):
    memory,inbox,state,_,binding,_,raw=setup
    text='Large independent evidence '+('x'*4000)
    inbox.observe('session-a',{'hook_event_name':'Stop'},raw+message(text,'large')+message('Next window','next'))
    process_once(memory,inbox,state,omitted,binding,source_budget_bytes=1000,source_max_bytes=6000)
    seen=[]
    def collect(request,path):
        sources=json.loads(request['messages'][1]['content'])['sources']
        seen.extend(s['content'] for s in sources if s['status']=='new')
        return omitted(request,path)
    result=process_once(memory,inbox,state,collect,binding,source_budget_bytes=1000,source_max_bytes=6000)
    assert result['state']=='complete' and not result['source_group_complete']
    assert seen==[text]
    inputs=json.loads((state/'batch-2.json').read_text())['inputs']['source_window']
    assert 1000 < inputs['used_bytes'] == inputs['budget_bytes'] < 6000
    assert process_once(memory,inbox,state,collect,binding,source_budget_bytes=1000,
                        source_max_bytes=6000)['source_group_complete']
    assert seen==[text,'Next window']


def test_retained_lookup_survives_window_upgrade_and_does_not_repeat_search(setup, monkeypatch):
    import portable_producer
    import selection_navigation
    memory,inbox,state,_,binding,_,raw=setup
    process_once(memory,inbox,state,omitted,binding)
    inbox.observe('session-a',{'hook_event_name':'Stop'},raw+message('A correction.','correction'))
    calls=[]
    searches=[]
    monkeypatch.setattr(selection_navigation,'_lookup',
                        lambda *a: searches.append(True) or dict(status='no_match'))
    def proposer(request,path):
        source=json.loads(request['messages'][1]['content'])['sources']
        calls.append(request)
        if len(calls)==1:
            return dict(selection=dict(outcome='lookup',requests=[
                dict(action='search',record_uid='',query='encounter',offset=0,expected_revision=0),
                dict(action='source_before',record_uid=source[0]['id'],query='',offset=0,expected_revision=0),
            ]))
        assert [s['status'] for s in source]==['earlier_context','new']
        return omitted(request,path)
    old=portable_producer.COMPATIBLE_WINDOW_PREDECESSOR
    with monkeypatch.context() as patch:
        patch.setattr(portable_producer,'_code_hash',lambda: old)
        result=process_once(memory,inbox,state,proposer,binding,source_budget_bytes=500)
    assert result['state']=='pending'
    assert result['minimum_required_bytes']>500 and len(calls)==1 and not searches
    result=process_once(memory,inbox,state,proposer,binding,source_budget_bytes=500,source_max_bytes=2000)
    assert result['state']=='complete' and len(calls)==2 and len(searches)==1
    job=json.loads((state/'batch-2.json').read_text())
    assert job['code_hash']==old


def test_oversized_utf8_dependency_progress_reuses_commit_and_preserves_ranges(setup):
    from capture_inbox import sha
    from capturectl import wire
    from codex_projection import load_learning

    memory,inbox,state,_,binding,_,raw=setup
    # A separate completed observation must not be re-evaluated after paging.
    process_once(memory,inbox,state,omitted,binding)
    opener = 'Lámpara de Ada.\n' + ('Conversación 🕯️ con café y comillas "\\":\n' * 4200) + 'Fin del informe.'
    end = dict(type='response_item',payload=dict(type='message',role='assistant',content=[
        dict(type='output_text',text='Confirmamos el próximo ensayo.')]))
    captured = raw + message(opener,'large') + (json.dumps(end)+'\n').encode()
    inbox.observe('session-a',{'hook_event_name':'Stop'},captured)
    observed, seen, chooser = [], set(), []

    def propose(request,path):
        packet=json.loads(request['messages'][1]['content'])
        sources=packet['sources']
        assert len(wire(sources).encode()) <= 128000
        fresh=[b for b in sources if b['status']=='new']
        assert not seen.intersection(b['id'] for b in fresh)
        seen.update(b['id'] for b in fresh)
        observed.extend(b for b in fresh if 'source_range' in b)
        first=next((b for b in fresh if b['content'].startswith('Lámpara de Ada.')),None)
        if first:
            chooser.append(first)
            return dict(selection=dict(outcome='applied',reason='Fictional finding',records=[
                dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account',key='lamp',operation='add',shelf='episodes',title='Lámpara de Ada.',source_ids=[first['id']])],links=[]))
        dependent=next((b for b in fresh if 'paged_dependencies' in b),None)
        if dependent:
            tail=next(b for b in sources if b['id'] in dependent['dependencies'])
            assert tail['source_range']['end_byte']==len(opener.encode())
            assert tail['content'].endswith('Fin del informe.')
            return dict(selection=dict(outcome='applied',reason='Fictional reply with its source',records=[
                dict(kind='experience',why_durable='it shapes the shared story',corrects='the earlier account',key='test',operation='add',shelf='episodes',title='Confirmamos el próximo ensayo.',
                     source_ids=[tail['id'],dependent['id']])],links=[]))
        return omitted(request,path)

    def crash(point):
        if point=='after_canon_commit':
            raise RuntimeError('interrupted after paged commit')

    def run(**kw):
        return process_once(memory,inbox,state,propose,binding,source_budget_bytes=64000,
                            source_max_bytes=128000,source_page_bytes=16000,**kw)

    with pytest.raises(RuntimeError,match='interrupted after paged commit'):
        run(_fault=crash)
    old_seen=set(seen)
    result=run()
    assert not result['proposer_invoked'] and seen==old_seen
    evidence=json.loads(load_learning(memory,result['artifact_id'])['source-evidence.json'])
    assert evidence['excerpts'][0]['source_range']==chooser[0]['source_range']
    assert json.loads((state/'index.json').read_text())['after']==1
    for _ in range(12):
        if result['source_group_complete']:
            break
        result=run()
    assert result['source_group_complete'] and result['processed_through']==2
    assert b''.join(page['content'].encode() for page in observed)==opener.encode()
    assert all(page['source_range']['range_sha256']==sha(page['content'].encode())
               and page['source_range']['capture_sha256']==sha(captured)
               and page['source_range']['capture_revision']==2 for page in observed)
    assert inbox.restore(2)==captured
    assert run()['state']=='idle'
    with memory.connect() as con:
        assert con.execute('SELECT count(*) FROM chapters').fetchone()[0]==2
        assert con.execute('SELECT count(*) FROM native_learning_artifacts').fetchone()[0]==2


def test_paged_causal_citation_requires_visible_evidence():
    from source_pages import expand, validate_citations
    from source_windows import ContextReader
    groups, _ = expand({'s':[block('opener','A'*12000),block('response','Correction',dependencies=['opener'])]},
                       {'s':{'revision':2,'sha256':'fixture'}},4096)
    *pages,response=groups['s']
    with pytest.raises(ValueError,match='requires a supplied citation'):
        validate_citations({'records':[{'source_ids':['response', 'opener']}]},[pages[-1], response])
    reader=ContextReader(groups,10000)
    prior=reader.before(pages[-1]['id'],{pages[-1]['id']})
    assert prior['sources'][0]['id']==pages[-2]['id']
    validate_citations({'records':[{'source_ids':['response',pages[-2]['id']]}]},
                       [pages[-2], response])


def test_rereading_a_page_keeps_complete_evidence_for_the_same_revision():
    from selection_navigation import _lookup

    class Reader:
        revision = 1

        def call(self, request):
            offset = request['offset']
            return dict(status='ok', record=dict(record_uid='original', revision=self.revision),
                        raw='First ' if offset == 0 else 'last.', next_offset=6 if offset == 0 else None)

    reader = Reader()
    state = dict(canon=[], partial={})
    request = dict(action='read', record_uid='original', query='', offset=0, expected_revision=1)
    _lookup(reader, request, state)
    _lookup(reader, dict(request, offset=6), state)
    original = dict(record_uid='original', revision=1, raw='First last.')
    assert state['canon'] == [original]

    assert _lookup(reader, request, state)['next_offset'] == 6
    assert state == dict(canon=[original], partial={})

    reader.revision = 2
    assert _lookup(reader, request, state)['status'] == 'revision_changed'
    _lookup(reader, dict(request, expected_revision=2), state)
    assert not state['canon']
    _lookup(reader, dict(request, offset=6, expected_revision=2), state)
    assert state == dict(canon=[dict(original, revision=2)], partial={})


def test_repeated_completed_reads_lead_to_a_final_selection_contract():
    import portable_capture
    import selection_navigation

    read = dict(action='read', record_uid='original', query='', offset=0, expected_revision=1)
    step = dict(proposal=dict(selection=dict(outcome='lookup', requests=[read])),
                results=[dict(status='ok')])
    original = dict(record_uid='original', revision=1, raw='Original evidence.')
    job = dict(inputs=dict(sources=[], context={}),
               navigation=dict(canon=[original], steps=[step, step]))
    assert selection_navigation.request_for(job)['response_schema'] == selection_navigation.response_schema()

    job['navigation']['steps'].append(step)
    request = selection_navigation.request_for(job)
    assert request['response_schema'] == portable_capture.block_schema()
    assert json.loads(request['messages'][1]['content'])['current_canon'] == [original]
    assert len(request['messages']) == 2

    job['navigation']['canon'] = [dict(original, revision=2)]
    assert selection_navigation.request_for(job)['response_schema'] == selection_navigation.response_schema()


def test_distinct_lookup_rounds_reach_a_final_selection_across_resumes():
    import portable_capture
    import selection_navigation

    source = dict(id='source', content='New source evidence.', status='new')
    original = dict(record_uid='original', revision=1, raw='Verified original.')
    steps = [
        dict(proposal=dict(selection=dict(outcome='lookup', requests=[dict(action='search', query=f'query {i}')])),
             results=[dict(status='ok', results=[])])
        for i in range(32)
    ]
    job = dict(inputs=dict(sources=[source], context={}),
               navigation=dict(canon=[original], steps=steps[:-1]))
    assert selection_navigation.request_for(job)['response_schema'] == selection_navigation.response_schema()

    job['navigation']['steps'].append(steps[-1])
    packet = selection_navigation.request_for(job)
    assert packet['response_schema'] == portable_capture.block_schema()
    evidence = json.loads(packet['messages'][1]['content'])
    assert evidence['current_canon'] == [original]
    assert evidence['sources'] == [source]
    assert 'defer and state what is missing' in packet['messages'][0]['content']


def test_paged_navigation_reports_unread_context_without_repeating_the_lookup(setup, monkeypatch):
    import portable_capture
    import selection_navigation

    memory, _, state, _, binding, _, _ = setup
    source = dict(id='anchor', content='Later source page', status='new')
    job = dict(inputs=dict(sources=[source], context=binding, source_window=dict(paging=True)))
    calls = []

    class EarlierPage:
        budget_bytes = 100

        def before(self, anchor, known):
            assert anchor == 'anchor' and known == {'anchor'}
            return dict(status='ok', sources=[dict(id='earlier', content='x' * 500)])

    def choose(request, dirname):
        calls.append(request)
        if len(calls) == 1:
            return dict(selection=dict(outcome='lookup', requests=[
                dict(action='source_before', query='', record_uid='anchor',
                     offset=0, expected_revision=0),
                dict(action='search', query='example', record_uid='',
                     offset=0, expected_revision=0),
            ]))
        assert request['response_schema'] == portable_capture.block_schema()
        notice = json.loads(request['messages'][-1]['content'])
        assert notice['unread_source_requests'][0]['anchor'] == 'anchor'
        assert 'not read' in notice['source_limit_instruction']
        assert [message['role'] for message in request['messages']] == ['system', 'user']
        from codex_memory_provider import command
        native = dict(request, format='dmk-fictional-bounded-memory-operation/v1',
                      source_scope='fictional', model='gpt-6.2-sol', phase='capture',
                      output_token_limit=64, reasoning_effort='low', fresh_context=True,
                      native_memory_allowed=False, tools_allowed=False)
        _, rendered = command(native, state/'catalog.json', state, state)
        assert json.loads(rendered)['unread_source_requests'] == notice['unread_source_requests']
        return dict(selection=dict(outcome='deferred', reason='A required range is unread.',
                                   records=[], links=[]))

    def unexpected_search(*args):
        pytest.fail('a sibling search must not run when required source was refused')

    monkeypatch.setattr(selection_navigation, '_lookup', unexpected_search)
    result, used = selection_navigation.advance(job, state/'pending.json', state/'dispatch', choose,
        database=memory.DB_PATH, backend=memory, source_reader=EarlierPage(), steps=1)
    assert result is None and used == 1
    assert job['navigation']['steps'][0]['results'][0]['status'] == 'source_context_budget_exceeded'
    assert selection_navigation.effective_sources(job) == [source]

    result, used = selection_navigation.advance(job, state/'pending.json', state/'dispatch', choose,
        database=memory.DB_PATH, backend=memory, source_reader=EarlierPage(), steps=1)
    assert result['selection']['outcome'] == 'deferred' and used == 1 and len(calls) == 2

    job.update(proposal=result, state='proposed')
    retained = list(job['navigation']['steps'])
    required = selection_navigation.deferred_source_limit(job)
    selection_navigation.resume_deferred_source(job, state/'pending.json', required-1)
    assert job['proposal'] == result
    selection_navigation.resume_deferred_source(job, state/'pending.json', required)
    assert job['state'] == 'prepared' and 'proposal' not in job
    assert job['navigation']['source_limit_recoveries'][0]['responses'] == retained
    assert job['navigation']['steps'][0]['proposal'] == retained[0]['proposal']
    assert 'results' not in job['navigation']['steps'][0]

    page = EarlierPage()
    page.budget_bytes = required
    page.order = lambda sources: [item['id'] for item in sources]
    monkeypatch.setattr(selection_navigation, '_lookup', lambda *_args: {'status': 'ok'})

    def finish(request, _directory):
        evidence = json.loads(request['messages'][1]['content'])
        assert {item['id'] for item in evidence['sources']} == {'anchor', 'earlier'}
        assert 'unread_source_requests' not in evidence
        return dict(selection=dict(outcome='omitted', reason='Review complete.', records=[], links=[]))

    after, used = selection_navigation.advance(job, state/'pending.json', state/'dispatch', finish,
        database=memory.DB_PATH, backend=memory, source_reader=page, steps=1)
    assert after['selection']['outcome'] == 'omitted' and used == 1
