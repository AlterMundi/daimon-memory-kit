"""What was lived before the harvest asked: exported once from the old store and from a Topic's own core, read by the
sleep or by the Topic that lived it, and written on the path of every night. All of it is invented; no model runs."""
import datetime as dt
import json
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

import harvest_recovery as recovery
import harvest_sueno
import session_harvest as harvest
import sueno_watch
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, ONE_PRACTICE, core_delivery, core_profile, core_store, lived, profile, put_docs)
from tests.test_sueno import HUMAN, human_turn, nights  # noqa: F401 - fixture
from tests.test_sueno_writes import DAY, alone, last_sleep  # noqa: F401 - fixture

SINCE = NOW - 20 * DAY
LESSON = ONE_PRACTICE.format('{}')
SAID = ('<harvest>{"items":[{"kind":"lesson","text":"Ada taught us to wait","destination":"dmk","why_durable":"w",'
        '"said_by":"Ada","already_in":"11111111-2222-4333-8444-555555555555"}]}</harvest>')


class Old:
    """A Gateway store of the old engine, with only what the exporter reads."""

    def __init__(self, path):
        self.path, self.n = path, 0
        with closing(sqlite3.connect(path)) as con:
            con.executescript('''
                CREATE TABLE sessions(id INTEGER PRIMARY KEY, chat_id INTEGER, thread_id INTEGER, session_title TEXT);
                CREATE TABLE incoming_updates(update_id INTEGER PRIMARY KEY, payload_json TEXT, status TEXT, turn_id INTEGER,
                    updated_at TEXT, forwarded_origin_json TEXT);
                CREATE TABLE original_ingress_order(channel TEXT, event_id TEXT, captured_at TEXT);
                CREATE TABLE turns(id INTEGER PRIMARY KEY, session_id INTEGER, assistant_text TEXT, started_at TEXT,
                    completed_at TEXT, execution_harness TEXT, private_handoff INTEGER DEFAULT 0);
                CREATE TABLE interaction_sources(id TEXT, update_id INTEGER, channel TEXT, event_id TEXT);
                CREATE TABLE interaction_requests(id TEXT, input_id TEXT);
                CREATE TABLE interaction_deliveries(request_id TEXT, result_id TEXT, phase TEXT);
                CREATE TABLE interaction_results(id TEXT, local_turn INTEGER, body TEXT);
                CREATE TABLE interaction_voice_inputs(update_id INTEGER, phase TEXT, text TEXT);
                CREATE TABLE conversation_inputs(id TEXT, human_id INTEGER, local_turn INTEGER, doc TEXT, created_at TEXT);''')

    def put(self, sql, *values):
        with closing(sqlite3.connect(self.path)) as con:
            con.execute(sql, values)
            con.commit()

    def topic(self, thread, title):
        self.put('INSERT INTO sessions(chat_id, thread_id, session_title) VALUES (100,?,?)', thread, title)

    def turn(self, harness, text, at, handoff=0):
        self.n += 1
        self.put('INSERT INTO turns VALUES (?,1,?,?,?,?,?)', self.n, text, at.isoformat(), at.isoformat(), harness, handoff)
        return self.n

    def message(self, thread, text, at, *, origin=None, answer=None, harness='codex', sender=None, status='handled', phase='delivered', **more):
        """A person's message; its answer goes through the store's own link."""
        self.n += 1
        u = self.n
        self.put('INSERT INTO incoming_updates VALUES (?,?,?,NULL,?,?)', u, json.dumps(dict(message={
            'message_thread_id': thread, 'chat': dict(id=100), 'from': sender or dict(id=HUMAN, is_bot=False, first_name='Nic'),
            **({'text': text} if text else {}), **more})), status, at.isoformat(), json.dumps(origin) if origin else None)
        self.put("INSERT INTO interaction_sources VALUES (?,?,'telegram:1',?)", f's{u}', u, str(u))
        self.put('INSERT INTO interaction_requests VALUES (?,?)', f'r{u}', f's{u}')
        if answer:
            turn = self.turn(harness, '', at + dt.timedelta(minutes=1))
            self.put('INSERT INTO interaction_results VALUES (?,?,?)', f'x{u}', turn, answer)
            self.put('INSERT INTO interaction_deliveries VALUES (?,?,?)', f'r{u}', f'x{u}', phase)
        return u


