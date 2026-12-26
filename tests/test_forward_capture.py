"""Forward coverage across old/new sessions, bounded reads and recovery."""
import hashlib
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

SCRIPTS=Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(SCRIPTS))
from capture_inbox import Inbox
from codex_hook_capture import capture
from forward_capture import activate, set_enabled
from portable_capture import codex_sources


def test_capture_recovers_interrupted_sqlite_write(context):
    """A killed writer leaves a hot journal; the next hook must recover it."""
    import sqlite3
    import subprocess
    b, f, e = context
    with sqlite3.connect(b['inbox']) as con:
        con.execute('CREATE TABLE crash_fixture(value BLOB)')
        con.execute('INSERT INTO crash_fixture VALUES(zeroblob(200000))')
    child = subprocess.run([sys.executable, '-c', '''
import os, sqlite3, sys
con = sqlite3.connect(sys.argv[1])
con.execute('PRAGMA cache_size=1')
con.execute('BEGIN IMMEDIATE')
con.execute('UPDATE crash_fixture SET value=randomblob(200000)')
os._exit(7)
''', b['inbox']], check=False)
    assert child.returncode == 7
    # Establish the precise failure, rather than merely creating a journal file.
    with sqlite3.connect(Path(b['inbox']).as_uri()+'?mode=ro', uri=True) as con:
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            con.execute('SELECT value FROM forward_policy').fetchone()
    append(f, turn('after-crash', 'Remember the recovered turn.'))
    result = capture(b, e)
    assert result['capture_complete']
    inbox = Inbox(b['inbox'], b)
    assert b'Remember the recovered turn.' in inbox.restore(result['revisions'][0])
    with inbox.connect() as con:
        assert con.execute('SELECT value=zeroblob(200000) FROM crash_fixture').fetchone()[0]
        assert con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        count = con.execute('SELECT count(*) FROM revisions').fetchone()[0]
    assert capture(b, e)['capture_complete']
    with inbox.connect() as con:
        assert con.execute('SELECT count(*) FROM revisions').fetchone()[0] == count


def line(kind,payload):
    return (json.dumps(dict(type=kind,payload=payload))+'\n').encode()


def turn(name,text):
    return line('event_msg',dict(type='task_started',turn_id=name))+line('turn_context',dict(turn_id=name,cwd='/work'))+line('response_item',dict(type='message',role='user',content=[dict(type='input_text',text=text)]))


@pytest.fixture
def context(tmp_path):
    root=tmp_path/'sources';root.mkdir()
    b=dict(schema='dmk.codex-hook-binding/v2',subject='fixture:ilex',source_instance='fixture:desk',source_root=str(root),allowed_cwds=['/work'],inbox=str(tmp_path/'inbox.sqlite'),max_source_bytes=2048,sessions_started_at_or_after='2026-10-13T00:00:00Z')
    f=root/'old.jsonl';f.write_bytes(line('session_meta',dict(id='old',cwd='/old',timestamp='2026-01-01T00:00:00Z'))+turn('past','Do not import this old story.'))
    e=dict(hook_event_name='Stop',session_id='old',cwd='/work',transcript_path=str(f))
    activate(b,tmp_path/'before.sqlite')
    return b,f,e


def append(f,data):
    with f.open('ab') as s:s.write(data)


def test_old_session_keeps_new_turns_and_exact_provenance(context):
    b,f,e=context;boundary=f.stat().st_size
    append(f,line('response_item',dict(type='message',role='assistant',content=[dict(type='output_text',text='Old in-flight turn ending.')])) )
    first=capture(b,e);assert first['capture_complete'] and first['awaiting_new_turn']
    raw=turn('new','Jo proposed a reversible clamp.');start=f.stat().st_size;append(f,raw)
    result=capture(b,e);assert result['capture_complete']
    inbox=Inbox(b['inbox'],b);snapshot=inbox.restore(result['revisions'][0]);assert snapshot.endswith(raw) and b'old story' not in snapshot and b'in-flight' not in snapshot
    with inbox.connect() as con:
        r=con.execute('SELECT * FROM forward_ranges').fetchone();assert (r['file_start'],r['file_end'])==(start,f.stat().st_size)
    f.unlink();assert inbox.restore(result['revisions'][0])==snapshot
    assert boundary<start


