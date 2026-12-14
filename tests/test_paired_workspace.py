"""The same paired conversation can follow an explicit Gateway workspace move."""
import json
import sqlite3

import pytest

import codex_hook_capture
import paired_sleep
import sleep_triage
from capture_inbox import Inbox, sha, wire
from tests.test_forward_capture import append, line
from tests.test_sleep_triage import fake_decisions

NATIVE = '00839024-0abc-410c-8001-3eecbe2ab250'
OLD, MOVED = '/work/garden', '/topics/garden--501-77'


def turn(name, text, cwd):
    return (line('event_msg', dict(type='task_started', turn_id=name))
            + line('turn_context', dict(turn_id=name, cwd=cwd))
            + line('response_item', dict(type='message', role='user',
                                         content=[dict(type='input_text', text=text)])))


def entry(text):
    meta = dict(author=None, authorized_human=501, original_human_author=501)
    return ('[Interaction controller]\nTransport provenance: ' + json.dumps(meta)
            + '\nCurrent attributed input:\n' + text + '\n\nReturn your answer followed by <daimon-result>')


@pytest.fixture
def paired(tmp_path, monkeypatch):
    journal = tmp_path/'sessions'
    journal.mkdir()
    source = journal/f'rollout-2026-11-26-{NATIVE}.jsonl'
    source.write_bytes(line('session_meta', dict(id=NATIVE, cwd=OLD, timestamp='2026-10-13T00:00:00Z'))
                       + turn('old', 'Pre-authorization transcript.', OLD))
    native, gateway = tmp_path/'native.sqlite', tmp_path/'gateway.sqlite'
    with sqlite3.connect(native) as con:
        con.execute('create table threads(id, rollout_path, cwd, archived)')
        con.execute('insert into threads values(?,?,?,0)', (NATIVE, str(source), OLD))
    with sqlite3.connect(gateway) as con:
        con.executescript('create table sessions(id integer primary key,creator_user_id,chat_id,thread_id,'
                          'force_fresh_thread,codex_thread_id);'
                          'create table users(tg_user_id,allowed); insert into users values(501,1);'
                          'insert into users values(502,1)')
        con.execute('insert into sessions values(1,501,501,1,0,?)', (NATIVE,))
    root = tmp_path/'sleep'
    root.mkdir(mode=0o700)
    profile = dict(source_root=str(journal), native_db=str(native), conversation_db=str(gateway),
                   being_ref='fictional-being', body_ref='fictional-body')
    paired_sleep.enroll(profile, root)
    observed = []

    def decide(request, **kwargs):
        observed.append(request.data)
        return fake_decisions(request, **kwargs)

    real_run = sleep_triage.run
    monkeypatch.setenv('DMK_DECISIONS_API_KEY', 'fictional')
    monkeypatch.setattr(sleep_triage, 'run', lambda *a, **kw: real_run(*a, **kw, opener=decide))
    return profile, root, source, native, gateway, observed


def move(native, cwd=MOVED):
    with sqlite3.connect(native) as con:
        con.execute('update threads set cwd=?', (cwd,))


def saved(root):
    return json.loads((root/'binding.json').read_text())


def workspace_rows(binding):
    with sqlite3.connect(binding['inbox']) as con:
        if not con.execute("select 1 from sqlite_master where name='forward_workspaces'").fetchone():
            return []
        return [json.loads(value) for (value,) in con.execute('select value from forward_workspaces')]


def test_moved_workspace_resumes_the_same_conversation_without_losing_turns(paired):
    profile, root, source, native, _, observed = paired
    append(source, turn('before', entry('Renata came to visit.'), OLD))
    assert paired_sleep.run(profile, root)['triage']['classified_pages'] == 1
    enrolled = saved(root)
    binding = enrolled['binding']
    triage_owner = json.loads((root/'triage'/'cursor.json').read_text())['binding_sha256']

    move(native)
    append(source, turn('after', entry('We planted the fig tree by the gate.'), MOVED))
    assert paired_sleep.run(profile, root)['state'] == 'blocked'
    with pytest.raises(ValueError, match='explicit reconciliation'):
        paired_sleep.enroll(profile, root)
    with pytest.raises(ValueError, match='bounded explicit reason'):
        paired_sleep.reselect_workspace(profile, root, reason=' ')

    receipt = paired_sleep.reselect_workspace(profile, root, reason='Gateway moved the topic workspace')
    assert receipt['reselected'] and (receipt['previous_cwd'], receipt['cwd']) == (OLD, MOVED)
    assert receipt['verified_ranges'] >= 1 and receipt['passed_over_bytes'] == 0
    assert receipt['model_calls'] == 0
    current = saved(root)
    # The inbox binding, its owner hash and every derived cursor stay unchanged.
    assert current['binding'] == binding and current['cwd'] == MOVED
    assert current['workspace_reselections'] == [receipt['receipt_sha256']]
    Inbox(binding['inbox'], binding)
    row, = workspace_rows(binding)
    assert row['previous_cwd'] == OLD and row['cwd'] == MOVED and row['source'] == NATIVE
    assert row['binding_sha256'] == sha(wire(binding).encode()) == triage_owner
    assert row['reason'] == 'Gateway moved the topic workspace'
    paired_sleep.enroll(profile, root)
    assert paired_sleep.reselect_workspace(profile, root, reason='again')['reselected'] is False

    result = paired_sleep.run(profile, root)
    assert result['state'] == 'caught_up' and result['triage']['classified_pages'] == 1
    assert b'fig tree' in observed[-1]
    assert json.loads((root/'triage'/'cursor.json').read_text())['binding_sha256'] == triage_owner

    # Another session in the moved workspace stays outside the selection.
    other = dict(hook_event_name='Stop', session_id='5c5e4a2a-0000-4000-8000-000000000001',
                 cwd=MOVED, transcript_path=str(source))
    assert codex_hook_capture.capture(binding, other)['reason'] == 'unselected_working_directory'


