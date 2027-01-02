"""The sleep that collects also writes (`consolidate_in_sleep`), asks up to six Topics, and tells
before any turn leaves a Topic's lookback. Same synthetic core, Gateway and engine flag as test_sueno."""
import datetime as dt
import json
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

import harvest_sueno
import session_harvest as harvest
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, ONE_PRACTICE, add_codex_turn, answering_turn, clear_turns, core_profile, core_store, harvest_original, lived,
    make_entry, profile, put_docs, set_owner, flag_path)
from tests.test_sueno import HOUR, Crash, human_turn, nights, renew  # noqa: F401 - fixture

DAY = dt.timedelta(days=1)
TOPICS = {'100:1': ('coreclaude', '100:1~2'), '100:2': ('corecodex', '100:2~1'), '100:3': ('coreagy', '100:3~1')}
TWO = ('<harvest>{"items":[{"kind":"lesson","text":"the first","destination":"dmk","why_durable":"w"},'
       '{"kind":"lesson","text":"the second","destination":"dmk","why_durable":"w"}]}</harvest>')


@pytest.fixture
def alone(nights):  # noqa: F811
    """Sleeps that write by themselves and may ask three Topics."""
    s = nights
    s.profile_path = Path(json.loads(Path(s.cfg).read_text())['profile'])

    def budget(**values):
        value = json.loads(s.profile_path.read_text())
        value['budget'].update(values)
        s.profile_path.write_text(json.dumps(value))
        s.profile['budget'].update(values)
    s.budget = budget
    s.configure(consolidate_in_sleep=True, max_requests_per_sleep=3)
    budget(max_sessions_per_night=3)

    def says(rid, raw):
        """The asked Topic answers in its own core."""
        conversation = s.destination(rid)
        entry, session = TOPICS[conversation]
        put_docs(core_store(s.profile, entry), harvest_original(rid, conversation=conversation),
                 *answering_turn(f'o-{rid[:12]}', raw, session=session, conversation=conversation))
    s.says = says
    s.by_topic = lambda asked: {s.destination(rid): rid for rid in asked}
    s.file = lambda rid: harvest.state_paths(s.profile)[2] / f'{rid}.json'
    s.edges = lambda: harvest.load_cursors(harvest.state_paths(s.profile)[1]).get('edges', {})
    return s


def last_sleep(s):
    return s.report().rpartition('## Sleep ')[2]


# 1 to 3: written in the sleep, by the body that lived it, and said.

def test_the_sleep_that_collects_writes_attributes_and_reports(alone):
    s = alone
    asked = s.by_topic(s.night())
    assert set(asked) == {'100:1', '100:2'}  # Agy has only one turn
    s.says(asked['100:1'], ONE_PRACTICE.format('lived with Claude'))
    s.says(asked['100:2'], ONE_PRACTICE.format('lived with Codex'))
    s.night()
    rows = {raw: (uid, json.loads(meta)) for _, _, uid, raw, meta in s.rows()}
    # The binding that owns the pool is one body's; each record is of the body that answered.
    assert {raw: meta['source_instance'] for raw, (_, meta) in rows.items()} == {
        'lived with Claude': 'fixture.claude@host', 'lived with Codex': 'fixture.codex@host'}
    assert s.told() == {}  # nothing waits for a hand
    said = last_sleep(s)
    for topic, body, conversation in (('CoreClaude', 'claude', '100:1'), ('CoreCodex', 'codex', '100:2')):
        text = f'lived with {body.capitalize()}'
        answer = json.loads(s.file(asked[conversation]).read_text())
        days = ' and '.join(at[:16].replace('T', ' ') + ' UTC' for at in (answer['since'], answer['through_at']))
        assert f'learned in {topic}, between {days}, by fixture.{body}@host:' in said
        assert f'"{text}": record {rows[text][0]} [{asked[conversation]}#1]' in said
    s.night()
    assert len(s.rows()) == 2 and 'learned in' not in last_sleep(s)  # once written, once said