@pytest.fixture
def old(tmp_path):
    store = Old(tmp_path / 'old.sqlite')
    store.topic(7, 'Asleep')
    for n in range(3):
        store.message(7, f'question {n}', NOW - (15 - n) * DAY, answer=f'answer {n}')
    return store


@pytest.fixture
def night(alone, old, monkeypatch):  # noqa: F811
    """Sleeps with a recovery, whose reader is `s.reader`."""
    s = alone
    s.budget(initial_lookback_days=30)
    s.configure(recovery=dict(since=SINCE.isoformat(), person='Nic'))
    s.old, s.asked = old, []
    s.reader = lambda text: LESSON.replace('{}', f'lesson{len(s.asked)}')

    def turn(cfg, text, place):
        s.asked.append(text)
        return s.reader(text)
    monkeypatch.setattr(recovery, 'native_turn', turn)

    def export():
        cfg = dict(harvest_sueno.load(s.cfg)[0], gateway_db=str(old.path))
        return recovery.export(cfg, s.profile, apply=True)[0]
    s.export = export
    s.by_id = lambda asked: {rid: record for rid, record in s.pending().items() if rid in asked}
    s.state = lambda: recovery.load(s.profile)
    s.files = lambda: sorted((recovery.folder(s.profile) / 'parts').iterdir())
    s.memories = lambda: {row[3].split('\n\n')[0]: (row[3], json.loads(row[4])) for row in s.rows()}
    return s


def text_of(state, conversation='100:7'):
    return ''.join(Path(p['file']).read_text() for p in state['parts'] if p['conversation'] == conversation)


# The exporter.

def test_only_what_the_person_and_the_daimon_wrote_is_exported(night):
    s, at = night, NOW - 10 * DAY
    s.old.message(7, '/status', at, answer='a command is not talk')
    s.old.message(7, 'from another daimon', at, sender=dict(id=5, is_bot=True, first_name='Bot'))
    s.old.message(7, 'of the new core', at, status='journaled')
    s.old.message(7, 'never sent', at, answer='kept back', phase='reserved')
    s.old.message(7, 'before the time', SINCE - DAY, answer='too early')
    s.old.turn('codex', 'said between Topics', at, handoff=1)
    s.old.turn('codex', 'said to nobody', at)
    s.old.message(7, None, at, voice={'file_id': 'x'})
    heard = s.old.message(7, None, at, voice={'file_id': 'y'})
    s.old.put("INSERT INTO interaction_voice_inputs VALUES (?,'committed','what the voice said')", heard)
    s.old.message(7, 'my password: hunter2hunter2', at)
    said = text_of(s.export())
    for word in ('question 0', 'answer 2', 'never sent', '[voice: its text is not kept]', 'what the voice said', '[withheld secret]'):
        assert word in said
    for word in ('command', '/status', 'another daimon', 'new core', 'kept back', 'too early', 'between Topics', 'nobody', 'hunter2'):
        assert word not in said
    assert said.index('question 0') < said.index('answer 0') < said.index('question 1')
    assert '· Nic\n' in said and '· the daimon (fixture.codex@host)\n' in said


def test_the_old_store_is_only_read_and_the_parts_are_private(night):
    s = night
    before = s.old.path.read_bytes()
    cfg = dict(harvest_sueno.load(s.cfg)[0], gateway_db=str(s.old.path))
    state, made = recovery.export(cfg, s.profile)
    assert made == 1 and s.state() is None and not recovery.folder(s.profile).exists()  # without --apply, only counts
    s.export()
    assert s.old.path.read_bytes() == before and list(s.tmp.glob('old.sqlite-*')) == []
    [path] = s.files()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert 'question' not in (recovery.folder(s.profile) / 'recovery.json').read_text()


def test_an_answer_to_several_messages_is_there_once_and_one_kept_on_its_turn_too(night):
    s, at = night, NOW - 9 * DAY
    first = s.old.message(7, 'one', at, answer='for the two of them')
    second = s.old.message(7, 'two', at)
    s.old.put("INSERT INTO interaction_deliveries VALUES (?,?,'delivered')", f'r{second}', f'x{first}')
    third = s.old.message(7, 'three', at)
    s.old.put('UPDATE incoming_updates SET turn_id=? WHERE update_id=?', s.old.turn('claude', 'kept on the turn', at), third)
    state = s.export()
    assert text_of(state).count('for the two of them') == 1 and 'kept on the turn' in text_of(state)
    assert state['parts'][0]['lived'] == ['fixture.codex@host', 'fixture.claude@host']


