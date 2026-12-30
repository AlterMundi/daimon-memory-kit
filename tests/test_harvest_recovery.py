"""What was lived before the harvest asked: exported once from the old store and from a Topic's own core, read by the
sleep or by the Topic that lived it, and written on the path of every night. All of it is invented; no model runs."""
import datetime as dt
import json
import re
import sqlite3
import stat
import subprocess
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

import harvest_recovery as recovery
import harvest_sueno
import session_harvest as harvest
import sueno_watch
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    FIXTURE_BEING, NOW, ONE_PRACTICE, OTHER_BEING, clear_turns, core_delivery, core_profile, core_store,
    flag_path, harvest_original, lived, profile, put_docs, set_owner)
from tests.test_sueno import HUMAN, nights  # noqa: F401 - fixture
from tests.test_sueno_writes import DAY, alone, last_sleep  # noqa: F401 - fixture

SINCE = NOW - 20 * DAY
TURN, GATHER, READER = recovery.codex_turn, recovery.gather, recovery.reader_of  # the real ones
CODEX = dict(harness='codex', adapter=None, said={})
BLOCK = dict(since=SINCE.isoformat(), person='Nic', chats=['100'])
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
                    completed_at TEXT, execution_harness TEXT, private_handoff INTEGER DEFAULT 0, from_user_id INTEGER,
                    execution_body TEXT);
                CREATE TABLE interaction_sources(id TEXT, update_id INTEGER, channel TEXT, event_id TEXT);
                CREATE TABLE interaction_requests(id TEXT, input_id TEXT);
                CREATE TABLE interaction_deliveries(request_id TEXT, result_id TEXT, phase TEXT, human_id INTEGER, doc TEXT);
                CREATE TABLE interaction_results(id TEXT, local_turn INTEGER, body TEXT);
                CREATE TABLE interaction_voice_inputs(update_id INTEGER, phase TEXT, text TEXT, human_id INTEGER);
                CREATE TABLE conversation_inputs(id TEXT, human_id INTEGER, local_turn INTEGER, doc TEXT, created_at TEXT);''')

    def put(self, sql, *values):
        with closing(sqlite3.connect(self.path)) as con:
            con.execute(sql, values)
            con.commit()

    def topic(self, thread, title, chat=100):
        self.put('INSERT INTO sessions(chat_id, thread_id, session_title) VALUES (?,?,?)', chat, thread, title)

    def turn(self, harness, text, at, handoff=0, *, place=(100, 7), human=HUMAN, being=FIXTURE_BEING):
        self.n += 1
        self.put('INSERT INTO turns VALUES (?,(SELECT id FROM sessions WHERE chat_id=? AND thread_id=?),?,?,?,?,?,?,?)', self.n,
                 *place, text, at.isoformat(), at.isoformat(), harness, handoff, human,
                 json.dumps(dict(beingRef=being, embodimentId='embodiment:x')) if being else None)
        return self.n

    def sent(self, request, result, *, phase='delivered', place=(100, 7), human=HUMAN, **more):
        self.put('INSERT INTO interaction_deliveries VALUES (?,?,?,?,?)', request, result, phase, human, json.dumps(dict(
            origin=dict(chat_id=place[0], thread_id=place[1], message_id=1), **more)))

    def message(self, thread, text, at, *, origin=None, answer=None, harness='codex', sender=None, status='handled', phase='delivered',
                chat=100, sent=None, **more):
        """A person's message; its answer goes through the store's own link."""
        self.n += 1
        u = self.n
        self.put('INSERT INTO incoming_updates VALUES (?,?,?,NULL,?,?)', u, json.dumps(dict(message={
            'message_thread_id': thread, 'chat': dict(id=chat), 'from': sender or dict(id=HUMAN, is_bot=False, first_name='Nic'),
            **({'text': text} if text else {}), **more})), status, at.isoformat(), json.dumps(origin) if origin else None)
        self.put("INSERT INTO interaction_sources VALUES (?,?,'telegram:1',?)", f's{u}', u, str(u))
        self.put('INSERT INTO interaction_requests VALUES (?,?)', f'r{u}', f's{u}')
        if answer:
            turn = self.turn(harness, '', at + dt.timedelta(minutes=1), place=(chat, thread))
            self.put('INSERT INTO interaction_results VALUES (?,?,?)', f'x{u}', turn, answer)
            self.sent(f'r{u}', f'x{u}', **dict(dict(phase=phase, place=(chat, thread)), **(sent or {})))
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
    s.configure(recovery=dict(BLOCK))
    s.old, s.asked = old, []
    monkeypatch.setattr(recovery, 'gather', lambda cfg, *args, **how: GATHER(dict(cfg, gateway_db=str(old.path)), *args, **how))
    s.reader = lambda text: LESSON.replace('{}', f'lesson{len(s.asked)}')

    def turn(cfg, text, place, send, reader):
        def give():
            s.asked.append(text)
            left = dict(state='completed', content=json.dumps(dict(answer=s.reader(text))))
            (place / 'dispatches').mkdir()  # as native Codex leaves it
            (place / 'dispatches' / 'one.json').write_text(json.dumps(left))
        send(give)  # as the adapter does
    monkeypatch.setitem(recovery.TURNS, 'codex', turn)
    monkeypatch.setattr(recovery, 'reader_of', lambda profile: dict(READER(profile), harness='codex'))  # which one it is has its own tests

    s.export = lambda: recovery.export(harvest_sueno.load(s.cfg)[0], harvest.load_profile(str(s.profile_path)), apply=True)[0]
    s.by_id = lambda asked: {rid: record for rid, record in s.pending().items() if rid in asked}
    s.state = lambda: recovery.load(s.profile)
    s.read = lambda *args: recovery.main(['read', *args, '--config', s.cfg])

    def by_hand():
        """Somebody reads one part after another, and the next sleep writes them."""
        while s.read() == 0:
            pass
        s.night()
    s.by_hand = by_hand
    s.files = lambda: sorted((recovery.folder(s.profile) / 'parts').iterdir())
    s.end = lambda rid: json.dumps(dict(items=[], end_code=s.pending()[rid][1]['recovered']['code']))
    s.nothing = lambda rid: s.says(rid, f'<harvest>{s.end(rid)}</harvest>' if s.pending()[rid][1].get('recovered') else 'nothing new')
    s.asleep = lambda *threads: [s.old.topic(t, f'Asleep {t}') or [
        s.old.message(t, f'in {t}, {n}', NOW - 6 * DAY) for n in range(3)] for t in threads]
    s.memories = lambda: {row[3].split('\n\n')[0]: (row[3], json.loads(row[4])) for row in s.rows()}
    return s


def seen(doc, kind='everyone', **who):
    """A record of the core, with who may see it (model.rs Audience)."""
    return dict(doc, audience=dict(kind=kind, **who))


def mark(text, words):
    """The mark of the message that has these words, in a given text."""
    return re.findall(r'\[(e\d+)\]\n', text[:text.index(words)] + '[e0]\n')[-2:][0]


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
    s.old.put("INSERT INTO interaction_voice_inputs VALUES (?,'committed','what the voice said',?)", heard, HUMAN)
    s.old.message(7, 'my password: hunter2hunter2', at)
    said = text_of(s.export())
    for word in ('question 0', 'answer 2', 'never sent', '[voice: its text is not kept]', 'what the voice said', '[withheld secret]'):
        assert word in said
    for word in ('command', '/status', 'another daimon', 'new core', 'kept back', 'too early', 'between Topics', 'nobody', 'hunter2'):
        assert word not in said
    assert said.index('question 0') < said.index('answer 0') < said.index('question 1')
    assert '· Nic · [e1]\n' in said and '· the daimon (fixture.codex@host) · [e2]\n' in said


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
    s.old.sent(f'r{second}', f'x{first}')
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
    s.configure(recovery=dict(BLOCK, leave_out={'100:8': 'a trial'}))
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
    assert s.export() == state  # again, it adds nothing that a part has
    s.old.message(9, 'and more', NOW - 4 * DAY)
    assert {one['messages'] for one in s.export()['left_out']} == {4, 2} and s.state()['parts'] == state['parts']
    s.old.message(9, 'and the third', NOW - 4 * DAY)
    assert 'and the third' in text_of(s.export(), '100:9') and len(s.state()['left_out']) == 1


def test_the_settings_are_checked(night):
    for wrong in (dict(person='Nic'), dict(since='2026-12-01', person=' '), dict(BLOCK, leave_out={'1:2': ''}),
                  dict(BLOCK, other=1), dict(BLOCK, chats=[]), dict(BLOCK, chats='100'), dict(since='2026-12-01', person='N'), 'yes'):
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
    s.configure(recovery=dict(BLOCK, first_question={'100:2': (NOW - 3 * DAY).isoformat()}))
    assert s.export()['parts']


# What is read by hand, and written by the next sleep.

def test_a_sleeping_topic_is_read_by_hand_written_by_the_next_sleep_and_says_who_lived_it(night):
    s = night
    s.reader = lambda text: LESSON.replace('{}', 'lesson1').replace('"kind"', '"from":["e1","e2"],"kind"', 1)
    s.export()
    live = s.by_topic(s.night())
    assert set(live) == {'100:1', '100:2'} and s.asked == []  # the live Topics are asked as ever, and no sleep reads a part
    assert 'recovery: 1 part(s) not read yet' in last_sleep(s) and not any('recovery' in state for state in s.told())
    assert s.read() == 0 and s.read() == 2 and len(s.asked) == 1 and s.rows() == []
    s.night()
    assert 'question 1' in s.asked[0] and 'dmk_recall' not in s.asked[0]
    raw, meta = s.memories()['lesson1']
    assert 'Lived in the Topic "Asleep" by: fixture.codex@host. Read from its text, and written, by: fixture.codex@host.' in raw
    assert {'lived-in:Asleep', 'lived-by:fixture.codex@host', 'read-by:fixture.codex@host'} <= set(meta['evidence'])
    assert not any(e.startswith('range-body') for e in meta['evidence'])
    said = last_sleep(s)
    assert 'learned in Asleep, between' in said and 'lived by fixture.codex@host and read in its text' in said
    assert s.files() == [] and 'recovery:' not in said and len(s.asked) == 1


def test_a_body_that_nobody_kept_is_not_known_and_an_author_stays_the_author(night):
    s = night
    s.old.topic(9, 'Quiet')
    for n in range(3):
        s.old.message(9, f'of Ada {n}', NOW - 8 * DAY, origin=dict(type='user', sender_user=dict(first_name='Ada', id=9)))
    s.export()
    s.reader = lambda text: SAID.replace('"kind"', f'"from":["{mark(text, "of Ada 1")}"],"kind"') if 'of Ada' in text else 'nothing new'
    s.by_hand()
    assert 'These speak in it too: Ada.' in s.asked[1] and 'Nic, forwarding what Ada wrote' in s.asked[1]
    assert 'speak in it too' not in s.asked[0]
    raw, meta = s.memories()['Ada taught us to wait']
    assert 'Said by: Ada' in raw and 'by: not known. Read from its text' in raw
    assert {'said_by:Ada', 'lived-by:not known'} <= set(meta['evidence'])
    assert 'Already in' not in raw  # the reader could not look in memory


def test_what_the_memory_has_already_is_held_and_not_written_twice(night):
    s = night
    s.export()
    s.reader = lambda text: ONE_PRACTICE.format('it was told already, by a hand')
    asked = s.by_topic(s.night())
    s.by_hand()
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
    assert 'recovery: its parts could not be read (JSONDecodeError' in last_sleep(s) and s.read() == 2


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
    assert (parts['100:1']['reader'], parts['100:7']['reader'], parts['100:1']['title']) == ('topic', 'hand', 'CoreClaude')
    asked = s.by_topic(s.night())
    assert set(asked) == {'100:1', '100:2', '100:3'}
    [question] = [e['payload'] for e in s.journal() if e['dedup'] == f"harvest:{asked['100:1']}"]
    question = json.loads(question) if isinstance(question, str) else question
    assert parts['100:1']['file'] in question['text'] and 'dmk_recall' in question['text'] and 'then 0' not in question['text']
    s.says(asked['100:1'], ONE_PRACTICE.format('from its own file').replace('"kind"', '"from":["e2"],"kind"'))
    before = harvest.load_cursors(harvest.state_paths(s.profile)[1])['sessions'].get('core:coreclaude:100:1~2')
    again = s.by_topic(s.night())
    raw, meta = s.memories()['from its own file']
    assert 'Lived in the Topic "CoreClaude" by: fixture.claude@host. Read from its text, and written, by: fixture.claude@host.' in raw
    assert not Path(parts['100:1']['file']).exists() and before is None
    # Its own cursor did not move: now it is asked about what it lived here.
    assert harvest.pending_requests(s.profile)[again['100:1']][1].get('recovered') is None
    assert s.read() == 0 and s.read() == 2 and len(s.asked) == 1 and 'then 0' not in s.asked[0]


def test_a_question_about_a_file_with_no_answer_is_asked_again_and_then_left_out(night, monkeypatch):
    s = night
    lived_there(s)
    s.export()
    for _ in range(9):
        for rid, (_, record) in s.by_id(s.night()).items():
            s.says(rid, 'no block, or nothing usable' if record.get('recovered') else 'nothing new')
    assert next(p for p in s.state()['parts'] if p['conversation'] == '100:1')['why'] == 'its Topic answered 2 times, and no answer was usable'


@pytest.mark.parametrize('text', ['empty', 'an item'])
def test_a_topic_that_was_stopped_early_did_not_read_its_part_and_a_clean_answer_did(night, text):
    s = night
    lived_there(s)
    s.export()
    part, folder = of(s), harvest.state_paths(s.profile)[2]
    path, before = Path(part['file']), Path(part['file']).read_bytes()
    raw = f"<harvest>{{\"items\":[]}}</harvest> {part['code']}" if text == 'empty' else ONE_PRACTICE.format('from its own file')

    def asked():
        for _ in range(4):
            for rid, (_, record) in s.by_id(s.night()).items():
                if record.get('recovered'):
                    return rid
                s.says(rid, 'nothing new')
    rid = asked()
    s.says(rid, raw)
    with closing(sqlite3.connect(core_store(s.profile, 'coreclaude'))) as con:
        con.execute("UPDATE docs SET body=json_set(body, '$.stopped_early', json(?)) WHERE kind='turn' AND EXISTS "
                    "(SELECT 1 FROM json_each(body, '$.originals') WHERE value=?)", ('{"reason": "refusal"}', f'o-{rid[:12]}'))
        con.commit()
    second = asked()
    assert second != rid and path.read_bytes() == before and not (folder / f'{rid}.json').exists() and s.rows() == []
    s.says(second, raw)
    s.night()
    assert not path.exists() and (folder / f'{second}.json').exists()


def test_with_one_place_the_live_question_goes_first(night):
    s = night
    lived_there(s, thread=2)
    s.configure(max_requests_per_sleep=1)
    s.export()
    [rid] = s.night()
    assert not harvest.pending_requests(s.profile)[rid][1].get('recovered')


def test_the_part_of_a_topic_that_is_not_asked_any_more_is_read_by_hand(night):
    s = night
    lived_there(s)
    s.export()
    value = json.loads(s.profile_path.read_text())
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:1']
    s.profile_path.write_text(json.dumps(value))
    s.by_hand()
    assert len(s.asked) == 2 and any('then 0' in text for text in s.asked)


def test_what_a_topic_lived_in_the_core_before_its_first_question_is_its_own_part(night):
    s = night
    at = int((NOW - 18 * DAY).timestamp() * 1000)
    docs = []
    for n in range(3):
        oid, tid = f'o-early{n}', f't-e{n + 10:010d}'
        docs += [('original', dict(id=oid, conversation='100:2', author=dict(kind='human', id=str(HUMAN)), text=f'early {n}', audience=dict(kind='everyone'),
                                   receipts=dict(reception=at + n), envelope=dict(raw=dict(message={'from': {'first_name': 'Nic'}})))),
                 ('turn', dict(id=tid, session='100:2~1', conversation='100:2', originals=[oid],
                               state=dict(state='finished', result=dict(result='completed'), at=at + n))),
                 ('delivery', seen(core_delivery(tid, f'reply {n}', covers=[oid], surface='telegram'))),
                 ('delivery', seen(core_delivery(tid, 'a word to another Topic', covers=[oid], surface='internal')))]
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
    recovery.export(cfg, asleep, apply=True)
    s.by_hand()
    assert any('long ago' in text for text in s.asked)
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

def limits(credits=(False, False), used=3, **more):
    """What the app-server of Codex 0.167.0 says of the account, before a turn completes, as seen with a false provider."""
    return dict(dict(limitId='codex', limitName=None, normalModelSlug=None, primary=dict(usedPercent=used, windowDurationMins=10080, resetsAt=9),
                     secondary=None, credits=credits and dict(hasCredits=credits[0], unlimited=credits[1], balance='5'),
                     individualLimit=None, spendControlReached=None, planType='pro', rateLimitReachedType=None), **more)


@pytest.fixture
def native(night, monkeypatch):
    import bounded_native_turn
    s = night
    monkeypatch.setitem(recovery.TURNS, 'codex', TURN)  # only this: the stand-ins of the other fixtures stay
    catalog, credential = s.tmp / 'catalog.json', s.tmp / 'auth.json'
    catalog.write_text(json.dumps(dict(models=[dict(
        slug='gpt-6.2-sol', apply_patch_tool_type=None, shell_type='disabled', experimental_supported_tools=[],
        supports_search_tool=False, node_repl_disabled=True, supported_reasoning_levels=[dict(effort='low')])])))
    credential.write_text('{}')
    worker = json.loads(s.worker.read_text())
    s.worker.write_text(json.dumps(dict(worker, review=dict(binary='/bin/codex', catalog=str(catalog), credential_file=str(credential)))))
    s.wire, s.limits, run_turn = [], [limits()], bounded_native_turn.run_turn

    class Wire:
        """The reader's program, up to its provider: `s.wire` has what the provider would get, and only once it is authorized."""

        def __init__(self, process, deadline):
            self.argv, self.frames = process.argv, self.exchange()

        def send(self, packet):
            self.last = packet

        def receive(self):
            return next(self.frames)

        def exchange(self):
            yield dict(id=1, result={})
            yield dict(id=2, result=dict(thread=dict(id='t'), model='gpt-6.2-sol', modelProvider='openai'))
            asked = self.last['params']
            attempt = dict(threadId='t', cycleId=asked['providerReservationCycleId'], attemptId=str(uuid.uuid4()), ordinal=1)
            yield dict(id=70, method='turn/providerAttempt/reserve', params=dict(
                attempt, **{key: asked['allowance'][key] for key in ('maxRequestBytes', 'deadlineUnixMs')}))
            assert self.last['result']['authorized'] is True
            request = dict(self.request, text=asked['turn']['input'][0]['text'])
            s.wire.append((self.argv, request))
            reply = s.reply(request) if callable(s.reply) else s.reply
            if isinstance(reply, Exception):
                raise reply
            yield dict(id=71, method='turn/providerAttempt/usage', params=dict(
                attempt, model='gpt-6.2-sol', responseId='r', tokenUsage=dict(inputTokens=1, outputTokens=1, totalTokens=2)))
            yield dict(id=3, result=dict(turn=dict(id='n')))
            yield dict(method='item/completed', params=dict(threadId='t', turnId='n', item=dict(
                type='agentMessage', text=json.dumps(dict(answer=reply)))))
            for said in s.limits:
                yield dict(method='account/rateLimits/updated', params=dict(rateLimits=said))
            yield dict(method='turn/completed', params=dict(threadId='t', turn=dict(id='n', status='completed')))

    class Program:
        def __init__(self, argv, **how):
            self.argv = argv

        def __enter__(self):
            return self

        def __exit__(self, *error):
            pass

        def poll(self):
            return 0

    def run(wire, **request):
        wire.request = request
        return run_turn(wire, **request)
    monkeypatch.setattr(bounded_native_turn, 'subprocess', SimpleNamespace(Popen=Program, PIPE=None, DEVNULL=None))
    monkeypatch.setattr(bounded_native_turn, 'Stdio', Wire)
    monkeypatch.setattr(bounded_native_turn, 'run_turn', run)
    s.place = s.tmp / 'place'

    def turn(text='a text'):
        TURN(harvest_sueno.load(s.cfg)[0], text, s.place, lambda do: do(), dict(CODEX))
        return recovery.SAID['codex'](s.place)['text']
    s.turn = turn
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


def test_the_command_says_only_counts(night, capsys):
    s = night
    s.configure(gateway_db=str(s.old.path))
    assert recovery.main(['export', '--config', s.cfg]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)['written'] is False and 'question' not in out and s.state() is None
    assert recovery.main(['export', '--config', s.cfg, '--apply']) == 0 and recovery.main(['status', '--config', s.cfg]) == 0
    assert json.loads(capsys.readouterr().out.split('\n{')[-1].join(['{', '']))['conversations']['100:7']['parts'] == 1
    assert sueno_watch.stop_present(json.loads(Path(s.cfg).read_text())) is False


# What a Topic is asked about its own file.

def of(s, conversation='100:1'):
    return next(p for p in s.state()['parts'] if p['conversation'] == conversation)


def test_a_part_whose_question_never_reached_its_topic_keeps_its_count_and_its_text(night):
    s = night
    lived_there(s)
    s.export()
    s.control(engine='old')
    for _ in range(8):
        s.night()
    assert not of(s).get('why') and Path(of(s)['file']).exists()
    s.control()
    for _ in range(4):
        for rid, (_, record) in s.pending().items():
            s.nothing(rid)
        s.night()
    assert of(s)['id'] in recovery.read_parts(s.profile) and not Path(of(s)['file']).exists()


def test_a_part_is_not_over_while_its_core_has_the_question(night):
    s = night
    lived_there(s)
    s.export()
    asked = s.by_topic(s.night())
    s.says(asked['100:1'], 'no block, or nothing usable')
    for _ in range(6):  # asked again, and its core only keeps the question
        for rid, (conversation, record) in s.pending().items():
            if record.get('recovered') and rid != asked['100:1']:
                put_docs(core_store(s.profile, 'coreclaude'), harvest_original(rid, conversation='100:1'))
                late = rid
            elif not record.get('recovered'):
                s.nothing(rid)
        s.night()
    assert late not in s.pending() and not of(s).get('why') and Path(of(s)['file']).exists()
    s.says(late, f"<harvest>{json.dumps(dict(items=[], end_code=of(s)['code']))}</harvest>")
    s.night()
    assert of(s)['id'] in recovery.read_parts(s.profile) and not of(s).get('why') and not Path(of(s)['file']).exists()


def test_a_topic_with_several_parts_is_also_asked_what_it_lives_now(night, monkeypatch):
    s = night
    monkeypatch.setattr(recovery.cut, '__defaults__', (300,))
    lived_there(s, count=6)
    s.export()
    seen = []
    for n in range(4):
        lived(s.tmp, 'coreclaude', 0.05 * (4 - n), first=50 + n)
        rid = s.by_topic(s.night())['100:1']
        seen.append(bool(s.pending()[rid][1].get('recovered')))
        s.nothing(rid)
    assert seen == [True, False, True, False]


def test_a_part_asked_to_a_topic_that_leaves_the_profile_is_read_once(night):
    s = night
    lived_there(s)
    s.export()
    s.reader = lambda text: LESSON.replace('{}', f'lesson{len(s.asked)}') if 'then 0' in text else 'nothing new'
    asked = s.by_topic(s.night())['100:1']
    whole = s.profile_path.read_text()
    value = json.loads(whole)
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:1']
    s.profile_path.write_text(json.dumps(value))
    s.by_hand()
    assert not any('then 0' in text for text in s.asked)  # its question still waits
    for _ in range(3):
        s.by_hand()
    assert sum('then 0' in text for text in s.asked) == 1 and len(s.rows()) == 1
    s.profile_path.write_text(whole)
    s.says(asked, ONE_PRACTICE.format('the same fact told with other words by its own Topic'))
    s.night()
    s.night()
    assert len(s.rows()) == 1 and sum((a.get('recovered') or {}).get('id') == of(s)['id'] for _, a in harvest.saved_answers(s.profile)) == 1


def test_nothing_new_from_a_topic_that_does_not_show_it_read_its_file_is_not_a_reading(night):
    s = night
    lived_there(s)
    s.export()
    rid = s.by_topic(s.night())['100:1']
    question = json.dumps([e['payload'] for e in s.journal() if e['dedup'] == f'harvest:{rid}'])
    assert 'end_code' in question and of(s)['code'] not in question and Path(of(s)['file']).read_text().rstrip().endswith(of(s)['code'] + ')')
    s.says(rid, 'nothing new, I could not open the file')
    s.night()
    assert of(s)['id'] not in recovery.read_parts(s.profile) and Path(of(s)['file']).exists()
    assert 'without the code of the last line' in last_sleep(s)


def test_what_somebody_said_is_not_harvested_is_not_read_either(night):
    s = night
    lived_there(s)
    s.export()
    value = json.loads(s.profile_path.read_text())
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:1']
    s.profile_path.write_text(json.dumps(value))
    s.configure(not_harvested={'100:1': 'its person said so'})
    s.by_hand()
    assert not any('then 0' in text for text in s.asked) and Path(of(s)['file']).exists()
    assert 'recovery:' not in last_sleep(s) and s.read(of(s)['id'][:8]) == 2
    s.old.message(1, 'after that word', NOW - 1 * DAY)
    assert len([p for p in s.export()['parts'] if p['conversation'] == '100:1']) == 1 and len(s.files()) == 1
    assert ('100:1', 'its person said so') in [(one['conversation'], one['why']) for one in s.state()['left_out']]


# Exported again, put back, and the end.

def early(s, conversation='100:2'):
    """What a Topic lived in the core before its first question."""
    at, docs = int((NOW - 18 * DAY).timestamp() * 1000), []
    for n in range(3):
        oid, tid = f'o-early{n}', f't-e{n + 10:010d}'
        docs += [('original', dict(id=oid, conversation=conversation, author=dict(kind='human', id=str(HUMAN)), text=f'early {n}', audience=dict(kind='everyone'),
                                   receipts=dict(reception=at + n), envelope={})),
                 ('turn', dict(id=tid, session=f'{conversation}~1', conversation=conversation, originals=[oid],
                               state=dict(state='finished', result=dict(result='completed'), at=at + n)))]
    put_docs(core_store(s.profile), *docs)
    s.budget(initial_lookback_days=10)


def test_a_topic_that_was_held_at_the_export_is_told_and_a_later_one_adds_what_it_lived(night):
    s = night
    early(s)
    lived_there(s, thread=2)
    set_owner(flag_path(s.tmp), '100:2', 'old')
    state = s.export()
    assert 'early 0' not in text_of(state, '100:2') and [one['conversation'] for one in state['not_yet']] == ['100:2']
    set_owner(flag_path(s.tmp), '100:2', 'new')
    state = s.export()
    mine = [p for p in state['parts'] if p['conversation'] == '100:2']
    assert [(p['n'], p['of']) for p in mine] == [(1, 1), (2, 2)] and state['not_yet'] == []  # a part keeps the header it was cut with
    texts = [Path(p['file']).read_text() for p in mine]
    assert 'then 0' in texts[0] and 'early 0' in texts[1] and 'then 0' not in texts[1]
    assert len(s.export()['parts']) == len(state['parts'])


def test_what_is_written_after_the_export_is_added_by_the_next(night):
    s = night
    s.export()
    for n in range(4):
        s.old.message(7, f'later {n}', NOW - n * dt.timedelta(hours=1), answer=f'late answer {n}')
    s.by_hand()
    assert len(s.export()['parts']) == 2
    [path] = s.files()
    assert 'later 0' in path.read_text() and 'late answer 3' in path.read_text() and 'question 0' not in path.read_text()


def test_what_was_left_out_is_put_back_with_one_command(night, capsys):
    s = night
    s.old.topic(9, 'Short')
    s.old.message(9, 'only one', NOW - 5 * DAY)
    [part] = s.export()['parts']
    assert recovery.main(['leave-out', part['id'][:8], '--why', 'no', '--config', s.cfg]) == 0 and s.read() == 2
    assert recovery.main(['again', 'nothing-such', '--config', s.cfg]) == 2
    assert recovery.main(['again', part['id'][:8], '--config', s.cfg]) == 0 and s.read() == 0
    capsys.readouterr()
    assert recovery.main(['status', '--config', s.cfg]) == 0
    [short] = json.loads(capsys.readouterr().out)['left_out']
    assert recovery.main(['again', short['name'], '--config', s.cfg]) == 0 and s.read() == 0
    assert 'only one' in s.asked[1] and s.state()['left_out'] == []


def test_what_was_left_out_keeps_its_text_and_comes_back_with_it(night, capsys):
    s = night
    s.export()
    [path] = s.files()
    before = path.read_text()
    s.old.put("DELETE FROM incoming_updates WHERE payload_json LIKE '%question 1%'")  # it does not need its store
    assert recovery.main(['leave-out', '100:7', '--why', 'no', '--config', s.cfg]) == 0
    assert path.read_text() == before and s.state()['parts'][0]['why']
    path.write_text(before[:-9])
    assert recovery.main(['again', '100:7', '--config', s.cfg]) == 2 and 'export --apply' in capsys.readouterr().err
    path.write_text(before)
    assert recovery.main(['again', '100:7', '--config', s.cfg]) == 0
    assert s.read() == 0 and before in s.asked[-1]


def test_the_same_words_from_the_app_are_kept_and_the_gateways_own_copy_is_not(night):
    s, at = night, NOW - 5 * DAY
    s.old.message(8, 'yes, go on', at)
    s.old.message(7, 'yes, go on', at)

    def put(iid, thread, when, surface, turn=None):
        s.old.put('INSERT INTO conversation_inputs VALUES (?,?,?,?,?)', iid, HUMAN, turn, json.dumps(dict(
            text='yes, go on', entry=dict(chat_id=100, thread_id=thread), client=dict(surface=surface))), when.isoformat())
    put('copy', 7, at + dt.timedelta(seconds=2), 'telegram')
    put('app', 7, at + dt.timedelta(hours=5), 'daimonapp-web', s.old.turn('codex', 'answered in the app', at + dt.timedelta(hours=5)))
    state = s.export()
    assert text_of(state).count('yes, go on') == 2 and 'answered in the app' in text_of(state) and not state['unknown_writers']


# Who lived it and who said it, where it is not a record.

def test_a_note_and_a_proposal_say_who_lived_it_when_who_read_it_and_who_said_it(night):
    s = night
    outbox = s.tmp / 'proposals'
    value = json.loads(s.profile_path.read_text())
    value.setdefault('routing', {}).update(skills=dict(outbox=str(outbox)), context=dict(outbox=str(outbox)),
                                           experiments=[dict(name='tea', log=str(s.tmp / 'tea.md'))])
    s.profile_path.write_text(json.dumps(value))
    s.export()
    s.reader = lambda text: '<harvest>' + json.dumps(dict(items=[
        dict(kind='project', text='the garden opens', destination='project', said_by='Ada'),
        dict(kind='lesson', text='water it', destination='skill_change', target='garden', said_by='Ada'),
        dict(kind='lesson', text='ask first', destination='context', said_by='Ada'),
        dict(kind='lesson', text='black tea', destination='experiment', target='tea', said_by='Ada')])) + '</harvest>'
    s.by_hand()
    [note] = (Path(s.profile['state_dir']) / 'project-notes').iterdir()
    texts = [note.read_text(), (s.tmp / 'tea.md').read_text(), *(p.read_text() for p in outbox.iterdir())]
    assert len(texts) == 4
    for text in texts:
        assert 'Ada' in text and 'lived in the Topic' in text and 'Asleep' in text and 'fixture.codex@host' in text
        assert f'from {(NOW - 15 * DAY):%Y-%m-%d} to {(NOW - 13 * DAY):%Y-%m-%d}' in text and 'read from its text' in text
    assert texts[0].startswith(f'- {(NOW - 13 * DAY):%Y-%m-%d} ')


def test_what_was_read_by_hand_is_not_counted_as_arrived_from_its_topic(night):
    s = night
    s.export()
    s.by_hand()
    assert '100:7' not in harvest.accepted_dates(s.profile)


# No test reaches the sleep's real service.

def test_a_test_that_asks_the_service_manager_fails(native, systemctl_guard):
    s = native
    s.reply = 'nothing new'
    s.export()
    s.by_hand()  # with the turn of the wire too, the sleep's starter is a stand-in
    assert systemctl_guard.take() == []
    for command in (['systemctl', '--user', 'start', 'x.service'], ['sh', '-c', 'systemctl --user start y.service']):
        assert subprocess.run(command).returncode == 9
    with pytest.raises(AssertionError, match='x.service.*y.service'):
        systemctl_guard.check()


# The second reading.

def test_one_part_is_left_out_and_no_other_of_its_conversation(night, monkeypatch, capsys):
    s = night
    monkeypatch.setattr(recovery.cut, '__defaults__', (200,))
    first, *others = s.export()['parts']
    assert others
    assert recovery.main(['leave-out', '100:7', '--why', 'no', '--config', s.cfg]) == 2
    assert first['id'][:8] in capsys.readouterr().err and not any(p.get('why') for p in s.state()['parts'])
    assert recovery.main(['leave-out', first['id'][:8], '--why', 'no', '--config', s.cfg]) == 0
    assert [bool(p.get('why')) for p in s.state()['parts']] == [True] + [False] * len(others)
    assert {str(p) for p in s.files()} == {p['file'] for p in [first, *others]}


def test_what_is_not_harvested_after_the_export_waits_as_it_was_and_comes_back(night):
    s = night
    early(s)
    s.export()
    files = {path: path.read_bytes() for path in s.files()}
    whole, value = s.profile_path.read_text(), json.loads(s.profile_path.read_text())
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:2']
    s.profile_path.write_text(json.dumps(value))
    s.configure(not_harvested={'100:2': 'its person said so', '100:7': 'this one too'})
    s.by_hand()
    assert 'recovery:' not in last_sleep(s) and s.asked == []
    assert {path: path.read_bytes() for path in s.files()} == files and len(files) == 2
    s.profile_path.write_text(whole)
    s.configure(not_harvested={})
    s.by_hand()
    assert len(s.asked) == 1 and 'question 0' in s.asked[0] and Path(of(s, '100:2')['file']).read_text().count('early') == 3
    assert 'recovery: 1 part(s) not read yet' in last_sleep(s)
    for _ in range(3):
        for rid in s.pending():
            s.nothing(rid)
        s.night()
    assert 'recovery:' not in last_sleep(s) and s.files() == []


# The second reading of #179. 1: whose a text is, before it is read.

GUEST = dict(id=222, is_bot=False, first_name='Ada')


@pytest.fixture
def handled(monkeypatch):
    """Every text that the exporter made something of."""
    texts, was = [], recovery.message_event

    def event(at, message, *args, **how):
        texts.append(json.dumps([message, how.get('text')]))
        return was(at, message, *args, **how)
    monkeypatch.setattr(recovery, 'message_event', event)
    return texts


def test_a_chat_that_nobody_authorized_is_not_read(night, handled):
    s = night
    for n in range(3):
        s.old.message(0, f'foreign {n}', NOW - 6 * DAY, chat=222, sender=GUEST, answer=f'reply {n}')
    state = s.export()
    assert {p['conversation'] for p in state['parts']} == {'100:7'} and not any('foreign' in text for text in handled)
    assert state['left_out'] == [] and state['outside'] == 3



def test_an_answer_is_read_only_where_it_was_sent_and_for_whom(night):
    s, at = night, NOW - 6 * DAY
    s.old.message(7, 'one', at, answer='for another person', sent=dict(human=222))
    s.old.message(7, 'two', at, answer='said in another chat', sent=dict(place=(222, 0)))
    s.old.message(7, 'three', at, answer='said in another Topic', sent=dict(place=(100, 9)))
    s.old.message(7, 'four', at, answer='between Topics', sent=dict(internal=True))
    for n, turn in enumerate((dict(human=222), dict(place=(222, 0)), dict(handoff=1))):
        s.old.topic(0, 'Elsewhere', chat=222)
        u = s.old.message(7, f'turn {n}', at)
        s.old.put('UPDATE incoming_updates SET turn_id=? WHERE update_id=?', s.old.turn('codex', f'kept elsewhere {n}', at, **turn), u)
    u = s.old.message(7, 'five', at, answer='refused by its place', sent=dict(place=(222, 0)))  # nor from its turn
    s.old.put("UPDATE turns SET assistant_text='the same, from its turn' WHERE id=?", u + 1)
    s.old.put('UPDATE incoming_updates SET turn_id=? WHERE update_id=?', u + 1, u)
    said = text_of(s.export())
    for word in ('one', 'two', 'three', 'four', 'five', 'answer 0'):
        assert word in said
    for word in ('another person', 'another chat', 'another Topic', 'between', 'elsewhere', 'its place', 'its turn'):
        assert word not in said


def test_a_guest_of_an_authorized_space_stays_with_their_name(night):
    s = night
    s.configure(recovery=dict(BLOCK, chats=['100', '-300']))
    s.old.topic(4, 'Shared', chat=-300)
    for n in range(3):
        s.old.message(4, f'of the guest {n}', NOW - 6 * DAY, chat=-300, sender=GUEST, answer=f'to the guest {n}', sent=dict(human=222))
    state = s.export()
    said = text_of(state, '-300:4')
    assert said.count('· Ada') == 3 and 'to the guest 2' in said
    assert next(p for p in state['parts'] if p['conversation'] == '-300:4')['others'] == ['Ada']


@pytest.mark.parametrize('beings', [(OTHER_BEING,), (FIXTURE_BEING, OTHER_BEING), (None,)])
def test_the_old_store_of_another_being_is_not_read(night, handled, beings):
    """Also with the same name in the labels: the name of a pool is no authorization."""
    s = night
    s.old.put('UPDATE turns SET execution_body=NULL')
    for being in beings:
        s.old.turn('codex', 'x', NOW - 5 * DAY, being=being)
    with pytest.raises(ValueError, match='do not say that it is of this being'):
        s.export()
    assert s.state() is None and handled == []


def test_what_the_core_keeps_for_another_person_is_not_read(night, handled):
    s = night
    early(s)
    at, docs = int((NOW - 18 * DAY).timestamp() * 1000), []
    for n, audience in enumerate([dict(kind='human', id='222')] * 3 + [dict(kind='conversation', id='100:9'), None]):
        oid, tid = f'o-private{n}', f't-e{n + 40:010d}'
        docs += [('original', dict(id=oid, conversation='100:2', author=dict(kind='human', id=str(HUMAN)), text=f'private {n}',
                                   receipts=dict(reception=at), envelope={}, audience=audience)),
                 ('turn', dict(id=tid, session='100:2~1', conversation='100:2', originals=[oid], state=dict(state='finished', at=at))),
                 ('delivery', dict(core_delivery(tid, f'secret reply {n}', covers=[oid], surface='telegram'), audience=audience))]
    # Of the conversation: what only its person sees, and three answers that are not for here.
    docs += [('original', dict(id='o-own', conversation='100:2', author=dict(kind='human', id=str(HUMAN)), text='only for me',
                               receipts=dict(reception=at), envelope={}, audience=dict(kind='human', id=str(HUMAN)))),
             ('turn', dict(id='t-e0000000050', session='100:2~1', conversation='100:2', originals=['o-own', 'o-private0'],
                           state=dict(state='finished', at=at)))]
    for text, kind, who, conversation, covers in (
            ('own answer', 'human', dict(id=str(HUMAN)), '100:2', ['o-own']), ('hidden 1', 'human', dict(id='222'), '100:2', ['o-own']),
            ('hidden 2', 'everyone', {}, '222:0', ['o-own']), ('hidden 3', 'everyone', {}, '100:2', ['o-private0'])):
        docs.append(('delivery', seen(core_delivery('t-e0000000050', text, covers=covers, surface='telegram', conversation=conversation),
                                      kind, **who)))
    put_docs(core_store(s.profile), *docs)
    said = text_of(s.export(), '100:2')
    assert 'early 0' in said and 'only for me' in said and 'own answer' in said
    assert 'private' not in said and 'secret' not in said and 'hidden' not in said
    assert not any('private' in text for text in handled)


def test_what_was_written_in_the_app_is_answered_in_its_chat(night):
    s = night
    early(s)
    put_docs(core_store(s.profile), *[('delivery', seen(core_delivery(
        't-e0000000010', text, covers=['o-early0'], surface='web', conversation=place))) for text, place in (
            ('in the app', '100:1'), ('of another chat', '222:1'))])
    said = text_of(s.export(), '100:2')
    assert 'in the app' in said and 'another chat' not in said


# 2: what is not to be harvested is not, at any step of a move.

@pytest.fixture
def admissions(monkeypatch):
    """The conversations that something was sent to."""
    sent, was = [], harvest_sueno.flag

    def flag(cfg, *args, send=None):
        if args[0] != 'admit' or 'recovery, low priority' not in args[-1]:
            return was(cfg, *args)

        def counted(do):
            def effect():
                sent.append(args[1])
                return do()
            return send(effect)
        if send:
            return was(cfg, *args, send=counted)
        sent.append(args[1])
        return was(cfg, *args)
    monkeypatch.setattr(harvest_sueno, 'flag', flag)
    return sent


def test_a_part_of_a_topic_that_is_moving_is_not_asked(night, admissions):
    """The exclusion is written before the Topic leaves the inventory: its file is whole and its entry can be asked."""
    s = night
    lived_there(s)
    s.export()
    s.configure(not_harvested={'100:1': 'it moves'})
    cfg, profile, _ = harvest_sueno.load(s.cfg)
    assert Path(of(s)['file']).exists() and harvest.eligibility(profile)['coreclaude'] is None
    assert recovery.askable(cfg, profile, set(), 'a-wake') == ([], [])
    s.night()
    assert admissions == [] and not any(r.get('recovered') for _, r in s.pending().values())


@pytest.mark.parametrize('when', ['chosen', 'planned', 'sent'])
def test_an_exclusion_that_arrives_later_stops_the_question_and_its_retry(night, admissions, monkeypatch, when):
    s, ask, askable = night, recovery.ask, recovery.askable
    lived_there(s)
    s.export()

    def away():
        s.configure(not_harvested={'100:1': 'it moves'})

    def sleep():
        for rid in s.night():
            if not s.pending()[rid][1].get('recovered'):
                s.nothing(rid)
        s.sh('night')
    if when == 'chosen':
        monkeypatch.setattr(recovery, 'askable', lambda *args: (askable(*args), away())[0])
    if when == 'planned':
        monkeypatch.setattr(recovery, 'ask', lambda *args: (ask(*args), away())[0])
    sleep()
    before = len(admissions)
    if when == 'sent':
        assert before
        away()
    monkeypatch.setattr(recovery, 'askable', askable)
    monkeypatch.setattr(recovery, 'ask', ask)
    for _ in range(2):
        sleep()
    assert len(admissions) == before and (before or when != 'sent')
    s.configure(not_harvested={})
    for _ in range(4):
        sleep()
    assert len(admissions) > before or when == 'sent'  # what its core has is not sent twice


# 3: the mark that a part was read is only for the text that was made, whole.

DAMAGE = dict(cut=lambda text: text[:len(text) // 2], no_end=lambda text: text[:text.rindex('\n(The text ends')],
              changed=lambda text: text.replace('answer 1', 'answer 9'), empty=lambda text: '')


@pytest.mark.parametrize('damage', DAMAGE)
def test_a_text_that_is_not_whole_is_not_read_and_waits_until_an_export_gives_it_again(night, capsys, damage):
    s = night
    s.export()
    [path] = s.files()
    whole = path.read_text()
    path.write_text(DAMAGE[damage](whole))
    s.old.put("UPDATE turns SET private_handoff=1")  # and now the store does not give the same one
    assert s.read(recovery.name_of(of(s, '100:7'))) == 2 and 'its text is not whole' in capsys.readouterr().err
    s.export()
    assert s.read() == 2 and s.state()['short']['100:7'] == dict(title='Asleep', cut=1, gave=0)
    s.old.put("UPDATE turns SET private_handoff=0")
    assert s.read() == 2 and path.read_text() != whole  # nobody makes it again by itself
    capsys.readouterr()
    assert recovery.main(['status', '--config', s.cfg]) == 0 and 'its text is not whole' in json.loads(capsys.readouterr().out)['parts_left'][0]['waits_for']
    s.export()
    assert path.read_text() == whole and not s.state()['short'] and s.asked == []
    assert s.read() == 0 and whole in s.asked[0]


def test_a_file_is_published_whole_or_not_at_all(night):
    s = night
    s.export()
    [path] = s.files()
    cfg, before = harvest_sueno.load(s.cfg)[0], path.read_text()
    with pytest.raises(UnicodeEncodeError):  # the writing stops in the middle
        recovery.write_text(cfg, of(s, '100:7'), before + '\ud800')
    assert path.read_text() == before
    recovery.write_text(cfg, of(s, '100:7'), before + 'more')
    assert path.read_text() == before + 'more' and s.files() == [path] and stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_topic_is_not_asked_about_a_file_that_is_not_whole(night, admissions, monkeypatch):
    s, ask = night, recovery.ask
    lived_there(s)
    s.export()
    path = Path(of(s)['file'])
    whole = path.read_text()

    def then_cut(*args):
        rid = ask(*args)
        path.write_text(whole[:90])
        return rid
    monkeypatch.setattr(recovery, 'ask', then_cut)
    [rid] = [r for r in s.night() if s.pending()[r][1].get('recovered')]
    assert admissions == [] and 'its text is not whole' in s.pending()[rid][1]['held']['reason']
    cfg, profile, _ = harvest_sueno.load(s.cfg)
    assert recovery.askable(cfg, profile, set(), 'a-wake') == ([], [])
    monkeypatch.undo()


def test_a_text_with_other_line_ends_is_the_one_that_was_made(night):
    s = night
    s.old.message(7, 'one\r\ntwo\rthree', NOW - 6 * DAY)
    s.export()
    assert recovery.condition(harvest_sueno.load(s.cfg)[0], of(s, '100:7')) == 'whole'
    assert s.read() == 0 and len(s.asked) == 1


# 4: each item by its own events.

def items(*all_of_them):
    return '<harvest>' + json.dumps(dict(items=[dict(dict(kind='lesson', destination='dmk', why_durable='w'), **one)
                                                for one in all_of_them])) + '</harvest>'


@pytest.mark.parametrize('reader', ['hand', 'topic'])
def test_each_item_says_only_the_bodies_and_the_authors_of_its_own_events(night, reader):
    s, thread = night, 7 if reader == 'hand' else 1
    if reader == 'topic':
        lived_there(s)  # by claude
    s.old.message(thread, 'the second', NOW - 8 * DAY, answer='by another body', harness='agy')
    s.old.message(thread, 'the third', NOW - 7 * DAY, answer='by nobody known', harness=None)
    s.export()
    first = 'fixture.codex@host' if reader == 'hand' else 'fixture.claude@host'
    text = text_of(s.state(), f'100:{thread}')
    of_it = lambda *words: [mark(text, w) for w in words]  # noqa: E731
    old, new = ('question 0', 'answer 0') if reader == 'hand' else ('then 0', 'and 0')
    answer = items(dict(text='walk slowly uphill', **{'from': of_it(old, new)}),
                   dict(text='bread needs patience', **{'from': ['[%s]' % m for m in of_it('the second', 'by another body')]}),
                   dict(text='rivers remember stones', **{'from': of_it(new, 'by another body')}),
                   dict(text='lamps want oil', **{'from': of_it('the second')}), dict(text='gates creak nightly'),
                   dict(text='snow muffles footsteps', **{'from': of_it(new) + ['e99']}),
                   dict(text='foxes cross early', **{'from': of_it('by nobody known')}))
    s.reader = lambda text: answer if reader == 'hand' else 'nothing new'
    asked = s.by_topic(s.night())
    if reader == 'hand':
        s.by_hand()
    else:
        s.says(asked['100:1'], answer)
        s.night()
    found = {title: {e.split(':', 1)[0]: e.split(':', 1)[1] for e in meta['evidence']} for title, (_, meta) in s.memories().items()}
    one_of = f'not known (one of: {first}, fixture.agy@host, a body that is not known)'
    assert {title: e['lived-by'] for title, e in found.items()} == {
        'walk slowly uphill': first, 'bread needs patience': 'fixture.agy@host', 'rivers remember stones': f'{first}, fixture.agy@host',
        'lamps want oil': one_of, 'gates creak nightly': one_of, 'snow muffles footsteps': one_of, 'foxes cross early': one_of}
    assert {title: e['said_by'] for title, e in found.items()} == {
        'walk slowly uphill': 'Nic', 'bread needs patience': 'Nic', 'rivers remember stones': 'the daimon', 'lamps want oil': 'Nic',
        'gates creak nightly': 'not known (one of: Nic)', 'snow muffles footsteps': 'not known (one of: Nic)',
        'foxes cross early': 'the daimon'}
    assert re.fullmatch(r'update:\d+ result:x\d+', found['walk slowly uphill']['events'])
    assert found['gates creak nightly']['events'] == found['snow muffles footsteps']['events'] == 'not known'
    assert {e['read-by'] for e in found.values()} == {'fixture.codex@host' if reader == 'hand' else 'fixture.claude@host'}
    raw = s.memories()['bread needs patience'][0]
    assert 'by: fixture.agy@host. Read from its text, and written, by: ' in raw and first not in raw.split('Read from')[0]


def test_an_author_that_is_not_known_is_never_the_paired_person(night):
    s = night
    s.old.topic(9, 'Quiet')
    for n in range(3):
        s.old.message(9, f'whose {n}', NOW - 6 * DAY, sender={'is_bot': False})
    s.reader = lambda text: items(dict(text='tides keep time', said_by='Nic', **{'from': [mark(text, 'whose 0')]}),
                                  dict(text='moss points north', **{'from': [mark(text, 'whose 0')]})) if 'whose' in text else 'nothing new'
    state = s.export()
    assert 'Nic' not in text_of(state, '100:9') and next(
        p for p in state['parts'] if p['conversation'] == '100:9')['others'] == ['an author that is not known']
    s.by_hand()
    said = {title: [e for e in meta['evidence'] if e.startswith('said')] for title, (_, meta) in s.memories().items()}
    assert said == {'tides keep time': ['said_by:not known (one of: an author that is not known); its reader named Nic'],
                    'moss points north': ['said_by:an author that is not known']}


def test_somebody_with_the_name_of_the_person_is_somebody_else(night):
    s = night
    s.configure(recovery=dict(BLOCK, chats=['100', '-300']))
    s.old.topic(4, 'Shared', chat=-300)
    s.old.message(4, 'of the pair', NOW - 6 * DAY, chat=-300)
    for n in range(2):
        s.old.message(4, f'of the other {n}', NOW - 6 * DAY, chat=-300, sender=dict(id=222, is_bot=False, first_name='nic'))
    s.old.message(4, 'handed on', NOW - 6 * DAY, chat=-300, origin=dict(type='user', sender_user=dict(first_name='Nic', id=9)))
    s.reader = lambda text: items(
        dict(text='kites need wind', **{'from': [mark(text, 'of the other 1')]}),
        dict(text='wells need rope', said_by='Nic', **{'from': [mark(text, 'handed on')]}),
        dict(text='doors need hinges', **{'from': [mark(text, 'of the pair')]})) if 'of the pair' in text else 'nothing new'
    said = text_of(s.export(), '-300:4')
    assert '· nic (another person of that name) · [e2]' in said and '· Nic, forwarding what Nic (another person of that name) wrote · [e4]' in said
    s.by_hand()
    found = {title: [e for e in meta['evidence'] if e.startswith('said')] for title, (_, meta) in s.memories().items()}
    assert found == {
        'kites need wind': ['said-by-id:222', 'said_by:nic (another person of that name)'],
        'wells need rope': ['said-by-id:9', 'said_by:Nic (another person of that name)'],
        'doors need hinges': [f'said-by-id:{HUMAN}', 'said_by:Nic']}
    assert all('read-by:fixture.codex@host' in meta['evidence'] for _, meta in s.memories().values())


def test_the_core_keeps_who_wrote_it_when_that_is_no_number(night):
    s = night
    early(s)
    at = int((NOW - 18 * DAY).timestamp() * 1000)
    for n, author in enumerate(('tribe-member', None, '222')):
        put_docs(core_store(s.profile),
                 ('original', dict(id=f'o-who{n}', conversation='100:2', author=dict(kind='human', **({'id': author} if author else {})),
                                   text=f'who {n}', audience=dict(kind='everyone'), receipts=dict(reception=at + 9 + n),
                                   envelope=dict(raw=dict(message={'from': dict(id=HUMAN, first_name='Nic')})) if author else {})),
                 ('turn', dict(id=f't-e{n + 60:010d}', session='100:2~1', conversation='100:2', originals=[f'o-who{n}'],
                               state=dict(state='finished', at=at + 9 + n))))
    s.export()
    marks = {m['event']: m['by'] for m in of(s, '100:2')['marks'].values() if 'by' in m}
    assert {key: (who['name'], who['id'], who['pair']) for key, who in marks.items() if key.startswith('o-who')} == {
        'o-who0': ('somebody known only as tribe-member', 'tribe-member', False), 'o-who1': ('an author that is not known', None, False),
        'o-who2': ('somebody whose name is not kept', '222', False)}
    assert marks['o-early0'] == dict(name='Nic', called='Nic', id=str(HUMAN), pair=True)


# The third reading of #179: the permission in force, at the effect.

def shared(s):
    s.configure(recovery=dict(BLOCK, chats=['100', '-300']))
    s.old.topic(4, 'Shared', chat=-300)
    for n in range(3):
        s.old.message(4, f'of the guest {n}', NOW - 6 * DAY, chat=-300, sender=GUEST)


def test_a_chat_that_was_withdrawn_after_the_export_is_not_read(night):
    s = night
    shared(s)
    s.export()
    s.configure(recovery=dict(BLOCK, chats=['100']))
    s.by_hand()
    assert len(s.asked) == 1 and 'of the guest' not in s.asked[0]
    part = of(s, '-300:4')
    assert not part.get('why') and s.read(part['id'][:8]) == 2
    s.configure(recovery=dict(BLOCK, chats=['100', '-300']))
    s.by_hand()
    assert len(s.asked) == 2 and 'of the guest 2' in s.asked[1]


def test_the_exporter_touches_no_text_of_what_is_excluded(night, handled):
    s = night
    s.configure(not_harvested={'100:7': 'it moves'})
    state = s.export()
    assert state['parts'] == [] and handled == []
    assert [(one['conversation'], one['messages'], one['why']) for one in state['left_out']] == [('100:7', 3, 'it moves')]


def test_an_exclusion_on_return_from_the_owner_flag_sends_nothing(night, admissions, monkeypatch):
    s, was = night, harvest_sueno.flag
    lived_there(s)
    s.export()

    def flag(cfg, *args, **how):
        found = was(cfg, *args, **how)
        if args[:2] == ('owner', '100:1'):
            s.configure(not_harvested={'100:1': 'it moves'})
        return found
    monkeypatch.setattr(harvest_sueno, 'flag', flag)
    s.night()
    s.sh('night')
    assert admissions == [] and not of(s).get('why')
    monkeypatch.setattr(harvest_sueno, 'flag', was)
    s.configure(not_harvested={})
    for _ in range(4):
        for rid in s.night():
            if not s.pending()[rid][1].get('recovered'):
                s.nothing(rid)
        if '100:1' in [r[1]['destination'] for r in s.pending().values() if r[1].get('recovered') and r[1].get('admitted_at')]:
            break
    assert any(r.get('recovered') and r.get('admitted_at') for _, r in s.pending().values())


# Moved to the new core with nobody writing to them.

def lanes(s, capsys, action='status'):
    capsys.readouterr()
    assert recovery.main([action, '--config', s.cfg]) == 0
    return {one['conversation']: one for one in json.loads(capsys.readouterr().out)['asleep']}


def test_one_that_moved_asleep_is_named_apart_never_asked_and_read_by_hand(night, capsys):
    s = night
    s.asleep(8, 9)
    s.old.topic(10, 'Of few words')
    s.old.message(10, 'one', NOW - 6 * DAY)
    moved = {f'100:{thread}': int((NOW - 2 * DAY).timestamp()) + thread for thread in (8, 9, 10, 11)}
    lived(s.tmp, 'coreclaude', 0.1)
    s.configure(asleep=dict(moved, **{'100:1': int((NOW - DAY).timestamp()), '300:4': 5}), not_harvested={'100:9': 'its person said so'})
    before = lanes(s, capsys)
    assert list(before) == ['300:4', '100:8', '100:9', '100:10', '100:11'], '100:1 had a turn since: it woke'
    s.export()
    now = lanes(s, capsys)
    assert (now['100:8']['title'], now['100:8']['parts'], now['100:8']['read'], now['100:8']['waits_for']) == ('Asleep 8', 1, 0, None)
    assert now['100:8']['moved_at'] == dt.datetime.fromtimestamp(moved['100:8'], dt.timezone.utc).isoformat()
    assert [now[key]['waits_for'] for key in ('100:9', '100:10', '100:11', '300:4')] == [
        'its person said so', 'it has only 1 message(s)', 'nothing of it was exported', 'recovery `chats` does not name its chat']
    assert not any('100:8' in str(r.get('destination')) for _, r in s.pending().values())
    assert s.read(now['100:8']['name']) == 0 and any('in 8, 0' in text for text in s.asked)
    assert lanes(s, capsys)['100:8']['read'] == 1


def test_one_that_wakes_is_asked_from_its_first_turn_in_the_core_and_nothing_twice(night, capsys):
    """Its key stays in `asleep`. What it lived before stays the part of the one that reads by hand."""
    s = night
    s.old.topic(2, 'Its old name')
    for n in range(3):
        s.old.message(2, f'then {n}', NOW - (12 - n) * DAY)
    value = json.loads(s.profile_path.read_text())
    woke = [e for source in harvest.inventory_sources(value) for e in source['entries'] if e['conversation'] == '100:2']
    for source in harvest.inventory_sources(value):
        source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:2']
    whole, asleep_at = s.profile_path.read_text(), NOW - 3 * DAY
    clear_turns(s.tmp, 'corecodex')
    s.profile_path.write_text(json.dumps(value))
    s.configure(asleep={'100:2': int(asleep_at.timestamp())})
    [part] = [p for p in s.export()['parts'] if p['conversation'] == '100:2']
    assert woke and part['reader'] == 'hand' and list(lanes(s, capsys)) == ['100:2']
    lived(s.tmp, 'corecodex', 1, 0.5)
    s.profile_path.write_text(whole)  # something came to it: enrolled, and nothing else
    assert lanes(s, capsys) == {} and [p for p in s.export()['parts'] if p['conversation'] == '100:2'] == [part]
    [asked] = [r for r in harvest.plan(harvest.load_profile(str(s.profile_path)), now=NOW)['requests'] if r['destination'] == '100:2']
    turns = [at for one in harvest.read_sessions(s.profile)[0] if one['conversation'] == '100:2' for _, at in one['turns']]
    assert harvest.parse_time(asked['since']) == min(map(harvest.parse_time, turns)) > asleep_at


@pytest.mark.parametrize('before', [True, False])
def test_what_one_lived_before_it_moved_asleep_is_never_asked_of_its_topic(night, before):
    """Exported while it was asleep or only after it woke: the same parts, and the same reader of each."""
    s = night
    lived_there(s, thread=2)
    lived(s.tmp, 'corecodex', 1)
    at = int((NOW - 8 * DAY).timestamp() * 1000)  # and in the core, from before the first question
    put_docs(core_store(s.profile), ('original', dict(
        id='o-woke', conversation='100:2', author=dict(kind='human', id=str(HUMAN)), text='it woke', audience=dict(kind='everyone'),
        receipts=dict(reception=at), envelope=dict(raw=dict(message={'from': {'first_name': 'Nic'}})))),
        ('turn', dict(id='t-e0000000050', session='100:2~1', conversation='100:2', originals=['o-woke'], started_at=at,
                      state=dict(state='finished', result=dict(result='completed'), at=at))),
        ('delivery', seen(core_delivery('t-e0000000050', 'good morning', covers=['o-woke'], surface='telegram'))))
    s.budget(initial_lookback_days=3)
    s.configure(asleep={'100:2': int((NOW - 9.5 * DAY).timestamp())})
    whole = s.profile_path.read_text()
    if before:
        value = json.loads(whole)
        for source in harvest.inventory_sources(value):
            source['entries'] = [e for e in source['entries'] if e['conversation'] != '100:2']
        s.profile_path.write_text(json.dumps(value))
        s.export()
        s.profile_path.write_text(whole)
    parts = [p for p in s.export()['parts'] if p['conversation'] == '100:2']
    old = [p for p in parts if recovery.permission.is_old(p)]
    assert old and {p['reader'] for p in old} == {'hand'} and [p['reader'] for p in parts if p not in old] == ['topic']
    assert not any(e.startswith(recovery.permission.OLD) for p in parts if p not in old for e in p['events'])
    s.night()
    asked = [r['recovered']['id'] for _, r in s.pending().values() if r.get('recovered') and r['destination'] == '100:2']
    assert not set(asked) & {p['id'] for p in old}
    assert {p['id'] for p in old} <= {p['id'] for p in recovery.by_hand(sueno_watch.load(s.cfg), s.profile, s.state())}


WRONG = [['100:8'], [], False, None, {'x': 2}, {'100:8': '2026-01-01'}, {'100:8': True}, {'100:8': 0}, {'100:8': 10 ** 30},
         {'100:8': 1e14}, {'100:8': float('nan')}]


@pytest.mark.parametrize('wrong', WRONG)
def test_an_asleep_of_another_form_writes_nothing(night, capsys, wrong):
    s = night
    lived_there(s)
    s.configure(asleep=wrong)
    assert recovery.main(['export', '--apply', '--config', s.cfg]) == 2 and 'asleep is {' in capsys.readouterr().err
    assert not recovery.folder(s.profile).exists()


@pytest.mark.parametrize('wrong', WRONG)
def test_an_asleep_of_another_form_is_said_and_stops_no_night(night, capsys, wrong):
    s = night
    s.configure(asleep=wrong)
    assert recovery.main(['status', '--config', s.cfg]) == 2 and 'asleep is {' in capsys.readouterr().err
    s.night()
    assert 'Coverage: ' in s.report() and 'asleep is {' in s.report()
    # Nobody whom it may name is asked; the others are.
    assert bool(s.pending()) == isinstance(wrong, dict)


FROM = dict(
    person=dict(author=dict(kind='human', id=str(HUMAN))), commission=dict(author=dict(kind='conversation', id='100:9')),
    result=dict(author=dict(kind='module', name='worker')), goal=None)


def asleep_and_enrolled(s, moved, *turns, source='person', **last):
    """100:2 is in the profile and moved asleep `moved` days ago; its core has only these turns, of so many days ago."""
    clear_turns(s.tmp, 'corecodex')
    for n, days in enumerate(turns, 70):
        at, oid = int((NOW - days * DAY).timestamp() * 1000), f'o-{n}'
        made = FROM[source] and dict(FROM[source], id=oid, conversation='100:2', text=f'word {n}', audience=dict(kind='everyone'),
                                     receipts=dict(reception=at), envelope=dict(raw=dict(message={'from': {'first_name': 'Nic'}})))
        put_docs(core_store(s.profile), *([('original', made)] if made else []), ('turn', dict(dict(
            id=f't-e{n:010d}', session='100:2~1', conversation='100:2', originals=[oid] if made else [], started_at=at,
            kind=dict(kind='originals') if made else dict(kind='continuation', goal_revision=1),
            state=dict(state='finished', result=dict(result='completed'), at=at + 1000)), **last)))
    s.configure(asleep={'100:2': int((NOW - moved * DAY).timestamp())})


def asks(s):
    return {r['destination']: r for _, r in s.pending().values()}


@pytest.mark.parametrize('turns, last', [
    ((), {}), ((5, 4), {}), ((1, 0.5), dict(state=dict(state='withdrawn'))), ((1, 0.5), dict(state=dict(state='preparing')))])
def test_one_that_moved_asleep_is_not_asked_because_the_profile_names_it(night, capsys, turns, last):
    s = night
    s.budget(max_sessions_per_night=3)
    s.configure(max_requests_per_sleep=3)
    asleep_and_enrolled(s, 3, *turns, **last)
    s.night()
    assert '100:2' not in asks(s) and asks(s) and harvest.ASLEEP in s.report()
    assert list(lanes(s, capsys)) == ['100:2']
    profile = harvest_sueno.load(s.cfg)[1]
    assert harvest.ineligibility(profile, 'core:corecodex:100:2~1', '100:2') == harvest.ASLEEP, 'nor admitted by what was planned before'


@pytest.mark.parametrize('source', FROM)
def test_any_turn_since_it_moved_wakes_it_and_it_is_asked_only_from_there(night, capsys, source):
    s = night
    s.budget(max_sessions_per_night=3)
    s.configure(max_requests_per_sleep=3)
    asleep_and_enrolled(s, 3, 5, 4, 1, 0.5, source=source)
    s.night()
    asked = asks(s)['100:2']
    assert harvest.parse_time(asked['since']) >= NOW - 3 * DAY and asked['through_turn'] == 73 and lanes(s, capsys) == {}
    [session] = [one for one in harvest.read_sessions(harvest_sueno.load(s.cfg)[1])[0] if one['conversation'] == '100:2']
    assert [n for n, _ in session['turns']] == [72, 73]


@pytest.mark.parametrize('woke', [False, True])
def test_what_its_core_has_from_before_it_moved_asleep_is_read_by_hand(night, woke):
    s = night
    asleep_and_enrolled(s, 3, 6, 5, 4, *([1, 0.5] if woke else []))
    [part] = [p for p in s.export()['parts'] if p['conversation'] == '100:2']
    assert part['reader'] == 'hand' and part['events'] == ['o-70', 'o-71', 'o-72']
    assert part['id'] in {p['id'] for p in recovery.by_hand(sueno_watch.load(s.cfg), s.profile, s.state())}


@pytest.mark.parametrize('kept', ['question', 'cursor'])
def test_what_an_earlier_planner_left_never_asks_about_before_it_moved(night, kept):
    """One that did not know of `asleep` planned a question, or moved the cursor of that session."""
    s = night
    s.budget(max_sessions_per_night=3)
    s.configure(max_requests_per_sleep=3)
    asleep_and_enrolled(s, 3, 8, 7, 6, 5)
    cursors = harvest.state_paths(s.profile)[1]
    if kept == 'question':
        old = next(r for r in harvest.plan(harvest.load_profile(str(s.profile_path)), now=NOW, wake='w-earlier')['requests'] if r['destination'] == '100:2')
        s.night()
        assert asks(s)['100:2']['request_id'] == old['request_id'] and not asks(s)['100:2'].get('admitted_at'), 'held'
    else:
        state = harvest.load_cursors(cursors)
        state['sessions']['core:corecodex:100:2~1'] = dict(through_turn=70, through_at=(NOW - 8 * DAY).isoformat())
        harvest.checkpoint(cursors, state)
    asleep_and_enrolled(s, 3, 8, 7, 6, 5, 1, 0.5)
    nights = said = 0
    while kept == 'question' and asks(s).get('100:2', old)['request_id'] == old['request_id']:
        s.night()
        assert old['request_id'] not in str(s.journal()), 'it is refused, and expires as any other'
        for summary, action in (one for told in s.told().values() for one in told if old['request_id'][:8] in one[0]):
            assert 'before it moved asleep' in summary and 'refused' not in summary and 'Nothing failed' in action
            said += 1
        nights += 1
        assert nights < 6
    if kept == 'cursor':
        s.night()
    asked = asks(s)['100:2']
    assert harvest.parse_time(asked['since']) >= NOW - 3 * DAY and asked['admitted_at'] and asked['through_turn'] == 75
    if kept == 'question':
        assert said >= 2, 'while it waits, and once it expired'
        assert asked['request_id'] != old['request_id'] and old['request_id'][:8] not in str(s.told())
        [dropped] = harvest.load_cursors(cursors)['sessions']['core:corecodex:100:2~1']['expired_requests']
        assert (dropped['request_id'], dropped['since']) == (old['request_id'], old['since']), 'kept as it was'


def test_a_question_that_an_earlier_release_journaled_keeps_its_place_while_nobody_knows_that_its_core_is_done(night, monkeypatch):
    """That release was cut before it wrote that it was admitted: the journal still has it, and the core does not."""
    s = night
    asleep_and_enrolled(s, 9, 8, 7, 6, 5)
    admitted = harvest.mark_admitted
    monkeypatch.setattr(harvest, 'mark_admitted', lambda *a, **k: None)
    s.night()
    monkeypatch.setattr(harvest, 'mark_admitted', admitted)
    [old] = [r for r in asks(s).values() if r['destination'] == '100:2']
    asleep_and_enrolled(s, 3, 8, 7, 6, 5, 1, 0.5)
    for _ in range(5):
        s.night()
        about = [e['dedup'] for e in s.journal() if e['dedup'].startswith('harvest:') and e['conversation'] == '100:2']
        assert set(about) == {harvest.harvest_dedup(old['request_id'])}, 'and no other question joins it'


def test_a_question_about_before_it_moved_is_not_admitted_either(night):
    s = night
    asleep_and_enrolled(s, 3, 8, 7, 1, 0.5)
    old = next(r for r in harvest.plan(harvest.load_profile(str(s.profile_path)), now=NOW, wake='w-earlier')['requests'] if r['destination'] == '100:2')
    with pytest.raises(harvest.IneligibleRequest, match='read by hand'):
        harvest.ingress_item(harvest_sueno.load(s.cfg)[1], old['request_id'])


def test_a_turn_that_was_running_when_it_moved_is_read_by_hand_and_by_nobody_else(night):
    s = night
    asleep_and_enrolled(s, 3, 6, 5, 4, 3 + 0.5 / 86400, 1, 0.5)  # each ends a second after it began
    [part] = [p for p in s.export()['parts'] if p['conversation'] == '100:2']
    assert part['reader'] == 'hand' and part['events'] == ['o-70', 'o-71', 'o-72', 'o-73']
    [session] = [one for one in harvest.read_sessions(harvest_sueno.load(s.cfg)[1])[0] if one['conversation'] == '100:2']
    assert [n for n, _ in session['turns']] == [74, 75]


@pytest.mark.parametrize('source', FROM)
def test_one_that_woke_and_that_nobody_enrolled_is_in_the_report_whoever_woke_it(night, source):
    s = night
    asleep_and_enrolled(s, 3, 1, 0.5, source=source)
    value = json.loads(s.profile_path.read_text())
    for one in harvest.inventory_sources(value):
        one['entries'] = [e for e in one['entries'] if e['conversation'] != '100:2']
    s.profile_path.write_text(json.dumps(value))
    s.night()
    [line] = [line for line in s.report().splitlines() if line.startswith('Coverage: ')]
    assert ('no path: ' if source == 'person' else 'nobody enrolled them: ') + 'corecodex' in line
    s.configure(not_harvested={'100:2': 'its person said so'})
    s.night()
    assert 'nobody enrolled' not in s.report().rpartition('Coverage: ')[2]


@pytest.mark.parametrize('broken', ['sidecar', 'no moment', 'gone'])
def test_one_whose_core_cannot_be_read_is_not_asked_and_is_neither_asleep_nor_awake(night, capsys, broken):
    s = night
    asleep_and_enrolled(s, 3, 1, 0.5, **(dict(started_at=None) if broken == 'no moment' else {}))
    store, cfg = core_store(s.profile), sueno_watch.load(s.cfg)
    if broken == 'sidecar':
        Path(f'{store}-wal').write_bytes(b'')
    elif broken == 'gone':
        store.unlink()
    profile = harvest_sueno.load(s.cfg)[1]
    held = harvest.eligibility(profile)
    assert held['corecodex'] not in (None, harvest.ASLEEP) and held['coreclaude'] is None
    said = recovery.asleep_now(dict(cfg, asleep=json.loads(Path(s.cfg).read_text())['asleep']), profile, None, {})
    assert said['asleep'] == [] and [(one['conversation'], bool(one['unknown'])) for one in said['asleep_unknown']] == [('100:2', True)]
    assert '100:2' not in {r['destination'] for r in harvest.plan(profile, now=NOW)['requests']}