@pytest.mark.parametrize('cut', ['before the first', 'before its note', 'after its note', 'before the report'])
def test_a_sleep_cut_in_the_middle_writes_each_item_once_and_says_them_all(alone, monkeypatch, cut):
    s = alone
    rid = s.by_topic(s.night())['100:2']
    s.says(rid, TWO)
    armed = [True]

    def once(module, name, after):
        real = getattr(module, name)

        def wrapped(*args, **kw):
            result = real(*args, **kw) if after else None
            if armed[0]:
                armed[0] = False
                raise Crash(cut)
            return result if after else real(*args, **kw)
        monkeypatch.setattr(module, name, wrapped)
    once(*{'before the first': (harvest, 'perform', False), 'before its note': (harvest, 'perform', True),
           'after its note': (harvest, 'note_applied', True),
           'before the report': (harvest_sueno, 'tell_and_report', False)}[cut])
    with pytest.raises(Crash):
        s.night()
    s.sh('night')  # the watcher starts the same sleep again
    s.sh('night')
    if cut == 'before the report':  # its wake had already ended: the next sleep says it
        s.night()
    assert sorted(row[3] for row in s.rows()) == ['the first', 'the second']
    assert all(f'[{rid}#{n}]' in s.report() for n in (1, 2)) and 'not applied' not in s.report()


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_a_human_between_two_writes_holds_the_rest_and_a_later_sleep_goes_on(alone, monkeypatch, arrives):
    s = alone
    rid = s.by_topic(s.night())['100:2']
    s.says(rid, TWO)
    real, seen = harvest_sueno.guard, []

    def guard(cfg, effect):
        seen.append(effect)
        if seen.count('writing') == 2 and effect == 'writing':
            if arrives == 'stop':
                s.stop.parent.mkdir(parents=True, exist_ok=True)
                s.stop.touch()
            else:
                human_turn(s.gateway, s.at - dt.timedelta(minutes=1))
        return real(cfg, effect)
    monkeypatch.setattr(harvest_sueno, 'guard', guard)
    s.night()
    assert [row[3] for row in s.rows()] == ['the first'] and seen[-1] == 'writing'  # and nothing was asked
    said = last_sleep(s)
    assert f'[{rid}#1]' in said and f'not applied: "the second" [{rid}#2], from CoreCodex' in said
    assert ('STOP is present' if arrives == 'stop' else 'a human turn arrived') in said
    assert '1 item(s) left' in s.told()['unapplied'][0][0]
    if arrives == 'stop':
        s.stop.unlink()
        s.sh('night')
    else:
        assert s.current_wake()['state'] == 'interrupted'
        s.night()
    assert len(s.rows()) == 2 and 'unapplied' not in s.told()


def test_an_item_that_is_not_applied_is_told_and_named_and_stops_no_other(alone):
    s = alone
    asked = s.by_topic(s.night())
    s.says(asked['100:1'], '<harvest>{"items":[{"kind":"lesson","text":"password: hunter2hunter2","destination":"dmk",'
                           '"title":"about a key","why_durable":"w"}]}</harvest>')
    s.says(asked['100:2'], TWO)
    old = json.loads(json.dumps(dict(  # accepted by an earlier reader: its pool is not absolute
        request_id='12345678-1234-5678-9abc-123456789abc', being='fixture-being', session_id='core:corecodex:100:2~0',
        destination='100:2', through_at='2026-12-01T00:00:00+00:00', through_turn=1, consolidated=[],
        answered_at='2026-12-01T00:00:00+00:00', pool=dict(database='pool/library.db'),
        items=[dict(kind='lesson', destination='dmk', text='x', title='an old one', why_durable='w')])))
    s.file(old['request_id']).parent.mkdir(exist_ok=True)
    s.file(old['request_id']).write_text(json.dumps(old))
    s.night()
    assert sorted(row[3] for row in s.rows()) == ['the first', 'the second']
    said = last_sleep(s)
    assert f'not applied: "about a key" [{asked["100:1"]}#1], from CoreClaude' in said and 'hunter2' not in said
    assert 'a secret-like value was withheld' in said and 'pool database is not an absolute path' in said
    assert len(s.told()['unapplied']) == 2