def test_closed_turn_without_scope_does_not_block_a_later_selected_turn(context):
    b, f, e = context
    start = f.stat().st_size
    unverified = (
        line('event_msg', dict(type='task_started', turn_id='unverified'))
        + line('response_item', dict(type='message', role='user', content=[]))
    )
    append(f, unverified)
    pending = capture(b, e)
    assert pending['source_offset'] == start
    assert not pending['capture_complete']
    end = line('event_msg', dict(type='task_complete', turn_id='unverified'))
    selected = turn('selected', 'Recall this later contribution.')
    append(f, end + selected)

    def crash(point):
        if point == 'before_commit':
            raise RuntimeError('interrupted')

    with pytest.raises(RuntimeError):
        capture(b, e, _fault=crash)
    recovered = capture(b, e)
    assert recovered['source_offset'] == f.stat().st_size
    assert recovered['error'] == 'session_scope_unverified'
    assert not recovered['capture_complete']
    inbox = Inbox(b['inbox'], b)
    assert inbox.restore(recovered['revisions'][0]).endswith(selected)
    assert capture(b, e)['revisions'] == []
    with inbox.connect() as con:
        gaps = con.execute(
            'SELECT turn_id,file_start,file_end,delta_sha256 FROM forward_scope_gaps'
        ).fetchall()
        assert [tuple(gap) for gap in gaps] == [
            ('unverified', start, start + len(unverified + end),
             hashlib.sha256(unverified + end).hexdigest())
        ]
        assert con.execute('SELECT count(*) FROM forward_ranges').fetchone()[0] == 1


def test_large_old_source_reads_only_unread_suffix(context):
    b,f,e=context
    # A second old file exists before a separate activation; its old body is never parsed.
    set_enabled(b,False)
    b={**b,'inbox':str(f.parent.parent/'large.sqlite')}
    with f.open('r+b') as s:s.truncate(70*1024*1024);s.seek(-1,2);s.write(b'\n')
    activate(b,f.parent.parent/'large-before.sqlite');append(f,turn('new','Recent contribution.'))
    assert capture(b,e)['capture_complete']
    with Inbox(b['inbox'],b).connect() as con:
        assert con.execute('select sum(length(delta)) from revisions').fetchone()[0]<2048


def test_new_sessions_and_current_working_directory(context):
    b,f,e=context
    new=f.with_name('new.jsonl');new.write_bytes(line('session_meta',dict(id='new',cwd='/different-original',timestamp=datetime.now(timezone.utc).isoformat()))+turn('fresh','New session report.'))
    assert capture(b,{**e,'session_id':'new','transcript_path':str(new)})['capture_complete']
    assert capture(b,{**e,'cwd':'/unselected'})['skipped']
    moved=f.with_name('moved.jsonl');moved.write_bytes(f.read_bytes())
    assert capture(b,{**e,'transcript_path':str(moved)})['error']=='session_scope_unverified'


@pytest.mark.parametrize('point',['before_commit','after_commit'])
def test_transaction_replay_preserves_one_range(context,point):
    b,f,e=context;append(f,turn('one','One contribution.'))
    def crash(at):
        if at==point:raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):capture(b,e,_fault=crash)
    assert capture(b,e)['capture_complete']
    with Inbox(b['inbox'],b).connect() as con:
        assert con.execute('select count(*) from observations').fetchone()[0]==1
        assert con.execute('select count(*) from forward_ranges').fetchone()[0]==1


def test_concurrent_hooks_do_not_duplicate(context):
    b,f,e=context;append(f,turn('one','Concurrent contribution.'))
    with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda _:capture(b,e),range(8)))
    assert all(r['capture_complete'] for r in results)
    assert sum(len(r['revisions']) for r in results)==1


