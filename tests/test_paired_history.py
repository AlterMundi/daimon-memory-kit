"""Gateway framing on the Codex path and bounded historical intake of a paired source."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

import paired_claude
import paired_sleep
import sleep_triage
from capture_inbox import Inbox
from forward_capture import activate
from codex_hook_capture import capture
from tests.test_forward_capture import append, line, turn
from tests.test_sleep_triage import fake_decisions

REF = 'c095b1da-26d2-4d2c-8eff-7c1ddaf5fa70'
ACCESS = ("\n\n[Controller access for this execution]\n\nLive controller fallback when the dynamic "
          "tool is absent: '/opt/daimon-app/bin/telecodex' --controller 'access.json'.")
FILES = ('\n[Retained original file attachments]\n[{"bytes":7495,"name":"logo.svg"}]\n'
         'These are original uploaded bytes.\n\n\nLocal files for this turn:\n- logo.svg -> /files/abc')


def frame(ref, body):
    return ('[Original conversation input]\n' + json.dumps(dict(input_ref=ref, questions_at_capture=0))
            + '\nController reference for this retained original; metadata is not human speech.\n\n' + body)


@pytest.mark.parametrize('rendered,original,files,expected', [
    ('Hola.', 'Hola.', False, True),
    ('Hola.' + ACCESS, 'Hola.', False, True),
    ('Hola.' + FILES, 'Hola.', True, True),
    ('Hola.' + FILES + ACCESS, 'Hola.', True, True),
    ('Hola.' + FILES, 'Hola.', False, False),
    ('Hola. Y algo más.' + ACCESS, 'Hola.', False, False),
    ('Hola.\n[Controller access for this execution]\n', 'Hola.', False, False),
    ('Hola.\n\n[Gateway resume context]\nmore', 'Hola.', False, False),
    ('Hol', 'Hola.', False, False),
])
def test_only_appended_gateway_blocks_follow_the_exact_original(rendered, original, files, expected):
    assert paired_sleep.gateway_framed(rendered, original, files=files) is expected


@pytest.fixture
def registry(tmp_path):
    db = sqlite3.connect(tmp_path/'owner.sqlite')
    db.executescript('''
    CREATE TABLE sessions (id, chat_id, thread_id);
    INSERT INTO sessions VALUES (1, 501, 1);
    CREATE TABLE turns (id, session_id, from_user_id, native_thread_id, status);
    INSERT INTO turns VALUES (1, 1, 501, 'native', 'completed');
    CREATE TABLE conversation_inputs (id, human_id, session_id, native_thread, phase,
                                      local_turn, retired, doc, created_at);
    ''')
    yield db
    db.close()


def add_original(db, ref, doc):
    db.execute("INSERT INTO conversation_inputs VALUES (?,501,1,'native','accepted',1,0,?,"
               "'2026-11-20T03:00:00+00:00')", (ref, json.dumps(doc)))


def resolve(db):
    def original(value, *, turn=None):
        return paired_sleep.gateway_original(db, (501, 501, 1), 'native', value, voice_transcripts=True)
    return original


def test_codex_original_followed_by_controller_access_reaches_triage(registry):
    words = 'Una vez traducido y corroborado, avisame cuando esté listo.'
    add_original(registry, REF, dict(text=words))
    page, = sleep_triage.pages_for(turn('t', frame(REF, words + ACCESS)), 'native', 'body',
                                   human_id=501, gateway_original=resolve(registry))
    item, = page
    assert item['text'] == words and item['original_input_ref'] == REF
    assert 'Controller access' not in json.dumps(page)
    # Changed human text before the Gateway block is still refused.
    assert resolve(registry)(frame(REF, words + ' Extra.' + ACCESS)) is None


def test_codex_original_with_retained_attachments_requires_retained_files(registry):
    words = 'le podés agregar un reborde blanco?\n'
    add_original(registry, REF, dict(text=words, files=[dict(name='logo.svg', size=7495)]))
    found = resolve(registry)(frame(REF, words + FILES))
    assert found['text'] == words and found['original_input_ref'] == REF
    other = '0c3a8a39-0d0e-4f73-9a4a-1d2b3c4d5e6f'
    add_original(registry, other, dict(text='Sin archivos.'))
    assert resolve(registry)(frame(other, 'Sin archivos.' + FILES)) is None


def test_committed_voice_followed_by_controller_access(registry):
    proof = dict(capture_id=REF, audio_sha256='a' * 64)
    add_original(registry, REF, dict(text='No me escuchás, ¿no?', voice=dict(transcription=proof)))
    typed = ('[Committed voice input]\nCapture: ' + REF + '\nAutomatic interpretation.\nProvenance: '
             + json.dumps(proof) + '\n\nNo me escuchás, ¿no?')
    found = resolve(registry)(frame(REF, typed + ACCESS))
    assert found['channel'] == 'human_voice_transcription' and found['text'] == 'No me escuchás, ¿no?'
    assert resolve(registry)(frame(REF, typed + ' Inventado.' + ACCESS)) is None


def test_claude_contextual_packet_with_device_reported_reference():
    body = ('[paired-human text]\n[Device-reported conversational context]\n'
            '{"focus":null,"input_ref":"' + REF + '","reply":{"context_only":true}}\n'
            'This is contextual source metadata, not a human destination.\n\n'
            '[Current input]\nFrom: DaimonApp web (desktop)\n'
            'por que no esta habilitado responder a la sesion de servidor?\n[end paired-human text]\n'
            'Gateway-provided context: {}')
    assert paired_claude.received(body, 'por que no esta habilitado responder a la sesion de servidor?')
    assert not paired_claude.received(body, 'por que no esta habilitado responder?')
    assert not paired_claude.received(body.replace('[Current input]\n', ''),
                                      'por que no esta habilitado responder a la sesion de servidor?')


def selected_source(tmp_path, turns):
    root = tmp_path/'sources'
    root.mkdir()
    selected = '01234567-89ab-cdef-0123-456789abcdef'
    f = root/f'rollout-{selected}.jsonl'
    header = line('session_meta', dict(id=selected, cwd='/work', timestamp='2026-10-14T00:00:00Z'))
    f.write_bytes(header + b''.join(turns))
    binding = dict(schema='hmk.codex-hook-binding/v2', subject='fixture:ilex',
                   source_instance='fixture:desk', source_root=str(root), allowed_cwds=['/work'],
                   inbox=str(tmp_path/'inbox.sqlite'), max_source_bytes=1024,
                   sessions_started_at_or_after='2026-10-13T00:00:00Z', selected_session_id=selected)
    payload = dict(hook_event_name='Stop', session_id=selected, cwd='/work', transcript_path=str(f))
    return binding, payload, f, header


def test_historical_intake_ends_exactly_at_its_through_offset(tmp_path):
    history = [turn(str(i), f'History {i}. ' + 'x' * 80) for i in range(5)]
    later = turn('later', 'Already owned by the forward inbox.')
    binding, payload, f, header = selected_source(tmp_path, history + [later])
    through = len(header) + sum(map(len, history))
    with pytest.raises(ValueError, match='explicit historical activation'):
        activate(binding, tmp_path/'before.sqlite', history_through=through)
    with pytest.raises(ValueError, match='line boundary'):
        activate(binding, tmp_path/'unaligned.sqlite', include_selected_history=True, history_through=through - 1)
    value = activate(binding, tmp_path/'before.sqlite', read_budget_bytes=300,
                     include_selected_history=True, history_through=through)
    assert value['history_through'] == through
    for _ in range(12):
        result = capture(binding, payload)
        if result['capture_complete']:
            break
    else:
        pytest.fail('bounded history did not drain')
    assert result['source_offset'] == through and result['remaining_bytes'] == 0
    append(f, turn('newest', 'Also owned by the forward inbox.'))
    assert capture(binding, payload)['revisions'] == []
    inbox = Inbox(binding['inbox'], binding)
    with inbox.connect() as con:
        rows = con.execute('SELECT revision FROM heads ORDER BY revision').fetchall()
        assert con.execute('SELECT max(file_end) FROM forward_ranges').fetchone()[0] == through
    restored = b''.join(inbox.restore(row['revision']) for row in rows)
    assert b'History 4.' in restored and b'forward inbox' not in restored


def gateway_world(tmp_path):
    journal = tmp_path/'sessions'
    journal.mkdir()
    native_id = '00839024-0abc-410c-8001-3eecbe2ab250'
    source = journal/f'rollout-2026-11-18-{native_id}.jsonl'
    started = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    source.write_bytes(line('session_meta', dict(id=native_id, cwd='/work', timestamp=started)))
    native, gateway = tmp_path/'native.sqlite', tmp_path/'gateway.sqlite'
    with sqlite3.connect(native) as con:
        con.execute('create table threads(id, rollout_path, cwd, archived)')
        con.execute('insert into threads values(?,?,?,0)', (native_id, str(source), '/work'))
    with sqlite3.connect(gateway) as con:
        con.executescript(
            'create table sessions(id integer primary key,creator_user_id,chat_id,thread_id,force_fresh_thread,codex_thread_id);'
            'create table users(tg_user_id,allowed); insert into users values(501,1);'
            'create table turns(id integer primary key, session_id, from_user_id, native_thread_id, status,'
            ' execution_harness, started_at);')
        con.execute('insert into sessions values(1,501,501,1,0,?)', (native_id,))
        con.execute("insert into turns values(1,1,501,?,'completed','codex',?)", (native_id, started))
    profile = dict(source_root=str(journal), native_db=str(native), conversation_db=str(gateway),
                   being_ref='fictional-being', body_ref='fictional-body')
    return profile, source, gateway


def attributed(text):
    meta = dict(author=None, authorized_human=501, original_human_author=501)
    return ('[Interaction controller]\nTransport provenance: ' + json.dumps(meta)
            + '\nCurrent attributed input:\n' + text + '\n\nReturn your answer followed by <daimon-result>')


def test_paired_history_reads_only_before_the_live_forward_boundary(tmp_path, monkeypatch):
    profile, source, gateway = gateway_world(tmp_path)
    append(source, turn('old', attributed('We installed the first OLT together.')))
    live = tmp_path/'live'
    live.mkdir(mode=0o700)
    paired_sleep.enroll(profile, live)
    append(source, turn('new', attributed('A new forward conversation.')))
    # After the live boundary the entry moved to Claude; the live source owns that.
    with sqlite3.connect(gateway) as con:
        con.execute("insert into turns values(2,1,501,'claude-session','completed','claude',?)",
                    (datetime.now(timezone.utc).isoformat(),))
    hroot = tmp_path/'history'
    hroot.mkdir(mode=0o700)
    history = dict(profile, state_dir=str(hroot), history_of=str(live), decisions=None)
    with pytest.raises(ValueError, match='own state'):
        paired_sleep.enroll_history(dict(history, history_of=str(hroot)), hroot, reason='review')
    with pytest.raises(ValueError, match='native session only'):
        paired_sleep.enroll_history(dict(history, foreground_direct_inputs=True), hroot, reason='review')
    config = paired_sleep.enroll_history(history, hroot, reason='Owner-local review recorded')
    assert paired_sleep.enroll_history(history, hroot, reason='Owner-local review recorded') == config
    live_config = json.loads((live/'binding.json').read_text())
    assert config['history']['through'] == live_config['binding']['sessions_started_at_or_after']
    assert config['binding']['inbox'] != live_config['binding']['inbox']
    with pytest.raises(ValueError, match='reconciliation'):
        paired_sleep.enroll_history(history, hroot, reason='A different reason')

    observed = []
    real_run = sleep_triage.run

    def decide(request, **kwargs):
        observed.append(request.data)
        return fake_decisions(request, **kwargs)

    monkeypatch.setenv('DMK_DECISIONS_API_KEY', 'fictional')
    monkeypatch.setattr(sleep_triage, 'run', lambda *a, **kw: real_run(*a, **kw, opener=decide))
    result = paired_sleep.run(history, hroot)
    assert result['state'] == 'caught_up' and result['capture_complete'], result
    sent = b''.join(observed)
    assert b'first OLT together' in sent and b'new forward conversation' not in sent
    # The live source still reports its own unselected Claude session.
    assert paired_sleep.run(dict(profile, state_dir=str(live)), live)['reason_code'] == 'native_source_unselected'
    with pytest.raises(ValueError, match='between 1 and 32'):
        paired_sleep.run(dict(history, triage_steps=64), hroot)