def test_a_writer_that_fails_or_hangs_holds_its_item_and_the_night_goes_on(alone, monkeypatch):
    s = alone
    s.says(s.by_topic(s.night())['100:2'], TWO)
    real = harvest.ask_writer

    def ask(effect, runner, *extra, **how):
        if effect['text'] == 'the first' and not extra:
            raise subprocess.TimeoutExpired('memoryctl', harvest.WRITER_SECONDS)
        return real(effect, runner, *extra, **how)
    monkeypatch.setattr(harvest, 'ask_writer', ask)
    s.night()
    assert [row[3] for row in s.rows()] == ['the second'] and s.current_wake()['state'] == 'done'
    assert 'the write failed (TimeoutExpired); it stays pending' in last_sleep(s)


def test_a_writing_that_cannot_run_at_all_is_said_and_the_night_goes_on(alone, monkeypatch):
    s = alone
    rid = s.by_topic(s.night())['100:2']
    s.says(rid, TWO)
    monkeypatch.setattr(harvest, 'consolidate', lambda *a, **k: (_ for _ in ()).throw(OSError('no disk')))
    s.night()
    assert s.current_wake()['state'] == 'done' and s.told()['unapplied']
    assert last_sleep(s).count('the writing could not run (OSError: no disk)') == 3  # once, and by each item


def test_without_the_setting_nothing_is_written(alone):
    s = alone
    s.configure(consolidate_in_sleep=False)
    rid = s.by_topic(s.night())['100:2']
    s.says(rid, TWO)
    s.night()
    assert s.rows() == [] and s.told()['unapplied']
    assert 'written by hand (sueno.json does not set consolidate_in_sleep)' in last_sleep(s)
    s.configure(consolidate_in_sleep='yes')
    with pytest.raises(ValueError, match='consolidate_in_sleep'):
        harvest_sueno.load(s.cfg)


def test_a_held_duplicate_is_named_once_and_written_when_the_other_is_gone(alone):
    s = alone
    asked = s.by_topic(s.night())
    for rid in asked.values():
        s.says(rid, ONE_PRACTICE.format('told in the two of them'))
    s.night()
    [(_, _, uid, _, _)] = s.rows()
    [held] = [rid for rid in asked.values() if json.loads(s.file(rid).read_text())['consolidated'] == []]
    said = last_sleep(s)
    assert f'possible duplicate {held}#1 of {uid}: held' in said and 'not applied' not in said
    with closing(sqlite3.connect(s.db)) as con:
        con.execute("UPDATE chapters SET raw='another thing altogether, not alike'")
        con.commit()
    s.night()
    assert len(s.rows()) == 2 and f'[{held}#1]' in last_sleep(s) and 'possible duplicate' not in last_sleep(s)


def test_a_hand_and_a_sleep_never_apply_at_the_same_time(alone, monkeypatch):
    s = alone
    s.says(s.by_topic(s.night())['100:2'], TWO)
    order, real = [], harvest.route_answers

    @harvest.one_at_a_time
    def by_hand(profile):
        order.append('hand in')
        started.set()
        time.sleep(0.5)
        order.append('hand out')
    started = threading.Event()
    hand = threading.Thread(target=by_hand, args=(s.profile,))
    monkeypatch.setattr(harvest, 'route_answers', lambda *a, **k: (order.append('sleep'), real(*a, **k))[1])
    # The lock is taken before the step runs, so the sleep reads what the hand left.
    hand.start()
    started.wait()
    s.night()
    hand.join()
    assert order == ['hand in', 'hand out', 'sleep'] and len(s.rows()) == 2


# 4: up to six questions, one for each Topic, and nobody reaches the edge in silence.

def test_a_sleep_asks_three_topics_one_question_each_and_lists_who_did_not_fit(alone):
    s = alone
    lived(s.tmp, 'coreagy', 0.1)
    asked = s.by_topic(s.night())
    assert set(asked) == {'100:1', '100:2', '100:3'} and len(s.journal()) == 3
    assert s.night() == set(asked.values()) and len(s.journal()) == 3  # the same three, never a second one