def test_bounded_catchup_keeps_tool_dependencies(context):
    b,f,e=context
    data=turn('long','A long useful work session.')+line('response_item',dict(type='function_call',name='test',call_id='call-1',arguments='{}'))
    data+=b''.join(line('event_msg',dict(type='item_completed',padding='x'*180)) for _ in range(30))
    data+=line('response_item',dict(type='function_call_output',call_id='call-1',output='The action failed: device disconnected.'))
    append(f,data);results=[]
    for _ in range(10):
        result=capture(b,e);results.append(result)
        if result['capture_complete']:break
    assert len(results)>1 and results[-1]['capture_complete']
    assert all(r['error']=='capture_deferred' for r in results[:-1])
    inbox=Inbox(b['inbox'],b)
    with inbox.connect() as con:rows=con.execute('select source,revision from heads').fetchall()
    assert len(rows)==1
    normalized=codex_sources(inbox.restore(rows[0]['revision']),source=rows[0]['source'])
    assert not normalized['unsupported']
    assert normalized['sources'][-1]['dependencies']


def test_indivisible_record_uses_its_own_bounded_read(context):
    b, f, e = context
    b = dict(b, inbox=str(f.parent.parent / 'elastic.sqlite'))
    activate(b, f.parent.parent / 'before-elastic.sqlite', read_budget_bytes=512)
    started = turn('one', 'Keep the resulting action.')
    oversized = line('response_item', dict(type='message', role='user',
                                           content=[dict(type='input_text', text='π' * 160)]))
    tail = line('event_msg', dict(type='task_complete', turn_id='one'))
    assert 512 < len(oversized) < b['max_source_bytes']
    start = f.stat().st_size
    append(f, started + oversized + tail)
    assert capture(b, e)['source_offset'] == start+len(started)
    assert capture(b, e)['source_offset'] == start+len(started+oversized)
    final = capture(b, e)
    assert final['capture_complete']
    assert Inbox(b['inbox'], b).restore(final['revisions'][0]).endswith(started + oversized + tail)
    assert not capture(b, e)['revisions']
    append(f, line('response_item', dict(type='message', role='user', content=['x' * 3000])))
    assert capture(b, e)['error'] == 'source_exceeds_capture_limit'
    with Inbox(b['inbox'], b).connect() as con:
        cursor = json.loads(con.execute('SELECT value FROM forward_cursors').fetchone()[0])
    assert cursor['offset'] == final['source_offset']


def test_pause_resume_preserves_cursor_and_does_not_fallback(context):
    b,f,e=context;append(f,turn('one','First.'));first=capture(b,e)
    set_enabled(b,False);append(f,turn('two','Second.'));assert not capture(b,e)['capture_complete']
    set_enabled(b,True);second=capture(b,e);assert second['capture_complete']
    assert len(first['revisions'])==len(second['revisions'])==1
    assert capture(b,e)['revisions']==[]


@pytest.mark.parametrize('change',['truncate','replace','boundary'])
def test_changed_source_is_visible_without_advancing(context,change):
    b,f,e=context;append(f,turn('one','First.'));capture(b,e)
    if change=='truncate':f.write_bytes(f.read_bytes().split(b'\n',1)[0]+b'\n')
    elif change=='replace':
        copy=f.with_suffix('.swap');copy.write_bytes(f.read_bytes());copy.replace(f)
    else:
        with f.open('r+b') as s:s.seek(-2,2);s.write(b'x')
    assert capture(b,e)['error']=='source_changed_during_capture'
    with Inbox(b['inbox'],b).connect() as con:assert con.execute('select count(*) from observations').fetchone()[0]==1


def test_partial_record_and_oversized_single_record_are_visible(context):
    b,f,e=context;raw=turn('one','Incomplete now, complete later.')
    append(f,raw[:-3]);r=capture(b,e);assert not r['capture_complete']
    append(f,raw[-3:]);assert capture(b,e)['capture_complete']
    append(f,b'x'*4096);assert capture(b,e)['error']=='source_exceeds_capture_limit'