def test_no_part_is_longer_than_its_bound_and_nothing_is_lost_between_them(night, monkeypatch):
    s = night
    monkeypatch.setattr(recovery, 'PART_CHARS', 300)
    monkeypatch.setattr(recovery.cut, '__defaults__', (300,))
    s.old.message(7, 'Z' * 1000, NOW - 9 * DAY)
    state = s.export()
    texts = [p.read_text() for p in s.files()]
    assert all(len(t) <= 300 for t in texts) and sum(t.count('Z') for t in texts) == 1000
    assert [(p['n'], p['of']) for p in state['parts']] == [(n + 1, len(texts)) for n in range(len(texts))]
    assert sum(p['messages'] for p in state['parts']) >= 4


def test_what_is_left_out_has_its_reason(night):
    s = night
    s.configure(recovery=dict(since=SINCE.isoformat(), person='Nic', leave_out={'100:8': 'a trial'}))
    s.old.topic(8, 'Trial')
    s.old.topic(9, 'Short')
    s.old.message(9, 'hello', NOW - 5 * DAY)
    for _ in range(4):
        s.old.message(8, 'try', NOW - 5 * DAY)
    s.old.put('INSERT INTO conversation_inputs VALUES (?,?,NULL,?,?)', 'i1', HUMAN, json.dumps(dict(
        text='who knows who', entry=dict(chat_id=100, thread_id=7), client={})), (NOW - 5 * DAY).isoformat())
    s.old.put('INSERT INTO conversation_inputs VALUES (?,?,NULL,?,?)', 'i2', HUMAN, json.dumps(dict(
        text='from the app', entry=dict(chat_id=100, thread_id=7), client=dict(surface='daimonapp-web'))),
        (NOW - 5 * DAY).isoformat())
    state = s.export()
    assert {(one['title'], one['why']) for one in state['left_out']} == {('Trial', 'a trial'), ('Short', 'it has only 1 message(s)')}
    assert 'from the app' in text_of(state) and 'who knows' not in text_of(state)
    assert state['unknown_writers'] == {'100:7': 1}
    s.old.message(9, 'and more', NOW - 4 * DAY)
    assert s.export() == state  # once: what has parts, or was left out, stays


def test_the_settings_are_checked(night):
    for wrong in (dict(person='Nic'), dict(since='2026-12-01', person=' '), dict(since='2026-12-01', person='N', leave_out={'1:2': ''}),
                  dict(since='2026-12-01', person='N', other=1), 'yes'):
        night.configure(recovery=wrong)
        with pytest.raises(ValueError, match='recovery'):
            harvest_sueno.load(night.cfg)


def test_an_export_that_would_ask_twice_stops_until_somebody_says_where_the_first_question_began(night):
    s = night
    lived(s.tmp, 'corecodex', 9)
    old = dict(request_id='12345678-1234-5678-9abc-123456789abc', being='b', session_id='core:corecodex:100:2~1', items=[],
               destination='100:2', through_turn=1, through_at=(NOW - 2 * DAY).isoformat(), answered_at=NOW.isoformat())
    s.file(old['request_id']).parent.mkdir(exist_ok=True)
    s.file(old['request_id']).write_text(json.dumps(old))
    with pytest.raises(ValueError, match='CoreCodex'):
        s.export()
    assert s.state() is None
    s.configure(recovery=dict(since=SINCE.isoformat(), person='Nic', first_question={'100:2': (NOW - 3 * DAY).isoformat()}))
    assert s.export()['parts']


# The lane of the sleep.