def test_the_smaller_of_the_two_budgets_holds_and_the_rest_is_listed(alone):
    s = alone
    s.budget(max_sessions_per_night=2)
    lived(s.tmp, 'coreagy', 0.1)
    s.night()
    assert len(s.pending()) == 2
    [line] = [line for line in last_sleep(s).splitlines() if 'not asked: ' in line]
    assert 'no place left in this sleep (2 at most)' in line and 'waiting since 2026-12-0' in line
    s.sh('night')
    assert len(s.pending()) == 2


def test_six_places_ask_six_topics_and_the_longest_waits_are_said(alone):
    """Four more Topics than the three of the fixture, each in its own core: of the seven, the newest one waits."""
    s = alone
    value = json.loads(s.profile_path.read_text())
    for n in range(4, 8):
        entry = make_entry(s.tmp / 'state', f'more{n}', 'core-claude.sql', (f'100:{n}', f'More {n}'), 'claude',
                           flag_store=flag_path(s.tmp))
        with closing(sqlite3.connect(entry / 'core' / 'core.sqlite')) as con:
            con.execute("UPDATE docs SET id=replace(id, '100:1', ?), body=replace(body, '100:1', ?)", [f'100:{n}'] * 2)
            con.execute("DELETE FROM docs WHERE kind='turn'")
            con.commit()
        with closing(sqlite3.connect(flag_path(s.tmp))) as con:
            con.execute('INSERT INTO owners VALUES (?,?,0,0,0)', (f'100:{n}', 'new'))
            con.commit()
        for turn in range(2):
            add_codex_turn(s.tmp, 100 + turn, int((NOW - (8 - n) * DAY).timestamp() * 1000), entry=f'more{n}',
                           conversation=f'100:{n}', session=f'100:{n}~2')
        value['inventory'][0]['entries'].append(dict(entry=str(entry), conversation=f'100:{n}'))
    s.profile_path.write_text(json.dumps(value))
    s.profile['inventory'] = value['inventory']
    s.configure(max_requests_per_sleep=6)
    s.budget(max_sessions_per_night=6)
    for entry, days in (('coreclaude', 1.5), ('corecodex', 1.5), ('coreagy', 0.1)):
        clear_turns(s.tmp, entry)
        lived(s.tmp, entry, days, days, days)
    assert set(s.by_topic(s.night())) == {'100:1', '100:2', '100:4', '100:5', '100:6', '100:7'} and len(s.journal()) == 6
    said = last_sleep(s)
    assert 'longest wait, asked now: 4.0 days, More 4' in said
    assert 'longest wait, not asked yet: 0.1 days, CoreAgy' in said and 'no place left in this sleep (6 at most)' in said


@pytest.mark.parametrize('where, value', [('profile', 0), ('profile', 7), ('profile', '3'), ('sueno', 7),
                                          ('sueno', 0), ('sueno', True), ('sueno', 1.5)])
def test_a_budget_out_of_range_is_refused(alone, where, value):
    alone.budget(max_sessions_per_night=value) if where == 'profile' else alone.configure(max_requests_per_sleep=value)
    with pytest.raises(ValueError, match='1 to 6'):
        harvest_sueno.load(alone.cfg)


def quiet(s, *days_ago):
    """Only CoreAgy has turns nobody asked about; it has too few of them to be asked."""
    for entry in ('coreclaude', 'corecodex', 'coreagy'):
        clear_turns(s.tmp, entry)
    lived(s.tmp, 'coreagy', *days_ago)


def test_a_topic_is_told_before_its_turn_leaves_the_lookback(alone):
    s = alone
    s.budget(initial_lookback_days=30)
    quiet(s, 22)
    s.night()
    assert 'edge' not in s.told() and s.edges()['100:3']['told']  # 8 days are left
    s.at += DAY
    s.night()
    [(summary, action)] = s.told()['edge']
    assert '1 turn(s)' in summary and 'From 2026-12-13T07:00:00Z they leave' in summary
    assert 'CoreAgy' not in summary + action and '100:3' not in summary + action
    assert 'not asked: CoreAgy, 1 turn(s) never asked about, waiting since 2026-11-13: only 1 new turn(s)' in s.report()
    assert 'They begin to leave its reach on 2026-12-13 07:00 UTC' in s.report()
    lived(s.tmp, 'coreagy', 0, first=200)  # now it can be asked, and it is
    [rid] = s.night()
    assert s.destination(rid) == '100:3' and s.told() == {}