@pytest.mark.parametrize('change', ['human', 'session', 'transcript', 'owner'])
def test_reselection_refuses_anything_but_the_working_directory(paired, tmp_path, change):
    profile, root, source, native, gateway, _ = paired
    before = (root/'binding.json').read_bytes()
    move(native)
    if change == 'human':
        with sqlite3.connect(gateway) as con:
            con.execute('update sessions set creator_user_id=502, chat_id=502')
        expected = 'paired human differs'
    elif change == 'session':
        replacement = '7b1d2a40-0000-4000-8000-000000000002'
        with sqlite3.connect(gateway) as con:
            con.execute('update sessions set codex_thread_id=?', (replacement,))
        with sqlite3.connect(native) as con:
            con.execute('insert into threads values(?,?,?,0)', (replacement, str(source), MOVED))
        expected = 'native session differs'
    elif change == 'transcript':
        copied = source.with_name('rollout-copy.jsonl')
        copied.write_bytes(source.read_bytes())
        with sqlite3.connect(native) as con:
            con.execute('update threads set rollout_path=?', (str(copied),))
        expected = 'native transcript differs'
    else:
        profile = dict(profile, being_ref='another-being')
        expected = 'owner has changed'
    with pytest.raises(ValueError, match=expected):
        paired_sleep.reselect_workspace(profile, root, reason='fictional move')
    assert (root/'binding.json').read_bytes() == before
    assert workspace_rows(json.loads(before)['binding']) == []


def test_reselection_refuses_when_a_moved_turn_was_already_passed_over(paired):
    profile, root, source, native, _, _ = paired
    binding = saved(root)['binding']
    payload = dict(hook_event_name='Stop', session_id=NATIVE, cwd=OLD, transcript_path=str(source))
    append(source, turn('kept', 'Kept in the enrolled workspace.', OLD)
           + turn('skipped', 'Ran in the moved workspace before reselection.', MOVED)
           + turn('later', 'Back in the enrolled workspace.', OLD))
    assert codex_hook_capture.capture(binding, payload)['capture_complete']
    move(native)
    with pytest.raises(ValueError, match='already passed over'):
        paired_sleep.reselect_workspace(profile, root, reason='fictional move')
    assert saved(root)['cwd'] == OLD and workspace_rows(binding) == []


def test_reselection_verifies_retained_ranges_and_completes_after_interruption(paired):
    profile, root, source, native, _, _ = paired
    binding = saved(root)['binding']
    payload = dict(hook_event_name='Stop', session_id=NATIVE, cwd=OLD, transcript_path=str(source))
    append(source, turn('kept', 'The lantern hangs in the shed.', OLD) + turn('next', 'Second.', OLD))
    assert codex_hook_capture.capture(binding, payload)['capture_complete']
    move(native)

    original = source.read_bytes()
    with source.open('r+b') as handle:
        handle.seek(original.index(b'lantern'))
        handle.write(b'LANTERN')
    with pytest.raises(ValueError, match='retained source range differs'):
        paired_sleep.reselect_workspace(profile, root, reason='fictional move')
    with source.open('r+b') as handle:
        handle.write(original)
    assert workspace_rows(binding) == []

    def interrupted():
        raise RuntimeError('interrupted after the inbox receipt')

    with pytest.raises(RuntimeError):
        paired_sleep.reselect_workspace(profile, root, reason='fictional move', _fault=interrupted)
    first, = workspace_rows(binding)
    assert saved(root)['cwd'] == OLD
    with pytest.raises(ValueError):
        paired_sleep.verified_binding(profile, saved(root))
    completed = paired_sleep.reselect_workspace(profile, root, reason='repeated')
    assert workspace_rows(binding) == [first] and completed['reselected']
    assert completed['receipt_sha256'] == sha(wire(first).encode())
    paired_sleep.verified_binding(profile, saved(root))

    # A later move back to the enrolled workspace is recorded the same way.
    move(native, OLD)
    back = paired_sleep.reselect_workspace(profile, root, reason='Gateway restored the workspace')
    assert back['previous_cwd'] == MOVED and back['cwd'] == OLD
    rows = workspace_rows(binding)
    assert rows[1]['previous_receipt_sha256'] == completed['receipt_sha256']
    paired_sleep.verified_binding(profile, saved(root))