def test_a_sleeping_topic_is_read_by_the_sleep_written_the_same_night_and_says_who_lived_it(night):
    s = night
    s.export()
    live = s.by_topic(s.night())
    assert set(live) == {'100:1', '100:2'} and len(s.asked) == 1  # the two live Topics are asked as ever
    assert 'question 1' in s.asked[0] and 'dmk_recall' not in s.asked[0]
    raw, meta = s.memories()['lesson1']
    assert 'Lived in the Topic "Asleep" by: fixture.codex@host. Read from its text, and written, by: fixture.codex@host.' in raw
    assert {'lived-in:Asleep', 'lived-by:fixture.codex@host', 'read-by:fixture.codex@host'} <= set(meta['evidence'])
    assert not any(e.startswith('range-body') for e in meta['evidence'])
    said = last_sleep(s)
    assert 'learned in Asleep, between' in said and 'lived by fixture.codex@host and read in its text' in said
    assert '1 of 1 part(s) read, 0 left; written now: 1 memory(ies)' in said
    assert 'recovery ended: 1 part(s) of 1 conversation(s) read. Nothing was left out.' in said
    assert s.files() == [] and s.state()['ended']
    s.night()
    assert 'recovery' not in last_sleep(s) and len(s.asked) == 1


def test_a_body_that_nobody_kept_is_not_known_and_an_author_stays_the_author(night):
    s = night
    s.old.topic(9, 'Quiet')
    for n in range(3):
        s.old.message(9, f'of Ada {n}', NOW - 8 * DAY, origin=dict(type='user', sender_user=dict(first_name='Ada', id=9)))
    s.export()
    s.reader = lambda text: SAID if 'of Ada' in text else 'nothing new'
    s.night()
    assert 'These speak in it too: Ada.' in s.asked[1] and 'Nic, forwarding what Ada wrote' in s.asked[1]
    assert 'speak in it too' not in s.asked[0]
    raw, meta = s.memories()['Ada taught us to wait']
    assert 'Said by: Ada' in raw and 'by: not known. Read from its text' in raw
    assert {'said_by:Ada', 'lived-by:not known'} <= set(meta['evidence'])
    assert 'Already in' not in raw  # the reader could not look in memory


def test_three_parts_in_a_sleep_apart_from_the_questions_and_the_rest_in_the_next(night, monkeypatch):
    s = night
    for thread in (8, 9, 10, 11):
        s.old.topic(thread, f'Asleep {thread}')
        for n in range(3):
            s.old.message(thread, f'in {thread}, {n}', NOW - 6 * DAY)
    s.export()
    lived(s.tmp, 'coreagy', 0.1)
    assert len(s.night()) == 3 and len(s.asked) == 3
    assert '3 of 5 part(s) read, 2 left; written now: 3 memory(ies)' in last_sleep(s) and len(s.files()) == 2
    s.sh('night')  # the same sleep again asks nothing more
    assert len(s.asked) == 3
    s.night()
    assert len(s.asked) == 5 and 'recovery ended: 5 part(s) of 5 conversation(s)' in last_sleep(s)


def test_the_first_refusal_ends_the_lane_and_the_next_sleep_goes_on_from_there(night):
    s = night
    for thread in (8, 9):
        s.old.topic(thread, f'Asleep {thread}')
        for n in range(3):
            s.old.message(thread, f'in {thread}, {n}', NOW - 6 * DAY)
    s.export()
    replies = [LESSON.replace('{}', 'before the limit'), recovery.Refused('usageLimitExceeded')]

    def reader(text):
        reply = replies.pop(0) if replies else LESSON.replace('{}', f'after{len(s.asked)}')
        if isinstance(reply, Exception):
            raise reply
        return reply
    s.reader = reader
    s.night()
    assert len(s.asked) == 2 and list(s.memories()) == ['before the limit']
    assert 'it stopped at a refusal (usageLimitExceeded)' in last_sleep(s) and '1 of 3 part(s) read, 2 left' in last_sleep(s)
    assert s.current_wake()['state'] == 'done' and not s.stop.exists()
    s.night()
    assert len(s.asked) == 4 and s.asked[2] == s.asked[1] and 'recovery ended: 3 part(s)' in last_sleep(s)
    assert 'Nothing was left out' in last_sleep(s)