def test_no_turn_leaves_untold_however_long_nobody_slept(alone):
    """Seven days of notice are not enough when the sleeps stop for forty: the edge waits for the word."""
    s = alone
    s.budget(initial_lookback_days=30)
    quiet(s, 10)
    s.night()
    assert s.told() == {}
    s.at += 40 * DAY
    s.night()
    assert '1 turn(s)' in s.told()['edge'][0][0]  # past its thirty days, never told: still in reach
    lived(s.tmp, 'coreagy', -41, first=200)
    s.at += DAY
    s.night()
    assert s.told() == {} and s.pending() == {}  # told, so it may leave


def test_a_question_that_never_reached_its_core_asked_nobody_at_the_edge(alone):
    s = alone
    s.budget(initial_lookback_days=30)
    quiet(s, 25, 24)
    s.control(engine='old')
    s.night()
    assert set(s.told()) == {'waiting', 'edge'} and '2 turn(s)' in s.told()['edge'][0][0]
    assert 'not asked: CoreAgy, 2 turn(s) never asked about' in last_sleep(s)
    s.control()
    s.night()
    assert len(s.journal()) == 1 and s.told() == {}


def test_what_could_not_be_told_does_not_leave(alone):
    s = alone
    s.budget(initial_lookback_days=30)
    quiet(s, 29)
    s.night()
    told = s.edges()['100:3']['told']
    s.configure(alerts_worker_profile=str(s.tmp / 'absent.json'))
    s.at += 5 * DAY
    s.night()
    assert 'could not be told' in s.report() and s.edges()['100:3']['told'] == told


def test_the_edge_notice_closes_when_the_profile_no_longer_names_the_topic(alone):
    s = alone
    s.budget(initial_lookback_days=30)
    quiet(s, 25)
    s.night()
    assert set(s.told()) == {'edge'}
    value = json.loads(s.profile_path.read_text())
    value['inventory'][0]['entries'] = [e for e in value['inventory'][0]['entries'] if e['conversation'] != '100:3']
    s.profile_path.write_text(json.dumps(value))
    s.night()
    assert s.told() == {}


# 5: what is about one Topic holds that Topic.

def test_a_topic_that_cannot_be_admitted_does_not_stop_the_others(alone, monkeypatch):
    s = alone
    lived(s.tmp, 'coreagy', 0.1)
    flag = Path(json.loads(Path(s.cfg).read_text())['flag_cli'])
    real = flag.read_text()
    refusing = "elif cmd == 'admit' and rest[0] == '100:2':\n    print(json.dumps(dict(admission='direct', id=1)))\n"
    flag.write_text(real.replace("elif cmd == 'admit':", refusing + "elif cmd == 'admit':"))
    s.night()
    pending = {record['destination']: rid for rid, (_, record) in s.pending().items()}
    assert {entry['dedup'] for entry in s.journal()} == {f'harvest:{pending[c]}' for c in ('100:1', '100:3')}
    assert not s.stop.exists() and s.current_wake()['not_admitted'] == [pending['100:2']]
    [(summary, _)] = s.told()['waiting']
    assert pending['100:2'][:8] in summary and 'its admission was refused.' in summary
    for conversation, text in (('100:1', 'what Claude kept'), ('100:3', 'something else from Agy')):
        s.says(pending[conversation], ONE_PRACTICE.format(text))
    flag.write_text(real)
    assert pending['100:2'] in s.night()  # it is tried again, and the others were written meanwhile
    assert len(s.rows()) == 2 and f"harvest:{pending['100:2']}" in {e['dedup'] for e in s.journal()}
    assert 'waiting' not in s.told()