def test_legacy_pending_stream_is_preserved(tmp_path):
    root=tmp_path/'sources';root.mkdir();f=root/'session.jsonl'
    b=dict(schema='dmk.codex-hook-binding/v2',subject='fixture:ilex',source_instance='fixture:desk',source_root=str(root),allowed_cwds=['/work'],inbox=str(tmp_path/'inbox.sqlite'),max_source_bytes=2048,sessions_started_at_or_after='2026-10-13T00:00:00Z')
    f.write_bytes(line('session_meta',dict(id='existing',cwd='/work',timestamp='2026-10-14T00:00:00Z'))+turn('before','Already selected.'))
    e=dict(hook_event_name='Stop',session_id='existing',cwd='/work',transcript_path=str(f));prior=capture(b,e)
    activate(b,tmp_path/'before.sqlite');append(f,turn('after','New turn.'));assert capture(b,e)['capture_complete']
    inbox=Inbox(b['inbox'],b);assert b'Already selected.' in inbox.restore(prior['revision'])
    assert len(inbox.observations())==2


def test_existing_producer_accepts_segments_without_duplicate_learning(context,tmp_path,monkeypatch):
    from portable_producer import process_once
    b,f,e=context;append(f,turn('new','Mara proposed a better clamp, still untested.'));capture(b,e)
    monkeypatch.setenv('DMK_AGENT_MEMORY_BASE',str(tmp_path/'canon'));monkeypatch.setenv('DMK_DB_PATH',str(tmp_path/'canon/library.db'))
    spec=importlib.util.spec_from_file_location('forward_test_memory',SCRIPTS/'memoryctl.py');memory=importlib.util.module_from_spec(spec);spec.loader.exec_module(memory);memory.init_db()
    calls=[]
    def propose(request,path):
        sources=json.loads(request['messages'][1]['content'])['sources'];calls.append(sources)
        assert all('old story' not in s['content'] for s in sources)
        return {'selection':dict(outcome='applied',reason='Significant proposal',records=[dict(key='mara',operation='add',shelf='episodes',title='Mara',source_ids=[sources[0]['id']],kind='experience',why_durable='an untested proposal shapes later work')],links=[])}
    inbox=Inbox(b['inbox'],b);state=tmp_path/'processor'
    result=process_once(memory,inbox,state,propose,b,retrieval='lexical')
    assert result['state']=='complete',result
    assert capture(b,e)['revisions']==[]
    assert process_once(memory,inbox,state,propose,b,retrieval='lexical')['state']=='idle'
    assert len(calls)==1


def test_unselected_intervening_turn_is_not_imported(context):
    b,f,e=context
    append(f,turn('unselected','PRIVATE elsewhere').replace(b'"cwd": "/work"',b'"cwd": "/elsewhere"'))
    append(f,turn('selected','Allowed report.'))
    result=capture(b,e);assert result['capture_complete']
    inbox=Inbox(b['inbox'],b)
    assert len(result['revisions'])==1
    assert b'PRIVATE' not in inbox.restore(result['revisions'][0])


def test_turn_scope_can_arrive_after_an_early_hook(context):
    b,f,e=context
    append(f,line('event_msg',dict(type='task_started',turn_id='new')))
    first=capture(b,e);assert not first['capture_complete'] and not first['revisions']
    append(f,line('turn_context',dict(turn_id='new',cwd='/work')))
    append(f,line('response_item',dict(type='message',role='user',content=[dict(type='input_text',text='Now scoped.')])))
    assert capture(b,e)['capture_complete']