def test_a_part_with_no_usable_answer_is_tried_twice_and_left_out_with_why(night):
    s = night
    s.export()
    s.reader = lambda text: 'no block, with a private phrase'
    s.night()
    assert 'no usable answer (answer has no <harvest> block)' in last_sleep(s) and len(s.files()) == 1
    s.night()
    said = last_sleep(s)
    assert 'recovery ended: 0 part(s)' in said and 'left out: Asleep, part 1 of 1: read 2 times' in said
    assert 'private phrase' not in s.report() and s.files() == [] and s.rows() == []


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_the_persons_return_holds_the_lane(night, arrives):
    s = night
    for n in range(3):
        s.old.message(8, f'second {n}', NOW - 6 * DAY)
    s.export()

    def reader(text):
        if arrives == 'stop':
            s.stop.parent.mkdir(parents=True, exist_ok=True)
            s.stop.touch()
        else:
            human_turn(s.gateway, s.at - dt.timedelta(minutes=1))
        return LESSON.replace('{}', 'read already')
    s.reader = reader
    s.night()
    assert len(s.asked) == 1 and s.rows() == [] and len(s.files()) == 1  # what was read is kept, and written later
    if arrives == 'stop':
        s.stop.unlink()
    s.reader = lambda text: 'nothing new'
    s.night() if arrives == 'human' else s.sh('night')
    assert list(s.memories()) == ['read already'] and len(s.asked) == 2


def test_a_sleep_that_dies_in_a_turn_counts_as_a_try_and_leaves_no_text(night):
    s = night
    s.export()

    def dies(text):
        raise KeyboardInterrupt
    s.reader = dies
    with pytest.raises(KeyboardInterrupt):
        s.night()
    assert s.state()['parts'][0]['tries'] == 1
    left = recovery.folder(s.profile) / 'turns' / 'of-the-cut-one'
    left.mkdir(parents=True)
    s.reader = lambda text: 'nothing new'
    s.sh('night')
    assert 'recovery ended' in last_sleep(s) and s.files() == [] and not left.exists()


def test_a_part_that_always_cuts_the_sleep_does_not_hold_it_for_ever(night):
    s = night
    s.export()

    def dies(text):
        raise KeyboardInterrupt
    s.reader = dies
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            s.sh('night') if s.count else s.night()
    s.sh('night')
    assert len(s.asked) == 2 and 'begun 2 times, and it never ended' in last_sleep(s)


def test_what_the_memory_has_already_is_held_and_not_written_twice(night):
    s = night
    s.export()
    s.reader = lambda text: ONE_PRACTICE.format('it was told already, by a hand')
    asked = s.by_topic(s.night())
    assert len(s.rows()) == 1
    s.says(asked['100:1'], ONE_PRACTICE.format('it was told already, by a hand'))
    s.night()
    assert len(s.rows()) == 1 and 'possible duplicate' in last_sleep(s)


def test_without_its_block_nothing_of_it_runs(night):
    s = night
    s.export()
    config = json.loads(Path(s.cfg).read_text())
    del config['recovery']
    Path(s.cfg).write_text(json.dumps(config))
    s.night()
    assert s.asked == [] and 'recovery' not in last_sleep(s) and len(s.files()) == 1


def test_a_broken_recovery_never_stops_the_night(night):
    s = night
    s.export()
    (recovery.folder(s.profile) / 'recovery.json').write_text('{broken')
    assert len(s.night()) == 2 and s.current_wake()['state'] == 'done'
    assert 'recovery: it could not go on (JSONDecodeError' in last_sleep(s)


# The Topics that answer for themselves.

def lived_there(s, thread=1, count=3):
    """A Topic that the harvest asks, and what it lived in the old engine."""
    s.old.topic(thread, 'Its old name')
    for n in range(count):
        s.old.message(thread, f'then {n}', NOW - (12 - n) * DAY, answer=f'and {n}', harness='claude')