def test_a_topic_back_on_the_old_engine_after_the_plan_stops_nobody(alone, monkeypatch):
    s = alone
    real = harvest.plan

    def plan(*args, **kw):
        result = real(*args, **kw)
        set_owner(flag_path(s.tmp), '100:2', 'old')
        return result
    monkeypatch.setattr(harvest, 'plan', plan)
    s.night()
    assert [e['conversation'] for e in s.journal()] == ['100:1'] and not s.stop.exists()


def test_the_return_of_a_person_still_ends_the_sleep_before_the_next_admission(alone):
    s = alone
    s.control(on_owner='human')
    s.night()
    assert s.journal() == [] and len(s.calls('owner')) == 1 and len(s.pending()) == 2
    assert s.current_wake()['state'] == 'interrupted'


# The independent reading: one Topic's fault never silences the others, and a fault of all stops.

@pytest.mark.parametrize('then', ['closed', 'renewed'])
def test_a_refused_question_whose_session_ended_never_silences_the_night(alone, then):
    s = alone
    s.budget(initial_lookback_days=30)
    clear_turns(s.tmp, 'corecodex')
    lived(s.tmp, 'corecodex', 25, 24)
    flag = Path(json.loads(Path(s.cfg).read_text())['flag_cli'])
    flag.write_text(flag.read_text().replace(
        "print(json.dumps(dict(conversation=rest[0], engine=control.get('engine', 'new'))))",
        "print(json.dumps(dict(conversation=rest[0], engine='old' if rest[0] == '100:2' else 'new')))"))
    asked = s.by_topic(s.night())
    s.says(asked['100:1'], ONE_PRACTICE.format('the other Topic goes on'))
    store = core_store(s.profile)
    if then == 'renewed':
        renew(s, 2)
        with closing(sqlite3.connect(store)) as con:  # the new session has lived nothing yet
            con.execute("DELETE FROM docs WHERE kind='turn' AND json_extract(body, '$.session')='100:2~2'")
            con.commit()
    else:
        with closing(sqlite3.connect(store)) as con:
            con.execute("UPDATE docs SET body=json_set(body, '$.state.state', 'closed') WHERE kind='session'")
            con.commit()
    for night in range(4):
        s.night()
        said = last_sleep(s)
        assert 'not asked: CoreCodex, 2 turn(s) never asked about, waiting since 2026-11-10' in said
        assert 'could not be' not in said and s.told()['edge']
        assert ('learned in CoreClaude' in said) == (night == 0)
    assert len(s.rows()) == 1


def test_a_topic_that_came_from_another_engine_keeps_what_it_was_asked(alone):
    """The core calls its session `~seeded-<n>`. Its answered turns were taken as never asked about: it waited
    since its first one, ahead of every other Topic, and was asked the same again by its next session."""
    s = alone
    clear_turns(s.tmp, 'corecodex')
    lived(s.tmp, 'corecodex', 3, 2)
    store = core_store(s.profile)
    with closing(sqlite3.connect(store)) as con:
        con.execute("UPDATE docs SET id=replace(id, '100:2~1', '100:2~seeded-7'), "
                    "body=replace(body, '100:2~1', '100:2~seeded-7')")
        con.commit()
    rid = s.by_topic(s.night())['100:2']
    put_docs(store, harvest_original(rid), *answering_turn(f'o-{rid[:12]}', TWO, session='100:2~seeded-7'))
    s.night()
    assert len(s.rows()) == 2

    def topic():
        state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
        sessions = harvest.read_sessions(s.profile)[0]
        return harvest.standing(s.profile, state, sessions, s.at)['100:2'], sessions, state
    now = topic()[0]
    assert now['unasked'] == [] and now['since'] is None and 'edge' not in s.told()
    renew(s, 2, old='seeded-7')
    now, sessions, state = topic()
    fresh = next(x for x in sessions if x['core_session'] == '100:2~2')
    covered = json.loads(s.file(rid).read_text())['through_at']
    assert harvest.first_since(fresh, state['sessions'], now['start']) == covered