def test_explicit_history_drains_one_existing_session_in_bounded_windows(tmp_path):
    root = tmp_path/'sources'
    root.mkdir()
    selected = '01234567-89ab-cdef-0123-456789abcdef'
    binding = dict(schema='dmk.codex-hook-binding/v2', subject='fixture:ilex',
                   source_instance='fixture:desk', source_root=str(root),
                   allowed_cwds=['/work'], inbox=str(tmp_path/'inbox.sqlite'),
                   max_source_bytes=1024, sessions_started_at_or_after='2026-10-13T00:00:00Z')
    with pytest.raises(ValueError, match='one exact native session'):
        activate(binding, tmp_path/'before.sqlite', include_selected_history=True)
    binding['selected_session_id'] = selected
    f = root/f'rollout-{selected}.jsonl'
    header = line('session_meta', dict(id=selected, cwd='/work', timestamp='2026-10-14T00:00:00Z'))
    turns = [turn(str(i), f'Selected experience {i}. ' + 'x'*100) for i in range(8)]
    f.write_bytes(header+b''.join(turns))
    (root/'elsewhere.jsonl').write_bytes(b'unrelated data')
    result = activate(binding, tmp_path/'before.sqlite', read_budget_bytes=600,
                      include_selected_history=True)
    assert result['baseline_files'] == 1 and result['selected_history'] is True
    payload = dict(hook_event_name='Stop', session_id=selected, cwd='/work',
                   transcript_path=str(f))
    first = capture(binding, payload)
    assert not first['capture_complete'] and first['remaining_bytes'] > 0
    for _ in range(12):
        if capture(binding, payload)['capture_complete']:
            break
    else:
        pytest.fail('selected history did not drain')
    inbox = Inbox(binding['inbox'], binding)
    with inbox.connect() as conn:
        rows = conn.execute('SELECT revision FROM heads ORDER BY revision').fetchall()
    assert [inbox.restore(row['revision']) for row in rows] == [header+raw for raw in turns]
    assert capture(binding, payload)['revisions'] == []


def small_budget(context, tmp_path):
    b, f, e = context
    set_enabled(b, False)
    b = {**b, 'inbox': str(tmp_path / 'small.sqlite')}
    activate(b, tmp_path / 'small-before.sqlite', read_budget_bytes=256)
    return b, f, e


def test_turn_prefix_beyond_one_batch_widens_the_read_until_its_context(context, tmp_path):
    """A compaction before turn_context must not strand the cursor forever."""
    b, f, e = small_budget(context, tmp_path)
    start = f.stat().st_size
    prefix = line('event_msg', dict(type='task_started', turn_id='large')) + b''.join(
        line('compacted', dict(message='x' * 200)) for _ in range(4))
    assert 256 < len(prefix) < b['max_source_bytes']
    raw = (prefix + line('turn_context', dict(turn_id='large', cwd='/work'))
           + line('response_item', dict(type='message', role='user', content=[]))
           + line('event_msg', dict(type='task_complete', turn_id='large')))
    append(f, raw + turn('next', 'A later turn.'))
    result = capture(b, e)
    assert result['revisions'] and result['source_offset'] > start + len(prefix)
    for _ in range(8):
        if result['capture_complete']:
            break
        result = capture(b, e)
    assert result['capture_complete'] and result['source_offset'] == f.stat().st_size
    inbox = Inbox(b['inbox'], b)
    with inbox.connect() as con:
        ranges = [tuple(r) for r in con.execute(
            'SELECT file_start, file_end FROM forward_ranges ORDER BY file_start')]
    assert ranges[0] == (start, start + len(raw))


def test_turn_prefix_beyond_the_binding_bound_stays_visible(context, tmp_path):
    b, f, e = small_budget(context, tmp_path)
    start = f.stat().st_size
    append(f, line('event_msg', dict(type='task_started', turn_id='huge')) + b''.join(
        line('compacted', dict(message='x' * 200)) for _ in range(12)))
    result = capture(b, e)
    assert result['error'] == 'source_exceeds_capture_limit' and not result['capture_complete']
    with Inbox(b['inbox'], b).connect() as con:
        cursor = con.execute('SELECT value FROM forward_cursors').fetchone()
    assert cursor is None or json.loads(cursor[0])['offset'] == start