def test_a_live_topic_is_asked_about_its_own_file_in_one_of_the_three_places(night):
    s = night
    lived_there(s)
    lived(s.tmp, 'coreagy', 0.1)
    s.export()
    parts = {p['conversation']: p for p in s.state()['parts']}
    assert (parts['100:1']['reader'], parts['100:7']['reader'], parts['100:1']['title']) == ('topic', 'sleep', 'CoreClaude')
    asked = s.by_topic(s.night())
    assert set(asked) == {'100:1', '100:2', '100:3'} and len(s.asked) == 1 and 'then 0' not in s.asked[0]
    [question] = [e['payload'] for e in s.journal() if e['dedup'] == f"harvest:{asked['100:1']}"]
    question = json.loads(question) if isinstance(question, str) else question
    assert parts['100:1']['file'] in question['text'] and 'dmk_recall' in question['text'] and 'then 0' not in question['text']
    s.says(asked['100:1'], ONE_PRACTICE.format('from its own file'))
    before = harvest.load_cursors(harvest.state_paths(s.profile)[1])['sessions'].get('core:coreclaude:100:1~2')
    again = s.by_topic(s.night())
    raw, meta = s.memories()['from its own file']
    assert 'Lived in the Topic "CoreClaude" by: fixture.claude@host. Read from its text, and written, by: fixture.claude@host.' in raw
    assert not Path(parts['100:1']['file']).exists() and before is None
    # Its own cursor did not move: now it is asked about what it lived here.
    assert harvest.pending_requests(s.profile)[again['100:1']][1].get('recovered') is None
    assert 'recovery ended' in last_sleep(s)


def test_a_question_about_a_file_with_no_answer_is_asked_again_and_then_left_out(night, monkeypatch):
    s = night
    lived_there(s)
    s.export()
    s.reader = lambda text: 'nothing new'
    for _ in range(9):
        for rid, (_, record) in s.by_id(s.night()).items():
            s.says(rid, 'no block' if record.get('recovered') else 'nothing new')
        if s.state().get('ended'):
            break
    assert s.state()['ended'] and 'its Topic was asked 2 times and gave no usable answer' in s.report()


def test_with_one_place_the_live_question_goes_first(night):
    s = night
    lived_there(s, thread=2)
    s.configure(max_requests_per_sleep=1)
    s.export()
    [rid] = s.night()
    assert not harvest.pending_requests(s.profile)[rid][1].get('recovered')


def test_a_topic_that_is_not_asked_any_more_gives_its_part_to_the_sleep(night):
    s = night
    lived_there(s)
    s.export()
    value = json.loads(s.profile_path.read_text())
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:1']
    s.profile_path.write_text(json.dumps(value))
    s.night()
    assert len(s.asked) == 2 and any('then 0' in text for text in s.asked)


def test_what_a_topic_lived_in_the_core_before_its_first_question_is_its_own_part(night):
    s = night
    at = int((NOW - 18 * DAY).timestamp() * 1000)
    docs = []
    for n in range(3):
        oid, tid = f'o-early{n}', f't-e{n + 10:010d}'
        docs += [('original', dict(id=oid, conversation='100:2', author=dict(kind='human', id=str(HUMAN)), text=f'early {n}',
                                   receipts=dict(reception=at + n), envelope=dict(raw=dict(message={'from': {'first_name': 'Nic'}})))),
                 ('turn', dict(id=tid, session='100:2~1', conversation='100:2', originals=[oid],
                               state=dict(state='finished', result=dict(result='completed'), at=at + n))),
                 ('delivery', core_delivery(tid, f'reply {n}', covers=[oid], surface='telegram')),
                 ('delivery', core_delivery(tid, 'a word to another Topic', covers=[oid], surface='internal'))]
    docs.append(('original', dict(id='o-other', conversation='100:2', author=dict(kind='conversation', id='100:9'), text='between Topics')))
    put_docs(core_store(s.profile), *docs)
    s.budget(initial_lookback_days=10)
    state = s.export()
    said = text_of(state, '100:2')
    assert all(f'early {n}' in said and f'reply {n}' in said for n in range(3)) and 'opic' not in said
    [part] = [p for p in state['parts'] if p['conversation'] == '100:2']
    assert part['reader'] == 'topic' and part['lived'] == ['fixture.codex@host'] and part['messages'] == 3