def test_what_an_ended_session_lived_is_asked_to_the_one_that_goes_on(alone):
    """A Topic changed harness after its last question: the new session is told that there is more than it holds."""
    s = alone
    clear_turns(s.tmp, 'corecodex')
    lived(s.tmp, 'corecodex', 3, 2)
    rid = s.by_topic(s.night())['100:2']
    s.says(rid, ONE_PRACTICE.format('before'))
    s.night()
    assert 'earlier session' not in json.dumps(harvest.load_cursors(harvest.state_paths(s.profile)[1]))
    stamp = lambda hours: int((s.at + dt.timedelta(hours=hours)).timestamp() * 1000)  # noqa: E731
    turn = lambda n, session, hours: ('turn', dict(  # noqa: E731
        id=f't-e{n:010d}', session=session, conversation='100:2', originals=[],
        state=dict(state='finished', at=stamp(hours), result=dict(result='completed', parts=[]))))
    put_docs(core_store(s.profile), turn(800, '100:2~1', .1), turn(801, '100:2~1', .2))
    renew(s, 2)
    with closing(sqlite3.connect(core_store(s.profile))) as con:
        con.execute("DELETE FROM docs WHERE kind='turn' AND json_extract(body, '$.session')='100:2~2'")
        con.commit()
    put_docs(core_store(s.profile), turn(900, '100:2~2', .3), turn(901, '100:2~2', .4))
    until = dt.datetime.fromtimestamp(stamp(.2) / 1000, dt.timezone.utc).isoformat()
    again = s.by_topic(s.night())['100:2']
    record = harvest.pending_requests(s.profile)[again][1]
    assert record['earlier'] == dict(count=2, until=until)
    text = harvest.ingress_item(s.profile, again)['payload']['text']
    assert f"2 turn(s) of that time, the last one of {until[:16].replace('T', ' ')} UTC, were lived in an earlier session" in text


@pytest.mark.parametrize('where', ['standing', 'line'])
def test_the_fault_of_one_topic_is_named_and_the_others_are_told(alone, monkeypatch, where):
    s = alone
    s.budget(initial_lookback_days=30)
    for entry in ('coreclaude', 'corecodex', 'coreagy'):
        clear_turns(s.tmp, entry)
        lived(s.tmp, entry, 25)
    if where == 'standing':
        real = harvest.reach
        monkeypatch.setattr(harvest, 'reach', lambda profile, state, conversation, now: real(
            profile, state, conversation, now if conversation != '100:2' else None))
    else:
        real_line = harvest_sueno.waiting_line
        monkeypatch.setattr(harvest_sueno, 'waiting_line', lambda topic, *more: real_line(
            dict(topic, since=None) if topic['title'] == 'CoreCodex' else topic, *more))
    s.night()
    said = last_sleep(s)
    assert 'CoreCodex: what it has not been asked could not be said (' in said
    assert 'not asked: CoreClaude, 1 turn(s)' in said and 'not asked: CoreAgy, 1 turn(s)' in said
    assert len(s.told()['edge']) == (2 if where == 'standing' else 3) and s.current_wake()['state'] == 'done'
    assert 'told' in s.edges()['100:1'] and 'told' not in s.edges().get('100:2', {})


def test_an_answer_that_cannot_be_said_does_not_silence_the_others(alone, monkeypatch):
    s = alone
    asked = s.by_topic(s.night())
    for rid, text in ((asked['100:1'], 'one thing from Claude'), (asked['100:2'], 'and quite another from Codex')):
        s.says(rid, ONE_PRACTICE.format(text))
    real = harvest.learned_line
    monkeypatch.setattr(harvest, 'learned_line', lambda answer, *more: real(
        answer if answer['request_id'] != asked['100:1'] else None, *more))
    s.night()
    said = last_sleep(s)
    assert f"learned from request {asked['100:1']}, and it cannot be said what" in said
    assert 'learned in CoreCodex' in said and 'notices: ' in said


def break_flag(s, command, only=None):
    flag = Path(json.loads(Path(s.cfg).read_text())['flag_cli'])
    where = f"cmd == '{command}'" + (f" and rest[0] == '{only}'" if only else '')
    flag.write_text(flag.read_text().replace(
        "if cmd == 'owner':", f"if {where}:\n    print(json.dumps(dict(error='disk full')))\n    sys.exit(1)\n"
        "if cmd == 'owner':", 1))


