"""A Claude-served paired general keeps its human originals, never silently."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

import paired_claude
import paired_sleep
import sleep_triage
from capture_inbox import Inbox
from sleep_memory_review import read_candidate
from tests.test_forward_capture import line, turn
from tests.test_sleep_triage import fake_decisions

HUMAN = 501
CODEX = '00839024-0abc-410c-8001-3eecbe2ab250'
CLAUDE = '6f1c2b8e-4a3d-4e5f-9a7b-1c2d3e4f5a6b'
RENEWED = '7a2d3c9f-5b4e-4f60-8b8c-2d3e4f5a6b7c'
SUBJECT = 'fictional-being'
TOPIC = '/topics/Topic--501-1'


def ref(number):
    return f'c095b1da-26d2-4d2c-8eff-{number:012d}'


def at(offset):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset)).isoformat()


def prompt(session, text, *, kind='user', cwd=TOPIC):
    if kind == 'queued':
        row = dict(type='attachment', sessionId=session, cwd=cwd,
                   attachment=dict(type='queued_command', prompt=text))
    else:
        row = dict(type='user', sessionId=session, cwd=cwd, isSidechain=False, uuid=f'entry-{len(text)}',
                   message=dict(role='user', content=text))
    return (json.dumps(row) + '\n').encode()


class World:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        journal = tmp_path / 'sessions'
        journal.mkdir()
        rollout = journal / f'rollout-2026-12-01-{CODEX}.jsonl'
        rollout.write_bytes(line('session_meta', dict(id=CODEX, cwd='/being', timestamp='2026-12-01T00:00:00Z')))
        self.native = tmp_path / 'native.sqlite'
        with sqlite3.connect(self.native) as con:
            con.execute('create table threads(id, rollout_path, cwd, archived)')
            con.execute('insert into threads values(?,?,?,0)', (CODEX, str(rollout), '/being'))
        self.gateway = tmp_path / 'gateway.sqlite'
        with sqlite3.connect(self.gateway) as con:
            con.executescript(f'''
            create table users(tg_user_id, allowed); insert into users values({HUMAN},1),(777,1);
            create table sessions(id integer primary key, creator_user_id, chat_id, thread_id,
                                  force_fresh_thread, codex_thread_id, cwd);
            insert into sessions values(1,{HUMAN},{HUMAN},1,0,'{CODEX}','{TOPIC}');
            insert into sessions values(2,{HUMAN},{HUMAN},2,0,'other-thread','/topics/other');
            create table turns(id integer primary key, session_id, from_user_id, native_thread_id, status,
                               execution_harness, started_at);
            create table conversation_inputs(id, human_id, session_id, native_thread, phase, local_turn,
                                             retired, doc, created_at);
            ''')
        self.claude_root = tmp_path / 'claude' / 'projects'
        (self.claude_root / '-topics-Topic--501-1').mkdir(parents=True)
        self.root = tmp_path / 'paired'
        self.root.mkdir(mode=0o700)
        self.profile = dict(source_root=str(journal), native_db=str(self.native),
                            conversation_db=str(self.gateway), being_ref=SUBJECT, body_ref='fictional-body',
                            claude_source_root=str(self.claude_root))
        paired_sleep.enroll(self.profile, self.root)
        self.config = json.loads((self.root / 'binding.json').read_text())
        self.turn = 0

    def transcript(self, session):
        return self.claude_root / '-topics-Topic--501-1' / f'{session}.jsonl'

    def add_turn(self, harness, native, *, session=1, human=HUMAN, offset=1):
        self.turn += 1
        with sqlite3.connect(self.gateway) as con:
            con.execute('insert into turns values(?,?,?,?,?,?,?)',
                        (self.turn, session, human, native, 'completed', harness, at(offset)))
        return self.turn

    def original(self, number, text, turn, *, phase='claude_replied', human=HUMAN, offset=2, **extra):
        doc = dict(id=ref(number), human=human, session=1, native=CODEX, text=text, paired_actor=True,
                   portable=dict(harness='claude', body=dict(kind='body', being_ref=SUBJECT)), **extra)
        with sqlite3.connect(self.gateway) as con:
            con.execute('insert into conversation_inputs values(?,?,1,?,?,?,0,?,?)',
                        (ref(number), human, CODEX, phase, turn, json.dumps(doc), at(offset)))

    def write(self, session, *rows):
        with self.transcript(session).open('ab') as out:
            out.write(b''.join(rows))
        self.transcript(session).chmod(0o600)


@pytest.fixture
def world(tmp_path, monkeypatch):
    sent = []

    def decide(request, **kwargs):
        sent.append(request.data)
        return fake_decisions(request, **kwargs)

    real = sleep_triage.run
    monkeypatch.setenv('DMK_DECISIONS_API_KEY', 'fictional')
    monkeypatch.setattr(sleep_triage, 'run', lambda *a, **kw: real(*a, **kw, opener=decide))
    value = World(tmp_path)
    value.sent = sent
    return value


def observations(world):
    binding = world.config['binding']
    return [json.loads(row['payload']) for row in Inbox(binding['inbox'], binding).observations(limit=128)
            if json.loads(row['payload']).get('schema') == paired_claude.CLAUDE_SCHEMA]


def select(world, **extra):
    return paired_claude.select(world.profile, world.root, world.config, reason='Gateway moved to Claude',
                                starts_at_or_after=world.config['binding']['sessions_started_at_or_after'],
                                **extra)


def test_claude_served_entry_blocks_until_explicit_selection_then_backfills_exact_originals(world):
    assert paired_sleep.run(world.profile, world.root)['state'] == 'caught_up'
    world.add_turn('codex', CODEX)
    assert paired_sleep.run(world.profile, world.root)['state'] == 'caught_up'

    first = world.add_turn('claude', CLAUDE)
    world.add_turn('claude', 'other-session-thread', session=2)  # Another topic is not this entry.
    blocked = paired_sleep.run(world.profile, world.root)
    assert blocked['state'] == 'blocked' and blocked['reason_code'] == 'native_source_unselected'
    assert not world.sent

    with pytest.raises(ValueError, match='one Claude transcript'):
        select(world)
    trimmed = 'We planted the fig tree by the workshop. '
    surfaced = 'Mi hermana llega el sábado.'
    contextual = 'Renata visited us this morning.'
    steered = 'Also, the lake was frozen.'
    world.original(1, trimmed, first)
    world.original(2, surfaced, first, offset=3)
    world.original(3, contextual, first, offset=4)
    world.original(4, steered, first, offset=5)
    world.original(5, 'Never reached the native console.', first, phase='claude_unconfirmed', offset=6)
    world.original(6, 'A different person speaking.', first, human=777, offset=7)
    world.original(7, 'Still in flight.', first, phase='sending', offset=8)
    world.original(8, 'Before the paired boundary.', first, offset=-3600)
    world.write(CLAUDE,
                prompt(CLAUDE, f'[Gateway original {ref(1)}]\n{trimmed.rstrip()}'),
                prompt(CLAUDE, f'[Gateway original {ref(2)}]\nFrom: DaimonApp web (tablet)\n{surfaced}'),
                prompt(CLAUDE, f'[Gateway original {ref(3)}]\n[Gateway continuity block x]\nearlier\n'
                               f'[paired-human text]\n{contextual}\n[end paired-human text]\n'
                               'Gateway-provided context and authorized file references, if applicable: {}'),
                prompt(CLAUDE, f'[Gateway original {ref(4)}]\n{steered}\n\n[Gateway delivery instructions]\nAnswer.',
                       kind='queued'),
                prompt(CLAUDE, f'[Gateway original {ref(5)}]\nA fabricated replacement.'),
                prompt(CLAUDE, f'[Gateway original {ref(6)}]\nA different person speaking.'),
                prompt(CLAUDE, f'[Gateway original {ref(9)}]\n[attributed session context]\nHeartbeat return.'),
                prompt(CLAUDE, f'[Gateway original {ref(1)}]\n{trimmed}', cwd='/elsewhere')[:-1])

    with pytest.raises(ValueError, match='authorized paired boundary'):
        paired_claude.select(world.profile, world.root, world.config, reason='too early',
                             starts_at_or_after='2026-01-01T00:00:00+00:00')
    selection = select(world)
    assert [item['session_id'] for item in selection['sessions']] == [CLAUDE]
    assert selection['unselected_sessions'] == []
    receipt = world.root / paired_claude.RECEIPTS / (selection['receipt_sha256'] + '.json')
    assert receipt.stat().st_mode & 0o077 == 0

    result = paired_sleep.run(world.profile, world.root)
    assert result['state'] == 'caught_up', result
    assert result['claude'] == dict(captured=4, remaining=False, unreceived=1)
    batch, = observations(world)
    assert batch['originals'] == [ref(1), ref(2), ref(3), ref(4)]
    sent = b''.join(world.sent)
    for text in (trimmed, surfaced, contextual, steered):
        assert json.dumps(text, ensure_ascii=False).encode() in sent
    for absent in (b'fabricated', b'different person', b'Heartbeat', b'in flight', b'Before the paired',
                   b'Gateway original', ref(1).encode(), b'From: DaimonApp'):
        assert absent not in sent

    packet, = (world.root / 'triage' / 'packets').glob('*.json')
    binding = world.config['binding']
    with paired_sleep.original_resolver(world.profile, binding, HUMAN) as resolver:
        candidate = read_candidate(binding, world.root / 'triage', packet.stem, 0, gateway_original=resolver,
                                   voice_transcripts=False)
    assert candidate['source']['text'] == trimmed and candidate['source']['original_input_ref'] == ref(1)

    # Idempotent: neither a rerun nor a reselection captures an original twice.
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 0
    again = select(world)
    assert again['previous'] == selection['receipt_sha256']
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 0
    assert len(observations(world)) == 1


def test_missing_receipt_blocks_until_explicitly_excluded_and_renewal_requires_reselection(world):
    first = world.add_turn('claude', CLAUDE)
    world.original(1, 'The lake was frozen.', first)
    world.original(2, 'We baked bread together.', first, offset=3)
    world.write(CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(2)}]\nWe baked bread together.'))
    selection = select(world)
    blocked = paired_sleep.run(world.profile, world.root)
    assert blocked == dict(state='blocked', reason_code='observation_unreadable', alert_id=blocked['alert_id'])
    assert not observations(world)
    select(world, exclude=[ref(1)])
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 1

    renewed = world.add_turn('claude', RENEWED, offset=10)
    world.original(3, 'A new session began.', renewed, offset=11)
    assert paired_sleep.run(world.profile, world.root)['reason_code'] == 'native_source_unselected'
    world.write(RENEWED, prompt(RENEWED, f'[Gateway original {ref(3)}]\nA new session began.'))
    current = select(world)
    assert [item['session_id'] for item in current['sessions']] == [CLAUDE, RENEWED]
    assert current['excluded_originals'] == [dict(original=ref(1), reason='Gateway moved to Claude')]
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 1
    assert [batch['originals'] for batch in observations(world)] == [[ref(2)], [ref(3)]]

    path = world.root / paired_claude.BINDING
    tampered = json.loads(path.read_text())
    tampered['sessions'] = tampered['sessions'][:1]
    path.write_text(json.dumps(tampered))
    assert paired_sleep.run(world.profile, world.root)['reason_code'] == 'observation_unreadable'
    assert selection['receipt_sha256'] != current['receipt_sha256']


def test_transcript_must_be_owner_local_regular_file_inside_root(world, tmp_path):
    world.add_turn('claude', CLAUDE)
    outside = tmp_path / 'outside.jsonl'
    outside.write_bytes(b'')
    world.transcript(CLAUDE).symlink_to(outside)
    with pytest.raises(ValueError):
        select(world)


@pytest.mark.parametrize('body,text,expected', [
    ('Hola.', 'Hola. ', True),
    ('From: voice\nHola.', 'Hola.', True),
    ('Hola.\n\n[Gateway resume context]\nmore', 'Hola.', True),
    ('Hola. Y algo más.', 'Hola.', False),
    ('[attributed session context]\nHola.', 'Hola.', False),
    ('seed\n[attributed session context]\nHola.\n[end attributed session context]\n', 'Hola.', False),
    ('seed\n[paired-human text]\nFrom: Telegram\nHola.\n[end paired-human text]\nctx', 'Hola.', True),
    ('Mirá esto.\n[Retained original file attachments]\n[{"name": "a.png"}]\nnote', 'Mirá esto.', True),
    ('From: Telegram\nMirá.\n[Retained original file attachments]\n[]', 'Mirá.', True),
    ('Mirá esto y más.\n[Retained original file attachments]\n[]', 'Mirá esto.', False),
])
def test_exact_receipt_forms(body, text, expected):
    assert paired_claude.received(body, text) is expected


def test_marked_prompt_outside_the_entry_workspace_is_refused(world):
    world.add_turn('claude', CLAUDE)
    world.write(CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(1)}]\nHola.', cwd='/elsewhere'))
    with pytest.raises(ValueError, match='outside the selected working directory'):
        select(world)
    assert not (world.root / paired_claude.BINDING).exists()


def pool_world(world):
    """Rearrange the fixture as a Claude pool: <root>/<slot>/config/projects/<project>/."""
    pool = world.tmp / 'pool'
    for slot in ('slot-a', 'slot-b'):
        (pool / slot / 'config' / 'projects' / '-topics-Topic--501-1').mkdir(parents=True)
    world.profile['claude_source_root'] = str(pool)
    world.slot = lambda slot, session: pool / slot / 'config' / 'projects' / '-topics-Topic--501-1' / f'{session}.jsonl'
    return pool


def write_slot(world, slot, session, data):
    path = world.slot(slot, session)
    path.write_bytes(data)
    path.chmod(0o600)


def test_pool_slot_move_locates_the_session_by_id_at_each_run(world):
    pool_world(world)
    turn = world.add_turn('claude', CLAUDE)
    world.original(1, 'Hola.', turn)
    first = prompt(CLAUDE, f'[Gateway original {ref(1)}]\nHola.')
    write_slot(world, 'slot-a', CLAUDE, first)
    selected = select(world)
    assert selected['sessions'][0]['transcript'] == str(world.slot('slot-a', CLAUDE))
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 1

    # The pool copies the session to another slot and continues it there; the old
    # copy stays behind as a byte prefix. Capture follows the session by ID.
    turn = world.add_turn('claude', CLAUDE, offset=3)
    world.original(2, 'Seguimos.', turn, offset=4)
    write_slot(world, 'slot-b', CLAUDE, first + prompt(CLAUDE, f'[Gateway original {ref(2)}]\nSeguimos.'))
    assert paired_claude.locate(world.tmp / 'pool', CLAUDE) == str(world.slot('slot-b', CLAUDE))
    outcome = paired_sleep.run(world.profile, world.root)
    assert outcome['claude']['captured'] == 1 and outcome['state'] != 'blocked'
    assert [item for payload in observations(world) for item in payload['originals']] == [ref(1), ref(2)]


def test_pool_copies_that_diverge_are_refused_as_ambiguous(world):
    pool = pool_world(world)
    write_slot(world, 'slot-a', CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(1)}]\nHola.'))
    write_slot(world, 'slot-b', CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(1)}]\nOtra cosa.'))
    with pytest.raises(ValueError, match='ambiguous'):
        paired_claude.locate(pool, CLAUDE)
    # A linked copy is never followed, even when it would extend the transcript.
    world.slot('slot-b', CLAUDE).unlink()
    outside = world.tmp / 'outside.jsonl'
    outside.write_bytes(prompt(CLAUDE, f'[Gateway original {ref(1)}]\nHola.') * 2)
    world.slot('slot-b', CLAUDE).symlink_to(outside)
    with pytest.raises(ValueError, match='outside its configured root'):
        paired_claude.locate(pool, CLAUDE)


def test_prompts_in_an_enrolled_workspace_of_the_same_entry_are_admitted(world):
    turn = world.add_turn('claude', CLAUDE)
    world.original(1, 'Hola.', turn)
    enrolled = world.config['binding']['allowed_cwds'][0]
    assert enrolled != TOPIC
    world.write(CLAUDE, prompt(CLAUDE, f'[Gateway original {ref(1)}]\nHola.', cwd=enrolled))
    selected = select(world)
    assert selected['cwds'] == [TOPIC, enrolled]
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 1


def test_pasted_original_closing_tag_with_attributes_is_framing(world):
    turn = world.add_turn('claude', CLAUDE)
    world.original(1, 'Línea uno.\nLínea dos.', turn)
    world.write(CLAUDE, prompt(CLAUDE, f'<pasted_content id="p1">\n[Gateway original {ref(1)}]\n'
                                        'Línea uno.\nLínea dos.\n</pasted_content id="p1">\n'))
    select(world)
    assert paired_sleep.run(world.profile, world.root)['claude']['captured'] == 1