def test_a_topic_that_wakes_after_it_was_recovered_is_asked_only_about_what_it_lives_since(night):
    s = night
    s.old.topic(3, 'It wakes')
    for n in range(3):
        s.old.message(3, f'long ago {n}', NOW - 9 * DAY)
    value = json.loads(s.profile_path.read_text())
    whole = json.dumps(value)
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:3']
    s.profile_path.write_text(json.dumps(value))
    cfg, asleep, _ = harvest_sueno.load(s.cfg)
    recovery.export(dict(cfg, gateway_db=str(s.old.path)), asleep, apply=True)
    s.night()
    assert any('long ago' in text for text in s.asked) and s.state()['ended']
    s.profile_path.write_text(whole)  # it moved to the new core, and the harvest asks it
    lived(s.tmp, 'coreagy', 0.1)
    s.export()
    for _ in range(3):
        asked = s.by_topic(s.night())
        if '100:3' in asked:
            break
    record = harvest.pending_requests(s.profile)[asked['100:3']][1]
    assert not record.get('recovered') and harvest.parse_time(record['since']) > NOW - 9 * DAY
    assert sum(p['conversation'] == '100:3' for p in s.state()['parts']) == 1


# The turn itself, with the provider replaced at its wire.

@pytest.fixture
def native(night, monkeypatch):
    import bounded_native_turn
    s = night
    monkeypatch.undo()
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    catalog, credential = s.tmp / 'catalog.json', s.tmp / 'auth.json'
    catalog.write_text(json.dumps(dict(models=[dict(
        slug='gpt-6.2-sol', apply_patch_tool_type=None, shell_type='disabled', experimental_supported_tools=[],
        supports_search_tool=False, node_repl_disabled=True, supported_reasoning_levels=[dict(effort='low')])])))
    credential.write_text('{}')
    worker = json.loads(s.worker.read_text())
    s.worker.write_text(json.dumps(dict(worker, review=dict(binary='/bin/codex', catalog=str(catalog), credential_file=str(credential)))))
    s.wire = []

    def execute(argv, **request):
        s.wire.append((argv, request))
        reply = s.reply
        if isinstance(reply, Exception):
            raise reply
        request['retain']('provider_usage', dict(observed_model='gpt-6.2-sol'))
        return json.dumps(dict(answer=reply)), dict(prompt_tokens=1, completion_tokens=1, total_tokens=2)
    monkeypatch.setattr(bounded_native_turn, 'execute', execute)
    s.place = s.tmp / 'place'
    s.turn = lambda text='a text': recovery.native_turn(json.loads(Path(s.cfg).read_text()), text, s.place)
    s.failure = lambda code, **evidence: bounded_native_turn.BoundedTurnFailure(code, 'x', evidence.get('native'))
    return s


def test_the_turn_has_no_tools_no_session_and_no_other_instructions(native):
    s = native
    s.reply = 'nothing new'
    assert s.turn('the question') == 'nothing new'
    [(argv, request)] = s.wire
    assert request['text'].startswith('the question') and '--ephemeral' not in argv and 'app-server' in argv
    assert all(flag in argv for flag in ('shell_tool', 'memories', 'hooks', 'multi_agent')) and argv[0] == 'bwrap'
    assert stat.S_IMODE(s.place.stat().st_mode) == 0o700


@pytest.mark.parametrize('native_error,ours', [('usageLimitExceeded', recovery.Refused), ('rateLimitExceeded', recovery.Refused),
                                               ('unauthorized', recovery.Refused), ('contextWindowExceeded', ValueError)])
def test_a_refusal_of_the_account_is_told_from_a_fault_of_the_part(native, native_error, ours):
    s = native
    s.reply = s.failure('terminal_failure', native=dict(codexErrorInfo=native_error))
    with pytest.raises(ours, match=native_error):
        s.turn()


def test_with_no_reader_named_nothing_is_counted_against_a_part(native):
    s = native
    worker = json.loads(s.worker.read_text())
    del worker['review']
    s.worker.write_text(json.dumps(worker))
    with pytest.raises(recovery.Refused, match='names no native reader'):
        s.turn()
    assert s.wire == []


def test_the_command_says_only_counts(night, capsys):
    s = night
    s.configure(gateway_db=str(s.old.path))
    assert recovery.main(['export', '--config', s.cfg]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)['written'] is False and 'question' not in out and s.state() is None
    assert recovery.main(['export', '--config', s.cfg, '--apply']) == 0 and recovery.main(['status', '--config', s.cfg]) == 0
    assert json.loads(capsys.readouterr().out.split('\n{')[-1].join(['{', '']))['conversations']['100:7']['parts'] == 1
    assert sueno_watch.stop_present(json.loads(Path(s.cfg).read_text())) is False