@pytest.mark.parametrize('command', ['owner', 'admit'])
def test_a_command_that_fails_for_all_stops_and_is_named(alone, command):
    s = alone
    break_flag(s, command)
    s.night()
    assert s.stop.exists() and s.current_wake()['state'] == 'stopped' and len(s.calls(command)) == 2
    assert f'failed at `{command}`' in json.loads(s.stop.read_text())['reason']
    assert f'STOP: the engine-flag command failed at `{command}`' in last_sleep(s)
    assert all('the engine-flag command failed, which writes STOP' in summary for summary, _ in s.told()['waiting'])


@pytest.mark.parametrize('command', ['owner', 'admit'])
def test_a_command_that_fails_for_one_holds_that_one(alone, command):
    s = alone
    break_flag(s, command, only='100:2')
    s.night()
    assert not s.stop.exists() and [e['conversation'] for e in s.journal()] == ['100:1']
    assert len(s.told()['waiting']) == 1 and s.current_wake()['state'] == 'done'


@pytest.mark.parametrize('command, other', [('owner', 'unfit'), ('admit', 'unfit'), ('admit', 'old')])
def test_what_another_request_was_refused_for_does_not_hide_a_command_that_fails(alone, monkeypatch, command, other):
    s = alone
    break_flag(s, command)
    if other == 'unfit':
        real = harvest.ingress_item

        def item(profile, rid, **kw):
            if s.destination(rid) == '100:1':
                raise ValueError('its own records refuse it')
            return real(profile, rid, **kw)
        monkeypatch.setattr(harvest, 'ingress_item', item)
    else:
        flag = Path(json.loads(Path(s.cfg).read_text())['flag_cli'])
        flag.write_text(flag.read_text().replace("control.get('engine', 'new')",
                                                 "'old' if rest[0] == '100:1' else 'new'"))
    s.night()
    assert s.stop.exists() and f'`{command}`' in json.loads(s.stop.read_text())['reason']
    held = {record['destination']: record['held'] for _, record in s.pending().values()}
    assert 'stopped' not in held['100:1'] and held['100:2']['stopped']


def test_the_history_before_the_first_sleep_is_said_once_with_no_alert(alone):
    s = alone
    s.budget(initial_lookback_days=30)
    for entry in ('coreclaude', 'corecodex', 'coreagy'):
        clear_turns(s.tmp, entry)
    lived(s.tmp, 'corecodex', 50, 45, 2, 1)  # asked in that same sleep
    lived(s.tmp, 'coreagy', 40, 28)          # seen, and with too little to be asked
    lived(s.tmp, 'coreclaude', 3, 2)         # nothing before
    s.configure(alerts_worker_profile=str(s.tmp / 'absent.json'))  # said by the report, whatever the alerts do
    s.night()
    lines = [line for line in last_sleep(s).splitlines() if 'left out: ' in line]
    assert sorted(lines) == [
        f'- left out: {name}, {count} turn(s) before 2026-11-05 07:00 UTC, '
        'lived before the first sleep that saw it and not asked'
        for name, count in (('CoreAgy', 1), ('CoreCodex', 2))]
    s.configure(alerts_worker_profile=str(s.worker))
    for _ in range(3):
        s.at += 3 * DAY
        s.night()  # nor is what is told at the edge, and then leaves, history
        assert 'left out: ' not in last_sleep(s)


def test_a_topic_an_earlier_release_asked_has_the_history_before_its_first_question(alone):
    s = alone
    asked = s.by_topic(s.night())['100:2']
    state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
    state.pop('edges')  # as that release left it: no edges, and an answer that does not keep its start
    harvest.checkpoint(harvest.state_paths(s.profile)[1], state)
    s.says(asked, ONE_PRACTICE.format('x'))
    harvest.collect_answer(s.profile, asked, now=s.at)
    answer = json.loads(s.file(asked).read_text())
    answer.pop('since')
    s.file(asked).write_text(json.dumps(answer))
    s.at += 5 * DAY
    s.night()
    assert 'left out: CoreCodex, 1 turn(s) before 2026-11-28 07:00 UTC' in last_sleep(s)
