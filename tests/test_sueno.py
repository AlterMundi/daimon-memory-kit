"""Sueño's first half (scripts/sueno_watch.py, scripts/harvest_sueno.py) through the installed order.

Silence, one wake, one request, one admission; the owner collects and consolidates by hand. The
core, the Gateway store and the engine-flag CLI are synthetic (the CLI journals a (conversation,
dedup) once, as the real journal's UNIQUE does); the planner and the writer are the real ones.
A crash is a BaseException raised at one point, as if the process had died there."""
import copy
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

import harvest_sueno
import session_harvest as harvest
import sueno_watch
from tests.test_session_harvest import (  # noqa: F401 - fixtures
    NOW, ONE_PRACTICE, add_codex_turn, answering_turn, core_profile, core_store, flag_path, harvest_original,
    harvest_rows, profile, put_docs, real_pool, save_profile)

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
HUMAN = 4242
HOUR = dt.timedelta(hours=1)

FLAG_STUB = r'''#!{python}
import json, sqlite3, sys
from pathlib import Path
here = Path(__file__).parent
control = json.loads((here / 'flag-control.json').read_text())
store, cmd, *rest = sys.argv[1:]
with open(here / 'flag-calls.jsonl', 'a') as calls:
    calls.write(json.dumps([cmd] + rest) + '\n')
journal = here / 'flag-journal.json'
entries = json.loads(journal.read_text()) if journal.exists() else []
if cmd == 'owner':
    if control.get('on_owner') == 'stop':
        Path(control['outbox']).mkdir(parents=True, exist_ok=True)
        (Path(control['outbox']) / 'STOP').write_text('{{"reason": "placed by hand"}}')
    elif control.get('on_owner') == 'human':
        with sqlite3.connect(control['gateway']) as con:
            con.execute('INSERT INTO incoming_updates VALUES (?,?,?,?)', (999, control['human_at'], 'done',
                        json.dumps(dict(message={{'message_thread_id': 1, 'from': dict(id={human}, is_bot=False)}}))))
    print(json.dumps(dict(conversation=rest[0], engine=control.get('engine', 'new'))))
elif cmd == 'admit':
    duplicate = any(e['conversation'] == rest[0] and e['dedup'] == rest[4] for e in entries)
    if not duplicate:  # UNIQUE(conversation, dedup), as the real journal
        entries.append(dict(conversation=rest[0], dedup=rest[4], payload=json.loads(rest[5])))
        journal.write_text(json.dumps(entries))
    print(json.dumps(dict(admission='journaled', owner='new', duplicate=duplicate)))
elif cmd == 'journal':
    if control.get('journal') == 'broken':
        sys.exit(1)
    print(json.dumps([e for e in entries if e['conversation'] == rest[0]]))
'''


class Crash(BaseException):
    """The process dies here: nothing after this point runs, no handler sees it."""


def make_gateway(path):
    with closing(sqlite3.connect(path)) as con:
        con.executescript('CREATE TABLE incoming_updates(update_id INTEGER, updated_at TEXT, status TEXT, '
                          'payload_json TEXT); CREATE TABLE original_ingress_order(channel TEXT, event_id TEXT, '
                          'captured_at TEXT); CREATE TABLE turns(status TEXT, from_user_id INTEGER);')
    return path


def human_turn(gateway, at):
    with closing(sqlite3.connect(gateway)) as con:
        update = con.execute('SELECT COALESCE(MAX(update_id), 0) + 1 FROM incoming_updates').fetchone()[0]
        con.execute('INSERT INTO incoming_updates VALUES (?,?,?,?)', (update, at.isoformat(), 'done', json.dumps(
            dict(message={'message_thread_id': 1, 'chat': dict(id=100), 'from': dict(id=HUMAN, is_bot=False)}))))
        con.commit()


@pytest.fixture
def sueno(core_profile, tmp_path, monkeypatch):
    return build(core_profile, tmp_path, monkeypatch)


def build(core_profile, tmp_path, monkeypatch, *, canary_once=True):
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    core_profile['budget']['max_sessions_per_night'] = 1
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    gateway = make_gateway(tmp_path / 'gateway.sqlite')
    human_turn(gateway, NOW - 3 * HOUR)  # the silence began three hours ago
    stub_dir = tmp_path / 'flagcli'
    stub_dir.mkdir()
    stub = stub_dir / 'daimon-engine-flag'
    stub.write_text(FLAG_STUB.format(python=sys.executable, human=HUMAN))
    stub.chmod(0o755)
    outbox = tmp_path / 'outbox'
    states = tmp_path / 'state'
    config = tmp_path / 'sueno.json'
    config.write_text(json.dumps(dict(
        runtime=str(SCRIPTS), profile=save_profile(core_profile, tmp_path), gateway_db=str(gateway),
        flag_store=str(flag_path(tmp_path)), flag_cli=str(stub), outbox=str(outbox), max_requests_per_sleep=1,
        flag_timeout_seconds=5,
        watch=dict(human_id=HUMAN, silence_hours=2.5, canary_once=canary_once, state_dir=str(tmp_path / 'watch'),
                   entries=[str(states / 'daimon-corecodex' / 'entry.json')],
                   pipeline_unit='dmk-harvest-sueno.service'))))
    starts = []
    monkeypatch.setattr(sueno_watch, 'start_pipeline',
                        lambda cfg, dry_run, what, wake, **fields: (
                            starts.append(what), sueno_watch.report(what, **fields))[1])

    def control(**values):
        (stub_dir / 'flag-control.json').write_text(json.dumps(dict(
            outbox=str(outbox), gateway=str(gateway), human_at=(NOW - dt.timedelta(minutes=1)).isoformat(),
            **values)))
    control()

    def calls(cmd='admit'):
        path = stub_dir / 'flag-calls.jsonl'
        return [c for c in map(json.loads, path.read_text().splitlines()) if c[0] == cmd] if path.exists() else []

    def journal():
        path = stub_dir / 'flag-journal.json'
        return json.loads(path.read_text()) if path.exists() else []

    def sh(action):
        monkeypatch.setattr(sys, 'argv', ['harvest_sueno.py', action, '--config', str(config)])
        assert harvest_sueno.main() == 0

    def wake():
        return sueno_watch.check(sueno_watch.load(str(config)), dry_run=False)

    def current_wake():
        state = json.loads((tmp_path / 'watch' / 'watch.json').read_text())
        return json.loads(Path(state['active']).read_text()) if state.get('active') else None

    def owner_collects(raw=None, text='the practice'):
        """The owner's half, by hand: the core answers; collect and consolidate --apply."""
        for rid in harvest.pending_requests(core_profile):
            put_docs(core_store(core_profile), harvest_original(rid),
                     *answering_turn(f'o-{rid[:12]}', raw if raw is not None else ONE_PRACTICE.format(text)))
            assert harvest.collect_answer(core_profile, rid, now=NOW)['state'] == 'answered'
        harvest.consolidate(core_profile, apply=True, runner=run)

    return SimpleNamespace(cfg=str(config), profile=core_profile, db=db, tmp=tmp_path, outbox=outbox, gateway=gateway,
                           control=control, calls=calls, journal=journal, sh=sh, wake=wake, starts=starts,
                           current_wake=current_wake, owner_collects=owner_collects, run=run,
                           stop=outbox / 'STOP', rows=lambda: harvest_rows(db),
                           pending=lambda: harvest.pending_requests(core_profile))


def next_silence(s, monkeypatch, hours=3):
    monkeypatch.setenv('SUENO_NOW', (NOW + hours * HOUR).isoformat())
    assert s.wake() == 'woke (silence)'


# The gate: silence, one wake, one request, one admission; the owner's half by hand.

def test_one_silence_one_wake_one_request_one_admission_then_the_owner_collects(sueno):
    s = sueno
    assert s.wake() == 'woke (silence)'
    s.sh('night')
    [(rid, (_, record))] = s.pending().items()
    wake = s.current_wake()
    assert record['wake'] == wake['id'] and record['wakes'] == [wake['id']]
    assert wake['state'] == 'done' and wake['requests'] == [rid]
    assert [e['dedup'] for e in s.journal()] == [f'harvest:{rid}'] and len(s.calls()) == 1
    assert s.wake() == 'sleep ended' and s.wake().startswith('canary already woken')
    s.owner_collects()
    s.owner_collects()  # replay by hand: nothing more
    [row] = s.rows()
    assert json.loads(row[4])['source_instance'] == 'fixture.codex@host'
    answer = json.loads((harvest.state_paths(s.profile)[2] / f'{rid}.json').read_text())
    assert answer['wakes'] == [wake['id']]  # the request's one record carries its wake to the answer


def test_sueno_keeps_no_per_request_state(sueno):
    s = sueno
    s.wake()
    s.sh('night')
    assert not s.outbox.exists() or list(s.outbox.iterdir()) == []
    source = (SCRIPTS / 'harvest_sueno.py').read_text()
    assert 'def reconcile' not in source and 'adopt' not in source and 'phase' not in source


def test_running_night_twice_or_after_a_crash_admits_one_question(sueno, monkeypatch):
    s = sueno
    s.wake()
    real = harvest_sueno.end_wake
    armed = [True]

    def crash_once(cfg, outcome, reason, **fields):
        if armed[0] and outcome == 'done':
            armed[0] = False
            raise Crash('after the admission, before the wake ends')
        return real(cfg, outcome, reason, **fields)
    monkeypatch.setattr(harvest_sueno, 'end_wake', crash_once)
    with pytest.raises(Crash):
        s.sh('night')
    s.sh('night')  # the same request, admitted again: the journal and the core keep one
    s.sh('night')
    assert len(s.pending()) == 1 and len(s.journal()) == 1 and len(s.calls()) == 2
    assert s.current_wake()['state'] == 'done'


def test_a_crash_between_the_plan_and_the_admission_resumes_with_the_same_request(sueno, monkeypatch):
    s = sueno
    s.wake()
    real = harvest_sueno.admit
    armed = [True]

    def crash_once(*args):
        if armed[0]:
            armed[0] = False
            raise Crash('before the admission')
        return real(*args)
    monkeypatch.setattr(harvest_sueno, 'admit', crash_once)
    with pytest.raises(Crash):
        s.sh('night')
    [rid] = s.pending()
    s.sh('night')
    assert list(s.pending()) == [rid] and [e['dedup'] for e in s.journal()] == [f'harvest:{rid}']


# STOP and the human's return before any effect: zero effects, the request resumable.

@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_a_human_before_the_plan_leaves_nothing(sueno, monkeypatch, arrives):
    s = sueno
    s.wake()
    if arrives == 'stop':
        s.outbox.mkdir()
        s.stop.write_text('{}')
    else:
        human_turn(s.gateway, NOW - dt.timedelta(minutes=1))
    s.sh('night')
    assert s.pending() == {} and s.calls() == []


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_a_human_before_the_admission_keeps_the_request_resumable(sueno, monkeypatch, arrives):
    s = sueno
    s.control(on_owner=arrives)
    s.wake()
    s.sh('night')
    [(rid, (_, record))] = s.pending().items()
    assert s.calls() == [] and s.journal() == []
    s.control()
    if arrives == 'stop':
        s.stop.unlink()
    else:
        assert s.current_wake()['state'] == 'interrupted' and s.wake() == 'sleep ended'
        next_silence(s, monkeypatch)
    s.sh('night')
    assert list(s.pending()) == [rid] and [e['dedup'] for e in s.journal()] == [f'harvest:{rid}']
    if arrives == 'human':  # the next wake resumed it: written on the request before it was touched
        assert s.pending()[rid][1]['wakes'] == [record['wake'], s.current_wake()['id']]


def test_stop_holds_the_watcher_before_any_wake_is_spent(sueno):
    s = sueno
    s.outbox.mkdir()
    s.stop.write_text('{}')
    assert s.wake().startswith('hold: STOP')
    assert [str(path.relative_to(s.tmp / 'watch')) for path in (s.tmp / 'watch').rglob('*')] == ['watch.json'] and s.starts == []
    assert json.loads((s.tmp / 'watch' / 'watch.json').read_text()).keys() == {'created_at', 'waiting_since'}  # what it saw, and when


# SabioAstra's r3 cases (sabioastra-dmk-143-r3-145-144.md), as written.

def test_r3_an_inherited_request_answered_empty_counts_in_the_wake_that_resumes_it(core_profile, tmp_path,
                                                                                   monkeypatch):
    s = build(core_profile, tmp_path, monkeypatch, canary_once=False)
    s.wake()
    s.sh('night')
    [rid] = s.pending()
    first = s.current_wake()['id']
    assert s.wake() == 'sleep ended'
    add_codex_turn(s.tmp, 9001, int((NOW - HOUR).timestamp() * 1000))  # two more completed turns
    add_codex_turn(s.tmp, 9002, int((NOW - HOUR / 2).timestamp() * 1000))
    human_turn(s.gateway, NOW)
    next_silence(s, monkeypatch)
    s.sh('night')  # resumes the unanswered request; no second question to the Topic
    second = s.current_wake()['id']
    assert list(harvest.wake_requests(s.profile, second)) == [rid] and s.current_wake()['state'] == 'done'
    assert [e['dedup'] for e in s.journal()] == [f'harvest:{rid}']
    s.owner_collects(raw='<harvest>{"items":[]}</harvest>')
    answer = json.loads((harvest.state_paths(s.profile)[2] / f'{rid}.json').read_text())
    assert answer['items'] == [] and answer['wakes'] == [first, second] and s.rows() == []


def test_r3_a_plan_made_outside_the_wake_is_never_admitted(sueno):
    s = sueno
    s.wake()
    hand = harvest.plan(s.profile, now=NOW + HOUR)  # independent, later, with no wake
    [rid] = [r['request_id'] for r in hand['requests'] if r['title'] == 'CoreCodex']
    s.sh('night')  # the wake may carry its own request for another Topic; never the hand-made one
    assert f'harvest:{rid}' not in [e['dedup'] for e in s.journal()]
    assert rid in s.pending() and 'wake' not in s.pending()[rid][1]
    assert rid not in harvest.wake_requests(s.profile, s.current_wake()['id'])


# The owner's half: every effect is create-only by <request>#<item>; a cut between an effect and its
# checkpoint, or running twice, leaves exactly one effect in each destination (r3's experiment case).

EVERY_DESTINATION = ('<harvest>{"items":['
                     '{"kind":"lesson","text":"one row","destination":"dmk","why_durable":"it holds anywhere"},'
                     '{"kind":"people","text":"one log line,\\nwritten on two","destination":"experiment",'
                     '"target":"integradora-replicability"},'
                     '{"kind":"lesson","text":"one skill proposal","destination":"skill_change","target":"s",'
                     '"why_durable":"it holds anywhere"},'
                     '{"kind":"lesson","text":"one context proposal","destination":"context",'
                     '"why_durable":"it holds anywhere"}]}</harvest>')


@pytest.mark.parametrize('cut', ['none', 'dmk', 'experiment', 'skill_change', 'context'])
def test_each_effect_is_created_once_per_request_and_item(sueno, monkeypatch, cut):
    s = sueno
    s.wake()
    s.sh('night')
    [rid] = s.pending()
    real = harvest.perform
    armed = [cut != 'none']

    def perform(effect, runner, **how):
        real(effect, runner, **how)
        if armed[0] and effect['destination'] == cut:
            armed[0] = False
            raise Crash('between the effect and its checkpoint')
    monkeypatch.setattr(harvest, 'perform', perform)
    with pytest.raises(Crash) if cut != 'none' else pytest.MonkeyPatch.context():
        s.owner_collects(raw=EVERY_DESTINATION)
    harvest.consolidate(s.profile, apply=True, runner=s.run)
    harvest.consolidate(s.profile, apply=True, runner=s.run)
    routing = s.profile['routing']
    log = Path(routing['experiments'][0]['log']).read_text()
    assert len(s.rows()) == 1 and log.count(f'[harvest {rid}#2]') == 1
    [entry] = [line for line in log.splitlines() if 'one log line' in line]  # one line, reversibly
    assert entry.endswith(f'one log line,\\nwritten on two [harvest {rid}#2]')
    answer = json.loads((harvest.state_paths(s.profile)[2] / f'{rid}.json').read_text())
    assert sorted(answer['consolidated']) == [0, 1, 2, 3]  # a replay is acknowledged, never held as divergent
    assert len(list(Path(routing['skills']['outbox']).iterdir())) == 1
    assert len(list(Path(routing['context']['outbox']).iterdir())) == 1


# SabioAstra's r2 cases stay closed (now in the one record and the owner's half).

def test_r2_an_acceptance_cut_before_its_cursor_move_is_completed_from_the_answer(sueno, monkeypatch):
    s = sueno
    s.wake()
    s.sh('night')
    [rid] = s.pending()
    real = harvest.checkpoint
    armed = [True]

    def checkpoint(path, value):
        real(path, value)
        if armed[0] and path.parent.name == 'answers':
            armed[0] = False
            raise Crash('between the answer and the cursor')
    monkeypatch.setattr(harvest, 'checkpoint', checkpoint)
    with pytest.raises(Crash):
        s.owner_collects()
    harvest.plan(s.profile, now=NOW + HOUR)  # any later plan completes it, never waits for it again
    state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
    assert harvest.find_request(state, rid) is None


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_r2_a_halt_between_two_writes_keeps_the_first_and_holds_the_second(sueno, arrives):
    s = sueno
    s.wake()
    s.sh('night')
    two = ('<harvest>{"items":[{"kind":"lesson","text":"the first","destination":"dmk","why_durable":"w"},'
           '{"kind":"lesson","text":"the second","destination":"dmk","why_durable":"w"}]}</harvest>')
    for rid in s.pending():
        put_docs(core_store(s.profile), harvest_original(rid), *answering_turn(f'o-{rid[:12]}', two))
        harvest.collect_answer(s.profile, rid, now=NOW)
    seen = []
    effects = harvest.consolidate(s.profile, apply=True, runner=s.run,
                                  before_effect=lambda e: (seen.append(e), arrives if len(seen) > 1 else None)[1])
    assert len(s.rows()) == 1 and effects[-1]['halted']
    harvest.consolidate(s.profile, apply=True, runner=s.run)
    assert len(s.rows()) == 2


def answered_by_hand(s):
    """Night, then the core answers and the owner collects; nothing is applied yet."""
    s.wake()
    s.sh('night')
    for rid in s.pending():
        put_docs(core_store(s.profile), harvest_original(rid), *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('x')))
        assert harvest.collect_answer(s.profile, rid, now=NOW)['state'] == 'answered'
    profile = json.loads(Path(s.cfg).read_text())['profile']
    return lambda *more: harvest.main(['consolidate', '--profile', profile, '--apply', *more])


def test_the_hand_run_apply_writes_nothing_while_stop_is_present(sueno, capsys):
    s = sueno
    apply = answered_by_hand(s)
    s.stop.parent.mkdir(parents=True, exist_ok=True)
    s.stop.touch()
    assert apply('--sueno-config', s.cfg) == 4 and s.rows() == []
    assert 'STOP is present' in capsys.readouterr().out
    s.stop.unlink()
    assert apply('--sueno-config', s.cfg) == 0 and len(s.rows()) == 1
    assert apply('--sueno-config', s.cfg) == 0 and len(s.rows()) == 1


def test_the_hand_run_apply_checks_a_named_stop_file(sueno, tmp_path):
    s = sueno
    apply = answered_by_hand(s)
    stop = tmp_path / 'my-STOP'
    stop.touch()
    assert apply('--sueno-config', s.cfg, '--stop-file', str(stop)) == 4 and s.rows() == []
    stop.unlink()
    assert apply('--sueno-config', s.cfg, '--stop-file', str(stop)) == 0 and len(s.rows()) == 1


def test_the_hand_run_apply_stops_when_the_human_returns(sueno, monkeypatch):
    s = sueno
    apply = answered_by_hand(s)
    real = sueno_watch.human_since
    monkeypatch.setattr(sueno_watch, 'human_since', lambda cfg, after: (human_turn(s.gateway, after + HOUR),
                                                                         real(cfg, after))[1])
    assert apply('--sueno-config', s.cfg) == 4 and s.rows() == []


def test_the_hand_run_apply_on_a_live_profile_needs_the_guard(sueno):
    apply = answered_by_hand(sueno)
    assert apply() == 2 and sueno.rows() == []


# Fourth review: STOP is the last check before an effect, after every read; the window of the
# human's return opens on command entry; an accepted answer never holds a wake's budget.

class Killed(BaseException):
    """The process dies here."""


def stop_during_the_human_read(s, monkeypatch, *, after_owner=False):
    real = sueno_watch.human_since

    def slow_read(cfg, after):
        if not after_owner or s.calls('owner'):  # the read inside the admission's last check
            s.stop.parent.mkdir(parents=True, exist_ok=True)
            s.stop.touch()  # STOP arrives while the slow source is being read
        return real(cfg, after)
    monkeypatch.setattr(sueno_watch, 'human_since', slow_read)


def test_r4_stop_arriving_during_the_last_read_holds_the_admission(sueno, monkeypatch):
    s = sueno
    s.wake()
    stop_during_the_human_read(s, monkeypatch, after_owner=True)
    s.sh('night')
    assert s.calls('owner') and s.journal() == [] and s.calls() == []
    [rid] = s.pending()  # resumable: the request stays pending with its wake
    assert s.pending()[rid][1]['wake'] == s.current_wake()['id']


def test_r4_stop_arriving_during_the_last_read_holds_the_hand_run_apply(sueno, monkeypatch):
    s = sueno
    apply = answered_by_hand(s)
    stop_during_the_human_read(s, monkeypatch)
    assert apply('--sueno-config', s.cfg) == 4 and s.rows() == []


def test_r4_a_named_stop_file_adds_to_the_canonical_stop(sueno, tmp_path):
    s = sueno
    apply = answered_by_hand(s)
    s.stop.parent.mkdir(parents=True, exist_ok=True)
    s.stop.touch()
    absent = tmp_path / 'absent-STOP'
    assert apply('--sueno-config', s.cfg, '--stop-file', str(absent)) == 4 and s.rows() == []
    s.stop.unlink()
    assert apply('--sueno-config', s.cfg, '--stop-file', str(absent)) == 0 and len(s.rows()) == 1


def test_r4_a_human_turn_during_the_profile_load_holds_the_hand_run_apply(sueno, monkeypatch):
    s = sueno
    apply = answered_by_hand(s)
    real = harvest.load_profile

    def slow_load(path):
        human_turn(s.gateway, NOW + dt.timedelta(seconds=1))
        monkeypatch.setenv('SUENO_NOW', (NOW + dt.timedelta(seconds=2)).isoformat())
        return real(path)
    monkeypatch.setattr(harvest, 'load_profile', slow_load)
    assert apply('--sueno-config', s.cfg) == 4 and s.rows() == []


def cut_between_answer_and_cursor(monkeypatch):
    real = harvest.advance_cursor
    calls = []

    def crash(entry, answer):
        calls.append(answer['request_id'])
        if len(calls) == 1:
            raise Killed('after the answer, before the cursor')
        return real(entry, answer)
    monkeypatch.setattr(harvest, 'advance_cursor', crash)


@pytest.mark.parametrize('retry', [True, False])
def test_r4_an_accepted_answer_never_holds_the_next_wake(core_profile, tmp_path, monkeypatch, retry):
    s = build(core_profile, tmp_path, monkeypatch, canary_once=False)
    s.wake()
    s.sh('night')
    [rid] = s.pending()
    put_docs(core_store(s.profile), harvest_original(rid), *answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('x')))
    cut_between_answer_and_cursor(monkeypatch)
    with pytest.raises(Killed):
        harvest.collect_answer(s.profile, rid, now=NOW)
    path = harvest.state_paths(s.profile)[2] / f'{rid}.json'
    saved = path.read_text()
    if retry:  # the ordinary retry recognizes its own saved acceptance and settles the cursor
        again = harvest.collect_answer(s.profile, rid, now=NOW + HOUR)
        assert again['state'] == 'answered' and rid not in s.pending()
        assert path.read_text() == saved  # the original evidence is kept
    assert s.wake() == 'sleep ended'
    add_codex_turn(s.tmp, 9001, int((NOW - HOUR).timestamp() * 1000))
    add_codex_turn(s.tmp, 9002, int((NOW - HOUR / 2).timestamp() * 1000))
    human_turn(s.gateway, NOW)
    next_silence(s, monkeypatch)
    s.sh('night')  # no plan between them: settlement comes first, before any budget
    assert rid not in s.pending() and path.read_text() == saved
    assert [c for c in s.calls() if f'harvest:{rid}' in c] == [s.calls()[0]]  # never admitted again
    second = s.current_wake()['id']
    assert rid not in harvest.wake_requests(s.profile, second)
    [new] = harvest.wake_requests(s.profile, second)
    assert f'harvest:{new}' in [e['dedup'] for e in s.journal()]


def test_r4_the_documented_collect_command_runs_under_isolated_python(tmp_path):
    for script in ('session_harvest.py', 'harvest_sueno.py', 'sueno_watch.py'):
        done = subprocess.run([sys.executable, '-B', '-I', str(SCRIPTS / script), '--help'],
                              capture_output=True, text=True, cwd=tmp_path)
        assert done.returncode == 0, (script, done.stderr)


def test_r2_a_top_level_list_is_an_invalid_answer_not_a_crash():
    with pytest.raises(ValueError, match='JSON object'):
        harvest.parse_answer('<harvest>[]</harvest>')


def test_a_stop_made_with_touch_is_reported(sueno, capsys):
    s = sueno
    s.outbox.mkdir()
    s.stop.touch()
    s.sh('status')
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('{')]
    assert json.loads(lines[-1])['stopped'] == {'present': True, 'reason': None}


def test_a_dry_check_writes_nothing_even_when_it_would_wake(sueno):
    s = sueno
    assert sueno_watch.check(sueno_watch.load(s.cfg), dry_run=True) == 'would wake (silence)'
    assert not (s.tmp / 'watch').exists() and s.starts == []


# The rehearsals that lived beside the scratch copy, run here by CI.

BAD_PATHS = ('relative/x', '~/x', '~someone/x', '.', '')


def test_every_path_input_refuses_a_value_that_is_not_absolute(tmp_path):
    core = tmp_path / 'core'
    core.mkdir()
    entry = tmp_path / 'entry.json'
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps(dict(schema='dmk.session-harvest-profile/v1', being='x', mode='live',
                                       state_dir=str(tmp_path / 'state'), budget=dict(max_sessions_per_night=1),
                                       inventory=[dict(kind='core-entries', owner='x',
                                                       entries=[dict(entry=str(entry), conversation='1:1')])])))
    base = dict(runtime=str(SCRIPTS), profile=str(profile), gateway_db=str(tmp_path / 'gw.sqlite'),
                flag_store=str(tmp_path / 'flag.sqlite'), flag_cli='/bin/true', outbox=str(tmp_path / 'outbox'),
                watch=dict(human_id=1, silence_hours=2.5, entries=[str(entry)], state_dir=str(tmp_path / 'watch')))

    def setter(name):
        def apply(cfg, bad):
            key = name.split(' ', 1)[1]
            if key.startswith('watch.'):
                sub = key.split('.', 1)[1]
                cfg['watch'][sub.rstrip('[]')] = [bad] if sub.endswith('[]') else bad
            else:
                cfg[key] = bad
            return 'config'
        return apply

    def active(cfg, bad):
        (tmp_path / 'watch').mkdir(exist_ok=True)
        (tmp_path / 'watch' / 'watch.json').write_text(json.dumps(dict(active=bad)))
        return 'active'
    mutators = {name: setter(name) for name in sueno_watch.PATH_INPUTS if name.startswith('config ')}
    mutators['cli --config'] = lambda cfg, bad: 'cli'
    mutators['entry.json dir'] = lambda cfg, bad: (entry.write_text(json.dumps(dict(dir=bad))), 'entry')[1]
    mutators['state watch.json active'] = active
    assert set(mutators) == set(sueno_watch.PATH_INPUTS)
    failures = []
    for bad in BAD_PATHS:
        for name in sueno_watch.PATH_INPUTS:
            cfg = copy.deepcopy(base)
            entry.write_text(json.dumps(dict(dir=str(core))))
            (tmp_path / 'watch' / 'watch.json').unlink(missing_ok=True)
            kind = mutators[name](cfg, bad)
            path = tmp_path / 'sueno.json'
            path.write_text(json.dumps(cfg))
            config = bad if kind == 'cli' else str(path)
            runs = [('harvest_sueno.py', 'status'), ('sueno_watch.py', 'status')]
            if name in ('config runtime', 'config profile', 'config flag_store', 'config flag_cli'):
                runs = runs[:1]  # pipeline-only keys
            if name == 'entry.json dir':
                runs = runs[1:]  # read by the watcher
            for script, action in runs:
                done = subprocess.run([sys.executable, '-B', '-I', str(SCRIPTS / script), action, '--config', config],
                                      capture_output=True, text=True, env=dict(os.environ, HOME=str(tmp_path)))
                if not (done.returncode == 2 and 'must be an absolute path' in done.stderr):
                    failures.append((bad, name, script, done.returncode, done.stderr[-200:]))
    assert failures == []


LITERAL_NAMES = ['a%20b', 'a?b', 'a#b', 'a[1]b']


def misreadings(name):
    from urllib.parse import unquote
    import re
    found = {unquote(name), re.split(r'[?#]', name)[0], name.replace('?', 'X'), re.sub(r'\[(.)\]', r'\1', name)}
    found.discard(name)
    return sorted(found)


def literal_store(path, marker):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as con:
        con.execute('CREATE TABLE docs(kind TEXT, id TEXT, body TEXT)')
        con.execute('INSERT INTO docs VALUES (?,?,?)', ('original', marker, json.dumps(dict(
            conversation='1:1', author=dict(kind='human', id=1), receipts=dict(reception=2_000_000_000_000)))))
        con.commit()


@pytest.mark.parametrize('name', LITERAL_NAMES)
def test_the_watcher_and_the_pipeline_open_the_file_they_are_named(tmp_path, name):
    literal_store(tmp_path / 'stores' / name, 'literal')
    for decoy in misreadings(name):
        literal_store(tmp_path / 'stores' / decoy, 'decoy')
    with closing(sueno_watch.open_ro(tmp_path / 'stores' / name)) as con:
        assert con.execute('SELECT id FROM docs').fetchone()[0] == 'literal'
    literal_store(tmp_path / 'cores' / name / 'core.sqlite', 'literal')
    (tmp_path / 'entries' / name).mkdir(parents=True)
    (tmp_path / 'entries' / name / 'entry.json').write_text(json.dumps(dict(dir=str(tmp_path / 'cores' / name))))
    for decoy in misreadings(name):
        literal_store(tmp_path / 'cores' / decoy / 'core.sqlite', 'decoy')
        if not (tmp_path / 'entries' / decoy).exists():
            (tmp_path / 'entries' / decoy).mkdir()
            (tmp_path / 'entries' / decoy / 'entry.json').write_text(
                json.dumps(dict(dir=str(tmp_path / 'cores' / decoy))))
    events, _ = sueno_watch.core_events(str(tmp_path / 'entries' / name / 'entry.json'), 1, 0)
    assert [e['id'] for e in events] == ['literal']
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps(dict(schema='dmk.session-harvest-profile/v1', being='x', mode='live',
                                       state_dir=str(tmp_path / 'state'), budget=dict(max_sessions_per_night=1),
                                       inventory=[dict(kind='core-entries', owner='x', entries=[dict(
                                           entry=str(tmp_path / 'entries' / name), name='e', conversation='1:1')])])))
    cfg = dict(runtime=str(SCRIPTS), profile=str(profile), gateway_db=str(tmp_path / 'stores' / name),
               flag_store=str(tmp_path / 'flag.sqlite'), flag_cli='/bin/true', outbox=str(tmp_path / 'outbox'),
               watch=dict(human_id=1, silence_hours=2.5, entries=[str(tmp_path / 'entries' / name / 'entry.json')],
                          state_dir=str(tmp_path / 'watch')))
    (tmp_path / 'configs' / name).mkdir(parents=True)
    (tmp_path / 'configs' / name / 'sueno.json').write_text(json.dumps(cfg))
    for decoy in misreadings(name):
        (tmp_path / 'configs' / decoy).mkdir(parents=True, exist_ok=True)
        (tmp_path / 'configs' / decoy / 'sueno.json').write_text(json.dumps(dict(cfg, runtime='/nonexistent')))
    _, _, planner = harvest_sueno.load(str(tmp_path / 'configs' / name / 'sueno.json'))
    assert Path(planner.__file__).resolve().parent == SCRIPTS


def test_a_planner_imported_from_anywhere_but_the_runtime_is_refused(tmp_path):
    stale = tmp_path / 'stale'
    stale.mkdir()
    (stale / 'session_harvest.py').write_text('def load_profile(p):\n    return {}\n')
    (tmp_path / 'entry.json').write_text(json.dumps(dict(dir=str(tmp_path))))
    cfg = dict(runtime=str(SCRIPTS), profile=str(tmp_path / 'p.json'), gateway_db=str(tmp_path / 'g'),
               flag_store=str(tmp_path / 'f'), flag_cli='/bin/true', outbox=str(tmp_path / 'o'),
               watch=dict(human_id=1, silence_hours=2.5, entries=[str(tmp_path / 'entry.json')],
                          state_dir=str(tmp_path / 'w')))
    (tmp_path / 's.json').write_text(json.dumps(cfg))
    code = (f'import sys; sys.path.insert(0, {str(stale)!r}); import session_harvest; '
            f'sys.path.insert(0, {str(SCRIPTS)!r}); import harvest_sueno; harvest_sueno.load({str(tmp_path / "s.json")!r})')
    done = subprocess.run([sys.executable, '-B', '-I', '-c', code], capture_output=True, text=True)
    assert done.returncode != 0 and 'not from the selected runtime' in done.stderr


def test_the_unit_templates_run_the_selected_release_and_never_a_separate_copy():
    units = Path(__file__).resolve().parents[1] / 'templates' / 'systemd'
    for name in ('dmk-sueno-watch.service', 'dmk-harvest-sueno.service'):
        text = (units / name).read_text()
        starts = [line for line in text.splitlines() if line.startswith('ExecStart=')]
        assert starts and all('%h/.local/share/daimon-memory-kit/runtime/current/scripts/' in line for line in starts)
        assert '.local/share/dmk-harvest-sueno' not in text
        assert not any('--apply' in line for line in starts)  # the apply is a reviewed, manual step
    assert '[Install]' not in (units / 'dmk-harvest-sueno.service').read_text()  # only the watcher starts it


# The night report states the real coverage: Topics with human turns against the Topics the harvest names.

def turn_in(gateway, at, thread, title=None, chat=100, status='done'):
    with closing(sqlite3.connect(gateway)) as con:
        con.execute('CREATE TABLE IF NOT EXISTS sessions(chat_id INTEGER, thread_id INTEGER, session_title TEXT)')
        update = con.execute('SELECT COALESCE(MAX(update_id), 0) + 1 FROM incoming_updates').fetchone()[0]
        message = {'chat': dict(id=chat), 'from': dict(id=HUMAN, is_bot=False)} | (
            {'message_thread_id': thread} if thread else {})
        con.execute('INSERT INTO incoming_updates VALUES (?,?,?,?)', (update, at.isoformat(), status,
                                                                       json.dumps(dict(message=message))))
        if title is not None:
            con.execute('INSERT INTO sessions VALUES (?,?,?)', (chat, thread or 0, title))
        con.commit()


def test_the_night_report_says_from_how_many_topics_with_turns_something_arrived(sueno):
    s = sueno
    turn_in(s.gateway, NOW - 4 * HOUR, 7, 'Garden')
    turn_in(s.gateway, NOW - 5 * HOUR, 8)
    turn_in(s.gateway, NOW - 6 * HOUR, None)  # the chat's General, outside any thread
    turn_in(s.gateway, NOW - 4 * HOUR, 1)  # a second turn in a named Topic counts it once
    turn_in(s.gateway, NOW - 30 * HOUR, 9, 'Yesterday')  # outside the window
    assert s.wake() == 'woke (silence)'
    s.sh('night')
    [night] = sorted(harvest.state_paths(s.profile)[3].iterdir())
    lines = (night / 'report.md').read_text().splitlines()
    [line] = [x for x in lines if x.startswith('Coverage:')]
    # Named by the harvest is not learned from: nothing has arrived from coreclaude.
    assert line.startswith('Coverage: 0 of 4 Topics with human turns in the last 24 h have an accepted harvest '
                           'answer; named by the harvest, nothing arrived yet: coreclaude; no path: Garden, '
                           'General, thread 8. Read: ')
    assert 'Yesterday' not in line and line.endswith('gateway.')
    assert json.loads((night / 'plan.json').read_text())['coverage'] == line


def test_coverage_that_cannot_be_read_is_said_and_never_holds_the_night(sueno):
    s = sueno
    cfg = sueno_watch.load(s.cfg)
    os.unlink(s.gateway)
    assert sueno_watch.topic_coverage(cfg, {'100:1': 'one'}, {}) == \
        'Coverage: unknown, a source could not be read (Unreadable).'


def coverage_of(s, monkeypatch, core_events, covered, arrived=None):
    """The line over the fixture's Gateway store plus synthetic core events (a watched entry's)."""
    cfg = sueno_watch.load(s.cfg)
    real = sueno_watch.human_turns
    monkeypatch.setattr(sueno_watch, 'human_turns', lambda cfg, days: (
        lambda found: (found[0] + [dict(at=at, source='core:daimon-alpha', id=f'o{i}', conversation=conversation)
                                   for i, (at, conversation) in enumerate(core_events)], found[1], found[2]))(
        real(cfg, days)))
    return sueno_watch.topic_coverage(cfg, covered, arrived or {})


def test_a_topic_is_its_chat_and_thread_and_a_relayed_general_counts_once(sueno, monkeypatch):
    s = sueno  # the fixture's own turn: chat 100, thread 1
    turn_in(s.gateway, NOW - 4 * HOUR, 7, 'Garden', chat=100)
    turn_in(s.gateway, NOW - 4 * HOUR, 7, 'Orchard', chat=200)  # same thread number, another chat
    turn_in(s.gateway, NOW - 5 * HOUR, None, 'Lobby', chat=100, status='journaled')  # General, relayed to a core
    turn_in(s.gateway, NOW + 2 * HOUR, 9, 'Tomorrow', chat=100)  # after now: not counted
    line = coverage_of(s, monkeypatch, [(NOW - 5 * HOUR, '100:0')], {'100:7': 'garden', '100:1': 'one'},
                       {'100:7': '2026-12-20', '200:7': '2026-12-21'})  # an answer of a Topic no longer named
    assert line.startswith('Coverage: 1 of 4 Topics with human turns in the last 24 h have an accepted harvest '
                           'answer (latest: garden 2026-12-20); named by the harvest, nothing arrived yet: one; '
                           'no path: Lobby, Orchard. Read: ')
    assert 'Tomorrow' not in line


def test_a_core_topic_without_a_gateway_title_is_named_by_its_entry(sueno, monkeypatch):
    line = coverage_of(sueno, monkeypatch, [(NOW - HOUR, '300:5')], {'100:1': 'one'})
    assert 'nothing arrived yet: one; no path: alpha.' in line


def test_who_writes_in_sueno_json_can_ask_whether_a_turn_is_what_wakes(capsys, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['sueno_watch.py', 'rules'])
    assert sueno_watch.main() == 0 and json.loads(capsys.readouterr().out)['asleep'] == 'woke-by-turn/v1'


def test_one_that_moved_asleep_is_not_one_without_a_path_until_it_wakes(sueno):
    s = sueno
    turn_in(s.gateway, NOW - 4 * HOUR, 7, 'Garden', chat=100)
    cfg, asleep = sueno_watch.load(s.cfg), {'100:7': NOW - 3 * HOUR, '100:8': NOW}
    line = sueno_watch.topic_coverage(cfg, {'100:1': 'one'}, {}, asleep=asleep)
    assert 'moved asleep, not asked: Garden.' in line and 'no path' not in line
    both = {'100:1': 'one', '100:7': 'garden'}
    for woke in ({}, {'100:7': False}):  # that the harvest names it is no turn
        line = sueno_watch.topic_coverage(cfg, both, {}, asleep=asleep, woke=woke)
        assert 'nothing arrived yet: one; moved asleep, not asked: Garden.' in line
    line = sueno_watch.topic_coverage(cfg, both, {}, asleep=asleep, woke={'100:7': True})
    assert 'nothing arrived yet: garden, one.' in line and 'asleep' not in line
    assert 'no path: Garden.' in sueno_watch.topic_coverage(cfg, {'100:1': 'one'}, {}, asleep=asleep, woke={'100:7': True})
    line = sueno_watch.topic_coverage(cfg, both, {}, asleep=asleep, woke={'100:7': 'OSError: gone'})
    assert 'nobody can tell whether they woke: Garden.' in line and 'asleep' not in line and 'no path' not in line


def test_one_that_somebody_wrote_to_since_it_moved_and_that_nobody_enrolled_has_no_path(sueno):
    s = sueno
    turn_in(s.gateway, NOW - 4 * HOUR, 7, 'Garden', chat=100)
    for moved in (NOW - 5 * HOUR, NOW - 4 * HOUR):
        line = sueno_watch.topic_coverage(sueno_watch.load(s.cfg), {'100:1': 'one'}, {}, asleep={'100:7': moved})
        assert 'no path: Garden.' in line and 'asleep' not in line


@pytest.mark.parametrize('title', [b'\xff\xfe'])
def test_a_title_of_another_type_never_breaks_the_line_or_the_night(sueno, monkeypatch, title):
    s = sueno
    turn_in(s.gateway, NOW - 4 * HOUR, 8, title)
    line = coverage_of(s, monkeypatch, [], {'100:1': 'one'})
    assert line.startswith('Coverage: 0 of 2 ') and 'no path: thread 8' in line
    monkeypatch.setattr(sueno_watch, 'topic_key', lambda *a: (_ for _ in ()).throw(TypeError('bad')))
    assert sueno_watch.topic_coverage(sueno_watch.load(s.cfg), {}, {}) == \
        'Coverage: unknown, a source could not be read (TypeError).'


# A sleep collects by itself what earlier sleeps asked, no request holds the others' place for ever,
# and whatever waits, expired or was not applied is told through the capture worker's alerts.

@pytest.fixture
def nights(core_profile, tmp_path, monkeypatch):
    """Sleeps in a row, with a capture worker whose outbox the observer reads."""
    s = build(core_profile, tmp_path, monkeypatch, canary_once=False)
    from capture_inbox import Inbox
    binding = dict(subject='fixture')
    (tmp_path / 'worker-binding.json').write_text(json.dumps(binding))
    s.inbox = Inbox(tmp_path / 'capture.sqlite', binding)
    s.worker = tmp_path / 'worker.json'
    s.worker.write_text(json.dumps(dict(binding=str(tmp_path / 'worker-binding.json'), inbox=str(s.inbox.path))))
    s.configure = lambda **keys: Path(s.cfg).write_text(json.dumps(dict(json.loads(Path(s.cfg).read_text()), **keys)))
    s.configure(alerts_worker_profile=str(s.worker))
    s.at = NOW
    s.count = 0

    def night():
        """One more sleep; returns the requests it created or resumed."""
        if s.count:
            assert s.wake() in ('sleep ended', 'stopped')
            human_turn(s.gateway, s.at + HOUR)
            s.at += 4 * HOUR
            monkeypatch.setenv('SUENO_NOW', s.at.isoformat())
        s.count += 1
        assert s.wake() == 'woke (silence)'
        s.sh('night')
        return set(harvest.wake_requests(s.profile, s.current_wake()['id']))

    def told():
        """The open incidents, as the observer receives them: {state: [(summary, action)]}."""
        from provider_status import Alerts, safe_projection
        Alerts(s.inbox)
        with s.inbox.connect() as con:
            kinds = {digest: json.loads(problem)['harvest']['state'] for digest, problem in con.execute(
                "SELECT id, problem_json FROM operational_alerts WHERE state='open'")}
            keys = [row[0] for row in con.execute('SELECT id FROM operational_alerts ORDER BY rowid')]
        found = {}
        for key, item in zip(keys, safe_projection(s.inbox)['items']):
            if item['processing_state'] == 'open':
                found.setdefault(kinds[key], []).append((item['summary'], item['action']))
        return found
    s.night, s.told = night, told
    s.report = lambda: sorted(harvest.state_paths(s.profile)[3].iterdir())[-1].joinpath('report.md').read_text()
    s.destination = lambda rid: harvest.find_request(
        harvest.load_cursors(harvest.state_paths(s.profile)[1]), rid)[2]['destination']
    s.answer = lambda rid, raw, **more: put_docs(core_store(s.profile), harvest_original(rid),
                                                 *answering_turn(f'o-{rid[:12]}', raw, **more))
    return s


def test_the_next_sleep_collects_by_itself_and_tells_until_the_owner_applies(nights, capsys):
    s = nights
    [rid] = s.night()
    assert s.told() == {}  # asked tonight: nothing is late
    s.answer(rid, ONE_PRACTICE.format('the practice'))
    assert rid not in s.night() and rid not in s.pending()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()
    assert s.rows() == []  # writing to the memory stays by hand
    [(summary, action)] = s.told()['unapplied']
    assert rid[:8] in summary and '1 item(s) left' in summary and '--apply' in action
    assert f'request {rid[:8]}: collected, 1 item(s)' in s.report()
    profile = json.loads(Path(s.cfg).read_text())['profile']
    capsys.readouterr()
    assert harvest.main(['consolidate', '--profile', profile, '--apply', '--sueno-config', s.cfg]) == 0
    assert len(s.rows()) == 1 and 'unapplied' not in s.told()  # and the apply itself closes it
    out, err = capsys.readouterr()  # the output stays one line per item, for who reads it
    assert [json.loads(line)['destination'] for line in out.splitlines()] == ['dmk'] and 'notices: 0 open' in err


def test_a_duplicate_of_a_first_answer_is_in_the_report_until_who_applies_drops_it(nights, capsys):
    s = nights
    [first] = s.night()
    s.answer(first, ONE_PRACTICE.format('the practice'))
    [second] = s.night()  # the other Topic, asked for the first time, answers the same
    harvest.ingest(s.profile, second, ONE_PRACTICE.format('the practice'))
    s.night()
    profile = json.loads(Path(s.cfg).read_text())['profile']

    def apply(*more):
        capsys.readouterr()
        code = harvest.main(['consolidate', '--profile', profile, '--apply', '--sueno-config', s.cfg, *more])
        return code, capsys.readouterr()
    assert apply()[0] == 0 and len(s.rows()) == 1
    s.night()
    [(summary, _)] = s.told()['unapplied']
    assert second[:8] in summary
    assert f'possible duplicate {second}#1 of ' in s.report() and '--write or --drop' in s.report()
    assert apply('--write', f'{second}#1', '--drop', f'{second}#1')[0] == 2
    assert apply('--drop', f'{first}#1')[0] == 2 and len(s.rows()) == 1
    code, said = apply('--drop', f'{second}#1')
    assert code == 0 and json.loads(said.out)['action'] == 'drop'
    assert len(s.rows()) == 1 and 'unapplied' not in s.told()


INVALID = ['no block at all, with a private phrase', '<harvest>{"items": 3}</harvest>', '<harvest>{broken</harvest>']


@pytest.mark.parametrize('raw', INVALID)
def test_an_invalid_answer_is_not_collected_and_leaves_its_place_the_same_night(nights, raw):
    s = nights
    [rid] = s.night()
    asked = s.destination(rid)
    s.answer(rid, raw)
    [other] = s.night()
    assert s.destination(other) != asked and rid not in s.pending()
    state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
    _, entry, record = harvest.find_request(state, rid)
    assert 'through_turn' not in entry and record['expired_by'] == s.current_wake()['id']  # no cursor moved
    assert not (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()
    [(summary, action)] = s.told()['expired']
    assert 'no valid harvest block' in summary and rid in action
    assert 'private phrase' not in summary + action


def test_collecting_by_hand_refuses_the_same_invalid_answer(nights, capsys):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    profile = json.loads(Path(s.cfg).read_text())['profile']
    capsys.readouterr()
    assert harvest.main(['collect', '--profile', profile, '--request-id', rid]) == 4
    assert json.loads(capsys.readouterr().out)['state'] == 'invalid' and rid in s.pending()


@pytest.mark.parametrize('stopped', [dict(reason='refusal'), dict(reason='max_tokens', can_continue=True),
                                     dict(reason='it took too long', deadline=True), {}])
def test_an_answer_whose_turn_was_stopped_early_is_not_accepted_and_no_cursor_moves(nights, stopped):
    s = nights
    [rid] = s.night()
    (_, turn), delivery = answering_turn(f'o-{rid[:12]}', ONE_PRACTICE.format('half of it'))
    put_docs(core_store(s.profile), harvest_original(rid), ('turn', dict(turn, stopped_early=stopped)), delivery)
    assert harvest.read_core_answer(s.profile, rid)['state'] == 'invalid'
    again = s.night()
    assert rid not in again and rid not in s.pending() and s.rows() == []
    assert not (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists() and 'expired' in s.told()
    _, entry, record = harvest.find_request(harvest.load_cursors(harvest.state_paths(s.profile)[1]), rid)
    assert 'through_turn' not in entry and record['unanswered']['cause'] == 'invalid'


def test_a_request_never_answered_is_told_then_expires_and_another_topic_is_asked(nights):
    s = nights
    [rid] = s.night()
    asked = s.destination(rid)
    assert s.night() == {rid}  # one more chance: resumed, and told from now on
    [(summary, action)] = s.told()['waiting']
    assert rid[:8] in summary and 'not been answered' in summary and 'usable answer: 1.' in summary
    [other] = s.night()
    assert s.destination(other) != asked and rid not in s.pending()
    assert set(s.told()) == {'expired'} and 'not been answered' in s.told()['expired'][0][0]
    s.answer(other, ONE_PRACTICE.format('x'), session='100:1~1', conversation='100:1')
    s.answer(rid, ONE_PRACTICE.format('late'))  # nothing asked is lost: the late answer is accepted
    assert harvest.collect_answer(s.profile, rid, now=s.at)['state'] == 'answered'
    assert 'expired' not in {n['state'] for n in harvest.open_notices(s.profile)}


def test_an_expired_topic_is_asked_again_and_its_notice_closes(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    [other] = s.night()
    harvest.ingest(s.profile, other, 'nothing new', now=s.at)
    [renewed] = s.night()
    assert renewed != rid and s.destination(renewed) == '100:2' and s.told() == {}


def test_a_held_answer_takes_no_place_and_expires(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, ONE_PRACTICE.format('x'), originals=[f'o-{rid[:12]}', 'o-another'])
    [other] = s.night()
    assert other != rid and rid in s.pending()  # still waiting, and another Topic was asked tonight
    assert 'is held' in s.told()['waiting'][0][0]
    s.night()
    assert rid not in s.pending() and 'is held' in s.told()['expired'][0][0]


def test_a_record_that_cannot_be_read_never_stops_the_others(nights, monkeypatch):
    s = nights
    [rid] = s.night()
    real = harvest.read_core_answer
    monkeypatch.setattr(harvest, 'read_core_answer', lambda profile, request: (
        (_ for _ in ()).throw(sqlite3.DatabaseError('malformed')) if request == rid else real(profile, request)))
    [other] = s.night()
    assert other != rid and 'could not be read' in s.told()['waiting'][0][0]


def test_the_bound_is_configurable_and_checked(nights):
    s = nights
    s.configure(expire_after_sleeps=1)
    [rid] = s.night()
    s.night()
    assert rid not in s.pending()
    for bad in (0, -1, 1.5, True, 'two'):
        s.configure(expire_after_sleeps=bad)
        with pytest.raises(ValueError, match='expire_after_sleeps'):
            harvest_sueno.load(s.cfg)


def test_a_request_planned_by_hand_expires_too(nights):
    s = nights
    hand = harvest.plan(s.profile, now=NOW - HOUR)['requests'][0]['request_id']
    s.night()
    assert hand in s.pending() and s.told()['waiting']
    s.night()
    assert hand not in s.pending()


def test_running_the_night_twice_counts_one_sleep(nights):
    s = nights
    [rid] = s.night()
    s.night()
    s.sh('night')
    wake = json.loads(Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active']).read_text())
    Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active']).write_text(
        json.dumps(dict(wake, state='sleeping')))
    s.sh('night')  # as after a crash before the wake ended
    assert s.pending()[rid][1]['unanswered']['wakes'] == [wake['id']]
    assert s.report().count(f"## Sleep {wake['id']}") == 1


def test_a_refused_admission_holds_its_topic_and_stops_nobody(nights):
    s = nights
    s.control(engine='old')
    s.night()
    assert not s.stop.exists() and s.current_wake()['state'] == 'done' and s.journal() == []
    [(summary, _)] = s.told()['waiting']
    assert 'its admission was refused.' in summary and 'STOP' not in summary


def test_an_engine_flag_that_answers_for_nobody_still_writes_stop(nights):
    """Not about a Topic: the command that says who owns them does not work."""
    s = nights
    flag = Path(json.loads(Path(s.cfg).read_text())['flag_cli'])
    for broken in (lambda: flag.write_text('#!/bin/sh\nexit 1\n'), flag.unlink):
        broken()
        s.night()
        assert s.stop.exists() and s.current_wake()['state'] == 'stopped'
        [(summary, _)] = s.told()['waiting']
        assert 'admission was refused' in summary and 'STOP' in summary
        s.stop.unlink()


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_stop_or_a_human_holds_the_collection(nights, monkeypatch, arrives):
    s = nights
    [rid] = s.night()
    s.answer(rid, ONE_PRACTICE.format('x'))
    real = harvest_sueno.guard

    def guard(cfg, effect):
        if effect == 'collection':
            if arrives == 'stop':
                s.stop.parent.mkdir(parents=True, exist_ok=True)
                s.stop.touch()
            else:
                human_turn(s.gateway, s.at - dt.timedelta(minutes=1))
        return real(cfg, effect)
    monkeypatch.setattr(harvest_sueno, 'guard', guard)
    s.night()
    assert rid in s.pending() and not (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()


def test_a_sleep_that_only_resumes_writes_its_night_report_and_keeps_the_plan(nights, monkeypatch):
    s = nights
    [rid] = s.night()
    [first] = harvest.state_paths(s.profile)[3].iterdir()
    plan = (first / 'plan.json').read_bytes()
    s.at += 20 * HOUR  # the next night is another day
    assert s.night() == {rid}
    second = sorted(harvest.state_paths(s.profile)[3].iterdir())[-1]
    assert second != first and not (second / 'plan.json').exists() and (first / 'plan.json').read_bytes() == plan
    text = (second / 'report.md').read_text()
    assert 'Coverage: ' in text and f'request {rid[:8]}: resumed' in text and 'notices: 1 open' in text


@pytest.mark.parametrize('worker', [None, 'missing', 'no-inbox', 'other-binding'])
def test_alerts_that_cannot_be_written_are_said_and_stop_nothing(nights, worker):
    s = nights
    value = json.loads(s.worker.read_text())
    if worker == 'no-inbox':
        s.worker.write_text(json.dumps(dict(value, inbox=str(s.tmp / 'absent.sqlite'))))
    if worker == 'other-binding':
        Path(value['binding']).write_text('{"subject":"another"}')
    s.configure(alerts_worker_profile=None if worker is None else
                str(s.tmp / 'absent.json') if worker == 'missing' else str(s.worker))
    [rid] = s.night()
    assert rid in s.pending() and len(s.journal()) == 1 and not (s.tmp / 'absent.sqlite').exists()
    assert ('told nowhere' if worker is None else 'could not be told') in s.report()


def test_two_harvests_on_one_worker_never_close_each_other(nights):
    s = nights
    from provider_status import Alerts, tell_harvest
    one = dict(state='waiting', request='12345678-1234-5678-9abc-123456789abc', since='2026-12-20T00:00:00Z',
               count=1, cause='held')
    tell_harvest(Alerts(s.inbox), 'another harvest', [one])
    s.night()
    assert len(s.told()['waiting']) == 1
    tell_harvest(Alerts(s.inbox), 'another harvest', [])
    assert s.told() == {}


def test_a_harvest_notice_is_built_only_from_checked_fields():
    from provider_status import ALERTS_PROBLEM_CODES, HARVEST_CAUSES, HARVEST_PROBLEMS, harvest_notice
    good = dict(state='waiting', request='12345678-1234-5678-9abc-123456789abc', since='2026-12-20T00:00:00Z',
                count=10 ** 6, cause='held')
    for state in HARVEST_PROBLEMS:
        for cause in HARVEST_CAUSES if state in ('waiting', 'expired') else [None]:
            summary, action = harvest_notice(dict(good, state=state, cause=cause, until='2026-12-27T00:00:00Z',
                                                  **(dict(source='s' * 80, error='E' * 64) if state == 'unread' else {}),
                                                  **(dict(source='s' * 80) if state in ('no_exchange', 'retired') else {}),
                                                  **(dict(source='s' * 80, error='authority_update_needs_endpoint')
                                                     if state == 'not_applied' else {})))
            assert len(summary) <= 280 and len(action) <= 500, (state, cause, len(summary))
    assert {code for _, code in HARVEST_PROBLEMS.values()} <= ALERTS_PROBLEM_CODES
    # A reader refuses its whole page for one code it does not know: these are what the first one knew.
    assert {code for _, code in HARVEST_PROBLEMS.values()} <= {
        'payment_required', 'quota_exhausted', 'authentication_failed', 'access_denied', 'rate_limited',
        'service_unavailable', 'timeout', 'transport_error', 'invalid_request', 'response_incomplete',
        'dispatch_unresolved', 'provider_error'}
    for bad in (dict(state='other'), dict(request='a title'), dict(since='yesterday'), dict(count='3'),
                dict(cause='any text'), dict(request=None), dict(state='edge', cause=None),
                dict(state='edge', cause=None, until='a title'),
                dict(state='unread', cause=None), dict(state='unread', cause=None, source='/a/path', error='OSError'),
                dict(state='unread', cause=None, source='core:one', error='any text'),
                dict(state='retired', cause=None, source='a title'), dict(state='retired', cause=None),
                dict(state='not_applied', cause=None, source='embodiment:x', error='any'),
                dict(state='no_exchange', cause=None), dict(state='no_exchange', cause=None, source='a title')):
        assert harvest_notice(dict(good, **bad)) is None


# No valid answer that arrived is ever passed over: what expired is still read, before planning.

def queued(rid, phase):
    kind, doc = harvest_original(rid)
    return kind, dict(doc, phase=dict(phase=phase))


def cursor(s, session='core:corecodex:100:2~1'):
    return harvest.load_cursors(harvest.state_paths(s.profile)[1])['sessions'][session]


def expired_first(s):
    """Three sleeps: the first asks, the third expires it and asks another Topic. The first's ID."""
    [rid] = s.night()
    s.night()
    s.night()
    assert rid not in s.pending() and s.destination(rid) == '100:2'
    return rid


def test_an_answer_that_arrives_after_the_expiry_is_collected_and_its_range_is_not_asked_again(nights):
    s = nights
    rid = expired_first(s)
    s.answer(rid, ONE_PRACTICE.format('the late practice'))
    s.night()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()
    assert '100:2' not in {record['destination'] for _, record in s.pending().values()}
    assert cursor(s)['last_request'] == rid and 'expired_requests' not in cursor(s)
    assert f'request {rid[:8]}: collected late, 1 item(s)' in s.report()
    assert set(s.told()) <= {'unapplied', 'waiting'} and rid[:8] in s.told()['unapplied'][0][0]
    profile = json.loads(Path(s.cfg).read_text())['profile']
    assert harvest.main(['consolidate', '--profile', profile, '--apply', '--sueno-config', s.cfg]) == 0
    assert len(s.rows()) == 1


def test_an_answer_that_arrives_after_the_renewed_question_is_collected_too(nights):
    s = nights
    rid = expired_first(s)
    put_docs(core_store(s.profile), queued(rid, 'uncertain'))  # its core never sends it again by itself
    [other] = [r for r in s.pending()]
    harvest.ingest(s.profile, other, 'nothing new', now=s.at)
    [renewed] = s.night()
    assert s.destination(renewed) == '100:2'
    s.answer(rid, ONE_PRACTICE.format('the late practice'))
    s.answer(renewed, 'nothing new, I answered this already')
    s.night()
    saved = {p.stem: json.loads(p.read_text())['items'] for p in harvest.state_paths(s.profile)[2].glob('*.json')}
    assert len(saved[rid]) == 1 and saved[renewed] == []


def test_a_request_expired_by_hand_is_still_read(nights):
    s = nights
    [rid] = s.night()
    harvest.expire(s.profile, rid, now=s.at)
    s.answer(rid, ONE_PRACTICE.format('the late practice'))
    s.night()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()


def turn_of(rid, state, **result):
    """A turn that carried the question and answered nothing, as the core writes it (model.rs `TurnState`)."""
    [(kind, turn), _] = answering_turn(f'o-{rid[:12]}', '')
    turn['state'] = dict(state=state, **(dict(result=result, at=1796500000000) if result else {}))
    return kind, turn


REFUSED = dict(result='refused_before_work', reason='quota', reset=None)
# Every state in which a core can have a question (daimon-core model.rs `Phase` and `TurnState`), and
# whether it can still send it to a turn by itself: (phase of the original, its turns, holds).
CORE_STATES = {
    'waits its turn, or behind a Stop, a hold or a pause': ('queued', [], True),
    'queued again: its turn was withdrawn before the harness took it': ('queued', [dict(state='withdrawn')], True),
    'queued again: its turn was cut before it was sent': (
        'queued', [dict(state='finished', result='interrupted', cause='requested')], True),
    'prepared': ('submitting', [dict(state='preparing')], True),
    'sent and never confirmed, its turn over': ('submitting', [dict(state='finished', result='uncertain')], True),
    'working': ('accepted', [dict(state='running')], True),
    'the core restarted under it': ('accepted', [dict(state='recovering')], True),
    'refused by quota, kept to retry': ('retained_unsent', [dict(state='finished', **REFUSED)], True),
    'refused twice': ('retained_unsent', [dict(state='finished', **REFUSED)] * 2, True),
    'a phase this release does not know': ('another', [], True),
    'uncertain: never sent again by itself': ('uncertain', [dict(state='finished', result='uncertain')], False),
    'cut by the quota after it worked: reconciliation': (
        'reconciliation', [dict(state='finished', result='interrupted', cause='quota_after_work')], False),
    'interrupted by its person': (
        'interrupted', [dict(state='finished', result='interrupted', cause='requested')], False),
    'its turn had nothing for it': ('unanswered', [dict(state='finished', result='interrupted')], False),
    'resolved by hand': ('resolved', [], False),
}


@pytest.mark.parametrize('by_hand', [False, True])
@pytest.mark.parametrize('case', CORE_STATES)
def test_a_conversation_is_asked_again_only_once_its_core_is_done_with_the_expired_question(nights, case, by_hand):
    """Two harvest questions in one queue share a turn, and its answer is held for both. Whoever expired
    it, a question that keeps its conversation from being asked is told."""
    s, (phase, turns, holds) = nights, CORE_STATES[case]
    [rid] = s.night()
    put_docs(core_store(s.profile), queued(rid, phase), *(turn_of(rid, **turn) for turn in turns))
    if by_hand:
        harvest.expire(s.profile, rid, now=s.at)
    else:
        s.night()
        s.night()
    for _ in range(2):
        for other in s.pending():
            harvest.ingest(s.profile, other, 'nothing new', now=s.at)
        s.night()
    again = [e for e in s.journal() if e['conversation'] == '100:2' and e['dedup'] != f'harvest:{rid}']
    assert bool(again) is not holds
    if not holds:
        assert 'expired' not in s.told()
        return
    [(summary, action)] = s.told()['expired']
    assert rid[:8] in summary and 'core still holds' in summary and 'not asked again until' in action
    assert f'request {rid[:8]}: expired, but its core still holds it' in s.report()
    with closing(sqlite3.connect(core_store(s.profile))) as con:  # its core gets to it at last
        con.execute("DELETE FROM docs WHERE kind='turn' AND json_extract(body, '$.state.state') IN "
                    "('preparing', 'running', 'recovering')")
        con.commit()
    s.answer(rid, ONE_PRACTICE.format('the late practice'))
    s.night()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists() and 'expired' not in s.told()


@pytest.mark.parametrize('journal, asked', [('has it', False), ('broken', False), ('lost it', True)])
def test_a_question_its_core_never_took_is_looked_for_in_the_journal(nights, journal, asked):
    """The entry of that core is down: it takes what the journal has when it comes back."""
    s = nights
    rid = expired_first(s)
    if journal == 'broken':
        s.control(journal='broken')
    if journal == 'lost it':
        path = s.tmp / 'flagcli' / 'flag-journal.json'
        path.write_text(json.dumps([e for e in s.journal() if e['dedup'] != f'harvest:{rid}']))
    harvest.ingest(s.profile, *s.pending(), 'nothing new', now=s.at)
    s.night()
    assert ('100:2' in {record['destination'] for _, record in s.pending().values()}) is asked
    assert ('expired' in s.told()) is not asked


def test_a_topic_kept_from_being_asked_is_told_for_as_long_as_it_lasts(nights):
    s = nights
    [rid] = s.night()
    put_docs(core_store(s.profile), queued(rid, 'queued'))  # its person stopped the conversation
    harvest.expire(s.profile, rid, now=s.at)
    for _ in range(6):
        for other in s.pending():
            harvest.ingest(s.profile, other, 'nothing new', now=s.at)
        s.night()
        assert len(s.told()['expired']) == 1
    put_docs(core_store(s.profile), queued(rid, 'interrupted'))
    s.night()
    assert 'expired' not in s.told()


def test_an_answer_given_after_a_withdrawn_or_refused_turn_is_collected(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, ONE_PRACTICE.format('the practice'))
    put_docs(core_store(s.profile), turn_of(rid, 'withdrawn'), turn_of(rid, 'finished', **REFUSED))
    s.night()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()


def test_a_store_that_cannot_be_read_does_not_pass_over_an_expired_question(nights, monkeypatch):
    s = nights
    rid = expired_first(s)
    s.answer(rid, ONE_PRACTICE.format('the late practice'))
    harvest.ingest(s.profile, *s.pending(), 'nothing new', now=s.at)
    real = harvest.read_core_answer
    monkeypatch.setattr(harvest, 'read_core_answer', lambda profile, request: (
        (_ for _ in ()).throw(sqlite3.OperationalError('busy')) if request == rid else real(profile, request)))
    s.night()
    assert not s.pending() and f'request {rid[:8]}: expired, and its record could not be read' in s.report()
    assert 'could not be read' in s.told()['expired'][0][0]
    monkeypatch.setattr(harvest, 'read_core_answer', real)
    s.night()
    assert (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()


def unreadable_store(monkeypatch, store, times=None):
    """The real reader over a store that does not open: the next `times` reads of it, or all."""
    real, failed = harvest.open_core_readonly, []

    def opened(path):
        if Path(path).resolve() == Path(store).resolve() and (times is None or len(failed) < times):
            failed.append(path)
            raise sqlite3.OperationalError('database is locked')
        return real(path)
    monkeypatch.setattr(harvest, 'open_core_readonly', opened)
    return failed, lambda: monkeypatch.setattr(harvest, 'open_core_readonly', real)


def answer_others(s, rid):
    for other in s.pending():
        if other != rid:
            harvest.ingest(s.profile, other, 'nothing new', now=s.at)


def test_a_store_locked_for_one_read_does_not_ask_twice(nights, monkeypatch):
    """The first read is the check of whether the conversation may be asked, and the plan reads it well."""
    s = nights
    rid = expired_first(s)
    put_docs(core_store(s.profile), queued(rid, 'queued'))
    answer_others(s, rid)
    failed, _ = unreadable_store(monkeypatch, core_store(s.profile), times=1)
    s.night()
    assert len(failed) == 1 and f'request {rid[:8]}: expired, and its record could not be read' in s.report()
    assert [e['dedup'] for e in s.journal() if e['conversation'] == '100:2'] == [f'harvest:{rid}']
    assert 'could not be read' in s.told()['expired'][0][0]


def test_a_store_that_stays_unreadable_is_told_for_as_long_as_it_lasts(nights, monkeypatch):
    s = nights
    [rid] = s.night()
    put_docs(core_store(s.profile), queued(rid, 'interrupted'))
    harvest.expire(s.profile, rid, now=s.at)  # by hand
    _, mend = unreadable_store(monkeypatch, core_store(s.profile))
    for _ in range(4):
        answer_others(s, rid)
        s.night()
        assert [e['dedup'] for e in s.journal() if e['conversation'] == '100:2'] == [f'harvest:{rid}']
        [(summary, _)] = s.told()['expired']
        assert rid[:8] in summary and 'could not be read' in summary
    mend()
    answer_others(s, rid)
    s.night()  # its core is done with it: asked again, and the notice closes
    assert len([e for e in s.journal() if e['conversation'] == '100:2']) == 2 and 'expired' not in s.told()


# The notice of an expiry belongs to the conversation, not to the session that was open then.

def renew(s, number, old=1):
    """The conversation goes on in a new session, with new turns."""
    store = core_store(s.profile)
    with closing(sqlite3.connect(store)) as con:
        docs = {(kind, rid): json.loads(body) for kind, rid, body in con.execute('SELECT kind, id, body FROM docs')}
        before, after = f'100:2~{old}', f'100:2~{number}'
        session = docs['session', before]
        fresh = json.loads(json.dumps(session).replace(before, after))
        turns = [json.loads(json.dumps(doc).replace(before, after)) for (kind, _), doc in docs.items()
                 if kind == 'turn' and doc.get('session') == before]
        session['state'] = dict(state='archived')
    for turn in turns:
        turn['id'] = f"t-f{int(turn['id'][3:], 16) if turn['id'][3:].isalnum() else 0:010d}"[:13]
    put_docs(store, ('session', session), ('session', fresh), *(('turn', t) for t in turns))


def test_the_notice_of_an_expiry_closes_when_the_conversation_goes_on_in_another_session(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    [other] = s.night()
    assert set(s.told()) == {'expired'}
    renew(s, 2)
    harvest.ingest(s.profile, other, 'nothing new', now=s.at)
    [renewed] = s.night()
    assert harvest.pending_requests(s.profile)[renewed][0] == 'core:corecodex:100:2~2'
    assert 'expired' not in s.told()  # asked again
    harvest.ingest(s.profile, renewed, 'nothing new', now=s.at)
    s.night()
    assert s.told() == {}  # and answered


def test_the_notice_of_an_expiry_closes_when_the_profile_no_longer_names_the_conversation(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    [other] = s.night()
    assert set(s.told()) == {'expired'}
    path = Path(json.loads(Path(s.cfg).read_text())['profile'])
    value = json.loads(path.read_text())
    for source in value['inventory']:
        source['entries'] = [e for e in source.get('entries', []) if e.get('conversation') != '100:2']
    path.write_text(json.dumps(value))
    s.night()
    assert 'expired' not in s.told()


# Smaller ones.

def test_every_sleep_of_a_day_keeps_its_section(nights):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    s.at -= 3 * HOUR  # all within one UTC day
    s.night()
    [day] = harvest.state_paths(s.profile)[3].iterdir()
    harvest.plan(s.profile, now=s.at)  # nor does a plan by hand take them away
    text = (day / 'report.md').read_text()
    assert text.count('## Sleep ') == 2 and f'request {rid[:8]}: invalid' in text
    assert text.count('## Questionnaire') == 1


@pytest.mark.parametrize('field', ['kind', 'destination'])
@pytest.mark.parametrize('value', [['practice'], {'a': 1}, 3, None])
def test_a_kind_or_destination_of_another_type_is_an_invalid_answer(field, value):
    item = dict(dict(kind='practice', destination='dmk', text='x'), **{field: value})
    with pytest.raises(ValueError, match='kind or destination'):
        harvest.parse_answer(f"<harvest>{json.dumps(dict(items=[item]))}</harvest>")


def test_a_question_whose_admission_was_refused_gets_its_full_wait_once_it_reaches_the_core(nights):
    s = nights
    s.control(engine='old')
    s.night()
    [rid] = s.pending()
    s.control()
    assert s.night() == {rid} and len(s.journal()) == 1
    assert 'unanswered' not in s.pending()[rid][1] and s.told() == {}  # asked tonight, for the first time
    s.night()
    assert rid in s.pending()
    [(summary, _)] = s.told()['waiting']  # a reason that returns is told again
    assert 'not been answered' in summary
    s.night()
    assert rid not in s.pending()


def test_an_admission_refused_every_time_still_leaves_its_place(nights):
    s = nights
    s.control(engine='old')
    s.night()
    [rid] = s.pending()
    s.night()
    assert rid in s.pending()
    s.control()
    [other] = s.night()
    assert rid not in s.pending() and s.destination(other) != s.destination(rid)
    assert 'admission was refused' in s.told()['expired'][0][0]


def test_a_closed_incident_is_never_reopened_a_reason_that_returns_is_a_new_one(nights):
    from provider_status import Alerts, tell_harvest
    alerts = Alerts(nights.inbox)
    one = dict(state='waiting', request='12345678-1234-5678-9abc-123456789abc', since='2026-12-20T00:00:00Z',
               count=1, cause='held')
    for notices in ([one], [one], [], [one], [dict(one, count=2)], []):
        tell_harvest(alerts, 'a harvest', notices)
        assert sum(r['state'] == 'open' for r in alerts.status()['alerts']) == len(notices)
    assert [r['state'] for r in alerts.status()['alerts']] == ['resolved', 'resolved']


@pytest.mark.parametrize('raw', ['{broken', '[]', '{}', '{"request_id": "x", "items": 3}'])
def test_an_answer_file_that_cannot_be_read_is_told_and_stops_nothing(nights, raw, capsys):
    s = nights
    [rid] = s.night()
    s.answer(rid, ONE_PRACTICE.format('the practice'))
    s.night()
    broken = '12345678-1234-5678-9abc-123456789abc'
    folder = harvest.state_paths(s.profile)[2]
    (folder / f'{broken}.json').write_text(raw)
    (folder / 'a private name.json').write_text(raw)
    s.night()
    assert s.current_wake()['state'] == 'done'
    [(summary, action)] = s.told()['damaged']
    assert broken[:8] in summary and 'private name' not in json.dumps(s.told())
    assert 'a private name.json' in s.report()
    profile = json.loads(Path(s.cfg).read_text())['profile']
    capsys.readouterr()
    assert harvest.main(['consolidate', '--profile', profile, '--apply', '--sueno-config', s.cfg]) == 0
    assert len(s.rows()) == 1 and (folder / f'{broken}.json').read_text() == raw  # the others are applied
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e['request_id'] for e in lines if e['action'] == 'hold'] == [broken, 'a private name']


# A source that stays unreadable holds every sleep, so the watcher itself tells it.

@pytest.fixture
def watched(nights, monkeypatch):
    from provider_status import Alerts
    s = nights
    s.store = core_store(s.profile)
    s.break_store = lambda: s.store.with_name(s.store.name + '-wal').touch()
    s.mend_store = lambda: s.store.with_name(s.store.name + '-wal').unlink()

    def check(minutes=5):
        s.at += dt.timedelta(minutes=minutes)
        monkeypatch.setenv('SUENO_NOW', s.at.isoformat())
        return s.wake()
    s.check = check
    s.incidents = lambda: [row['state'] for row in Alerts(s.inbox).status()['alerts']]
    return s


HELD = 'hold: a source is unreadable, so silence is unknown'


def test_a_source_that_stays_unreadable_is_told_once_and_closes_when_it_is_read(watched):
    s = watched
    s.break_store()
    assert s.check() == HELD and s.told() == {}
    assert s.check(55) == HELD and s.told() == {}
    assert s.check(5) == HELD
    since = (s.at - HOUR).strftime('%Y-%m-%dT%H:%M:%SZ')
    [(summary, action)] = s.told()['unread']
    assert f'core:daimon-corecodex since {since} (IncompleteWalPair)' in summary
    assert str(s.tmp) not in summary + action
    with s.inbox.connect() as con:
        [row] = [tuple(r) for r in con.execute('SELECT * FROM operational_alerts')]
    assert s.check() == HELD and s.starts == []
    with s.inbox.connect() as con:  # said once: a check that changes nothing does not touch the outbox
        assert [tuple(r) for r in con.execute('SELECT * FROM operational_alerts')] == [row]
    s.mend_store()
    assert s.check() == 'woke (silence)' and s.told() == {} and s.incidents() == ['resolved']


def test_a_short_lock_tells_nothing_and_starts_the_hour_again(watched):
    s = watched
    human_turn(s.gateway, s.at)
    for _ in range(3):
        s.break_store()
        assert s.check(5) == HELD and s.check(50) == HELD
        s.mend_store()
        assert s.check(1) != HELD
        human_turn(s.gateway, s.at)
    assert s.incidents() == []


def test_an_unreadable_source_that_holds_a_sleep_in_progress_is_told(watched):
    s = watched
    assert s.check() == 'woke (silence)'
    s.break_store()
    for _ in range(13):
        assert s.check() == 'sleep in progress'
        s.sh('night')
    assert s.current_wake()['state'] == 'sleeping' and s.journal() == [] and 'unread' in s.told()
    s.mend_store()
    s.check()
    s.sh('night')
    assert len(s.journal()) == 1 and 'unread' not in s.told()


def test_under_stop_it_is_told_too_and_the_harvest_never_closes_it(watched):
    s = watched
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    s.break_store()
    s.check()
    assert s.check(60).startswith('hold: STOP') and 'unread' in s.told()
    harvest.tell(s.profile, str(s.worker))
    assert 'unread' in s.told()


def test_every_unreadable_source_is_named_and_one_taken_out_of_the_list_closes(watched):
    s = watched
    watch = json.loads(Path(s.cfg).read_text())['watch']
    odd = s.tmp / 'a private name' / 'entry.json'
    odd.parent.mkdir()
    odd.write_text('[]')
    s.configure(watch=dict(watch, entries=[*watch['entries'], str(odd), str(s.tmp / 'gone' / 'entry.json')]))
    s.gateway.rename(s.tmp / 'away')
    s.check()
    s.check(60)
    said = [summary for summary, _ in s.told()['unread']]
    assert len(said) == 3 and 'private' not in json.dumps(said)
    for name, error in (('watch.entries:2', 'AttributeError'), ('core:gone', 'FileNotFoundError'),
                        ('gateway', 'SQLITE_CANTOPEN')):
        assert any(f'read {name} since' in line and f'({error})' in line for line in said), (name, said)
    (s.tmp / 'away').rename(s.gateway)
    s.configure(watch=watch)
    assert s.check() == 'woke (silence)' and s.told() == {}


def test_what_could_not_be_told_is_said_and_tried_again(watched, monkeypatch, capsys):
    s = watched
    s.break_store()
    s.check()
    s.configure(alerts_worker_profile=str(s.tmp / 'absent.json'))
    capsys.readouterr()
    assert s.check(60) == HELD
    assert 'could not be told (FileNotFoundError' in json.loads(capsys.readouterr().out)['notices']
    s.configure(alerts_worker_profile=str(s.worker))
    import provider_status
    real = provider_status.tell_worker

    def cut(*args):
        real(*args)
        raise Crash
    monkeypatch.setattr(provider_status, 'tell_worker', cut)
    with pytest.raises(Crash):  # cut after the outbox was written and before it was noted
        s.check()
    monkeypatch.setattr(provider_status, 'tell_worker', real)
    s.mend_store()
    assert s.check() == 'woke (silence)' and s.incidents() == ['resolved']


# That sleeps stopped happening is what no sleep can tell.

DAY = 24 * HOUR


def no_sleep_yet(s):
    """A person's turn that never has silence enough after it, from here on."""
    first = s.at
    human_turn(s.gateway, first)
    return first


def set_lookback(s, days):
    Path(json.loads(Path(s.cfg).read_text())['profile']).write_text(
        json.dumps(dict(s.profile, budget=dict(s.profile['budget'], initial_lookback_days=days))))


def keep_awake(s, days):
    for _ in range(int(days * 12)):
        assert s.check(120).startswith(('awake', 'hold', 'sleep'))
        human_turn(s.gateway, s.at)


def end_sleep(s, outcome):
    """One wake, ended as the pipeline ends it."""
    assert s.check(180) == 'woke (silence)'
    path = Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active'])
    path.write_text(json.dumps(dict(json.loads(path.read_text()), state=outcome, ended_at=s.at.isoformat())))
    assert s.check() == 'sleep ended'


def test_turns_with_no_sleep_after_them_are_told_at_three_days_and_a_sleep_that_ends_closes_it(watched):
    s = watched
    end_sleep(s, 'done')
    s.at += HOUR
    first = no_sleep_yet(s)
    keep_awake(s, 2.9)
    assert 'no_sleep' not in s.told()
    keep_awake(s, 0.2)
    [(summary, _)] = s.told()['no_sleep']
    assert first.strftime('%Y-%m-%dT%H:%M:%SZ') in summary
    for outcome in ('interrupted', 'stopped'):  # it did not do its work: nothing was learned
        end_sleep(s, outcome)
        s.check()
        assert [summary] == [said for said, _ in s.told()['no_sleep']]
        human_turn(s.gateway, s.at)
    end_sleep(s, 'done')
    s.check()
    assert s.told() == {} and s.incidents() == ['resolved']


def test_a_silent_being_is_told_nothing_however_long_no_sleep_happens(watched):
    s = watched
    end_sleep(s, 'done')
    for _ in range(40):
        s.check(24 * 60)
    assert s.incidents() == []


def test_a_turn_that_no_sleep_followed_is_told_and_slept_however_old_it_is(watched):
    s = watched
    end_sleep(s, 'done')
    s.at += HOUR
    no_sleep_yet(s)
    s.at += 40 * DAY  # nothing ran
    assert s.check() == 'woke (silence)' and 'no_sleep' in s.told()


def test_under_stop_it_is_told_only_when_the_turn_is_about_to_leave_the_lookback(watched):
    s = watched
    end_sleep(s, 'done')
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    profile = json.loads(Path(s.cfg).read_text())['profile']
    set_lookback(s, 30)
    s.at += HOUR
    no_sleep_yet(s)
    s.check(4 * 24 * 60)
    assert s.told() == {}
    s.check(18 * 24 * 60)
    assert s.told() == {}
    s.check(24 * 60)
    assert 'no_sleep' in s.told()


def test_before_its_first_sleep_the_oldest_turn_seen_counts(watched):
    """One that has just moved, and whose person never leaves silence enough."""
    s = watched
    with closing(sqlite3.connect(s.gateway)) as con:
        con.execute('DELETE FROM incoming_updates')
        con.commit()
    human_turn(s.gateway, s.at)
    assert s.check().startswith('awake')  # no sleep starts
    keep_awake(s, 2.9)
    assert s.told() == {}
    keep_awake(s, 0.2)
    assert 'no_sleep' in s.told()


def test_before_its_first_sleep_and_under_stop_no_turn_leaves_in_silence(watched):
    s = watched
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    set_lookback(s, 30)
    s.check()
    s.at += HOUR
    human_turn(s.gateway, s.at)
    for day in range(24):
        assert s.told() == {}, day
        s.check(24 * 60)
        if day >= 22:
            break
    assert 'no_sleep' in s.told()


def test_the_turn_that_the_first_sleep_was_for_waits_too_when_that_sleep_does_not_end(watched):
    s = watched
    end_sleep(s, 'interrupted')
    s.check(60 * 60)
    assert s.told() == {}
    s.check(24 * 60)
    assert 'no_sleep' in s.told()


def test_a_turn_from_before_the_first_check_does_not_leave_in_silence_under_stop(watched):
    s = watched
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    set_lookback(s, 30)
    human_turn(s.gateway, s.at)
    s.check(5)
    s.check(22 * 24 * 60)
    assert s.told() == {}
    s.check(24 * 60)
    assert 'no_sleep' in s.told()


def test_an_old_turn_is_told_at_the_first_check_and_closes_with_the_first_sleep_that_ends(watched):
    """As in each move: nobody here knows who learned from it."""
    s = watched
    set_lookback(s, 30)
    s.at += 8 * DAY
    s.check()
    assert 'no_sleep' in s.told()
    path = Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active'])
    path.write_text(json.dumps(dict(json.loads(path.read_text()), state='done', ended_at=s.at.isoformat())))
    assert s.check() == 'sleep ended' and s.told() == {} and s.incidents() == ['resolved']


@pytest.mark.parametrize('age', [dt.timedelta(minutes=5), 14 * DAY + HOUR / 60, 14 * DAY + 12 * HOUR + HOUR / 30, 22 * DAY])
def test_a_turn_once_seen_is_never_lost_and_is_told_once_at_its_real_age(watched, monkeypatch, age):
    """SabioAstra's R3 case, with a clock that does not stand still while a check reads."""
    s = watched
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    set_lookback(s, 30)
    with closing(sqlite3.connect(s.gateway)) as con:
        con.execute('DELETE FROM incoming_updates')
        con.commit()
    human_turn(s.gateway, s.at)
    first, clock = s.at, [s.at + age]

    def now():
        clock[0] += dt.timedelta(milliseconds=7)
        return clock[0]
    monkeypatch.setattr(sueno_watch, 'now', now)
    while clock[0] - first < 40 * DAY:
        s.wake()
        assert s.incidents() == ([] if clock[0] - first < 23 * DAY else ['open']), clock[0] - first
        clock[0] += dt.timedelta(hours=5, minutes=57)


@pytest.mark.parametrize('slept', [False, True])
@pytest.mark.parametrize('stop', [False, True])
def test_a_turn_that_was_seen_is_told_in_time_whatever_other_source_cannot_be_read(watched, slept, stop):
    """SabioAstra's R4 case: all are needed to say that nobody writes, and not to say that somebody waits."""
    s = watched
    if slept:
        end_sleep(s, 'done')
    else:
        with closing(sqlite3.connect(s.gateway)) as con:
            con.execute('DELETE FROM incoming_updates')
            con.commit()
    s.outbox.mkdir(exist_ok=True)
    set_lookback(s, 30)
    s.at += HOUR
    first = no_sleep_yet(s)
    if stop:
        (s.outbox / 'STOP').touch()
        s.check(5)
    else:
        assert s.check(5).startswith('awake')
        keep_awake(s, 2.8)
    s.at = first + (23 if stop else 3) * DAY - HOUR / 4
    if not stop:
        human_turn(s.gateway, s.at)
    s.check(5)
    assert s.told() == {}
    away = s.gateway.with_name('away')
    for turn in range(26):  # two sources, one or the other: neither fails for an hour, and one has the very turn
        if turn % 2:
            s.break_store()
        else:
            s.gateway.rename(away)
        assert s.check(5).startswith('hold')
        s.mend_store() if turn % 2 else away.rename(s.gateway)
        assert list(s.told()) == ([] if s.at - first < (23 if stop else 3) * DAY else ['no_sleep']), s.at - first
    assert s.incidents() == ['open']


@pytest.mark.parametrize('unreadable', [False, True])
def test_what_was_told_of_one_turn_is_not_passed_on_to_a_later_one(watched, unreadable):
    s = watched
    end_sleep(s, 'done')
    set_lookback(s, 30)
    s.at += HOUR
    no_sleep_yet(s)
    keep_awake(s, 3.1)
    assert s.incidents() == ['open']
    assert s.check(180) == 'woke (silence)'
    path = Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active'])
    path.write_text(json.dumps(dict(json.loads(path.read_text()), state='done', ended_at=s.at.isoformat())))
    human_turn(s.gateway, s.at + HOUR / 30)
    if unreadable:
        s.break_store()
        s.check()
        assert s.incidents() == ['resolved']  # that a sleep ended after it is known, whatever cannot be read
        s.mend_store()
    s.check()
    assert s.told() == {} and s.incidents() == ['resolved']
    keep_awake(s, 3.2)
    assert s.incidents() == ['resolved', 'open']


def test_a_sleep_that_ended_in_time_is_known_before_anything_is_told(watched):
    s = watched
    end_sleep(s, 'done')
    s.at += HOUR
    first = no_sleep_yet(s)
    keep_awake(s, 2.8)
    assert s.check(180) == 'woke (silence)'
    path = Path(json.loads((s.tmp / 'watch' / 'watch.json').read_text())['active'])
    path.write_text(json.dumps(dict(json.loads(path.read_text()), state='done', ended_at=(first + 3 * DAY - HOUR / 20).isoformat())))
    s.at = first + 3 * DAY - HOUR / 15
    assert s.check() == 'sleep ended' and s.incidents() == []


def test_stop_neither_closes_nor_repeats_what_was_told(watched):
    s = watched
    end_sleep(s, 'done')
    set_lookback(s, 30)
    s.at += HOUR
    no_sleep_yet(s)
    keep_awake(s, 3.1)
    assert s.incidents() == ['open']
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    s.check()
    assert s.incidents() == ['open']
    (s.outbox / 'STOP').unlink()
    s.check(1)
    assert s.incidents() == ['open']


def test_a_short_lookback_is_told_before_its_turns_leave_it(watched):
    s = watched
    end_sleep(s, 'done')
    set_lookback(s, 3)  # its own notice is half of it
    s.at += HOUR
    no_sleep_yet(s)
    keep_awake(s, 1.4)
    assert s.told() == {}
    keep_awake(s, 0.2)
    assert 'no_sleep' in s.told()


def test_with_a_profile_that_cannot_be_read_it_is_told_at_three_days(watched):
    s = watched
    end_sleep(s, 'done')
    s.outbox.mkdir(exist_ok=True)
    (s.outbox / 'STOP').touch()
    Path(json.loads(Path(s.cfg).read_text())['profile']).write_text('{')
    s.at += HOUR
    no_sleep_yet(s)
    s.check(2 * 24 * 60)
    assert s.told() == {}
    s.check(25 * 60)
    assert 'no_sleep' in s.told()


def test_what_was_told_of_no_sleep_stays_while_a_source_cannot_be_read(watched):
    s = watched
    end_sleep(s, 'done')
    s.at += HOUR
    no_sleep_yet(s)
    keep_awake(s, 3.1)
    s.break_store()
    s.check()
    s.check(60)
    assert set(s.told()) == {'unread', 'no_sleep'}
    s.mend_store()
    s.check(1)
    assert set(s.told()) == {'no_sleep'} and sorted(s.incidents()) == ['open', 'resolved']


def test_a_dry_check_tells_nothing_of_an_unreadable_source(watched):
    s = watched
    s.break_store()
    s.at += 2 * HOUR
    for _ in range(2):
        sueno_watch.check(sueno_watch.load(s.cfg), dry_run=True)
    assert not (s.tmp / 'watch').exists() and s.incidents() == []


def test_the_watcher_tells_from_its_installed_order(watched):
    """`python -I` drops the script's directory; the writer is imported all the same."""
    s = watched
    s.break_store()
    for hours in (0, 1):
        ran = subprocess.run([sys.executable, '-B', '-I', str(SCRIPTS / 'sueno_watch.py'), 'check', '--config', s.cfg],
                             capture_output=True, text=True, env=dict(os.environ, SUENO_NOW=(s.at + hours * HOUR).isoformat()))
        assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)['notices'] == '1 open' and 'unread' in s.told()


# Two answers about the same turns, and one that an earlier reader refused.

SKILL = dict(kind='project', destination='skill_change', target='relay-care',
             text='Say how the relay is restarted after a deploy.')


def harvest_block(*items):
    return f"<harvest>{json.dumps(dict(items=list(items)))}</harvest>"


def lesson(text):
    return dict(kind='lesson', destination='dmk', text=text, why_durable='it holds with any person')


def proposals(s):
    return [p for p in Path(s.profile['routing']['skills']['outbox']).rglob('*') if p.is_file()]


def renewed_after(s):
    """(the expired question of a conversation, the one that took its place): its core never answered the first."""
    rid = expired_first(s)
    put_docs(core_store(s.profile), queued(rid, 'uncertain'))
    answer_others(s, rid)
    [renewed] = s.night()
    assert s.destination(renewed) == s.destination(rid) == '100:2'
    return rid, renewed


def apply(s):
    return harvest.consolidate(s.profile, apply=True, now=s.at, in_sleep=True)


def saved(s):
    return {p.stem: json.loads(p.read_text()) for p in harvest.state_paths(s.profile)[2].glob('*.json')}


def take(s, request, *items):
    return harvest.ingest(s.profile, request, harvest_block(*items), now=s.at)


ASK = 'Ask the person who lived it before rewriting their story.'


@pytest.mark.parametrize('first', ['the late one', 'the renewal'])
def test_of_two_answers_about_the_same_turns_only_the_one_accepted_first_writes(nights, first):
    s = nights
    rid, renewed = renewed_after(s)
    one, two = (rid, renewed) if first == 'the late one' else (renewed, rid)
    take(s, one, lesson(ASK), SKILL)
    take(s, two, lesson(ASK), SKILL, lesson('A quiet instrument teaches more in a short session than a loud one all afternoon.'))
    for _ in range(3):  # both were waiting, and again changes nothing
        apply(s)
        assert len(s.rows()) == 1 and len(proposals(s)) == 1
    kept = saved(s)
    assert 'second_to' not in kept[one] and kept[two]['second_to'] == one and len(kept[two]['items']) == 3
    assert kept[two]['consolidated'] == [] and kept[one]['consolidated'] == [0, 1]
    # One line, with how many there are; it does not end with the days of a possible duplicate.
    s.at += dt.timedelta(days=harvest.POSSIBLE_DUPLICATE_HOLD_DAYS + 1)
    assert harvest.held_duplicates(s.profile, now=s.at) == []
    [(_, line)] = harvest.not_applied(s.profile, {}, '')
    assert line.startswith('second answer: 3 item(s) of ' + two) and line.endswith('#1, #2, #3')
    with pytest.raises(harvest.UnknownDuplicate):  # it is carried by hand, never from here
        harvest.consolidate(s.profile, apply=True, now=s.at, in_sleep=True, decisions={f'{two}#3': 'write'})
    harvest.consolidate(s.profile, apply=True, now=s.at, in_sleep=True, decisions={f'{two}#{n}': 'drop' for n in (1, 2, 3)})
    assert len(s.rows()) == 1 and len(proposals(s)) == 1 and saved(s)[two]['consolidated'] == [0, 1, 2]
    assert harvest.not_applied(s.profile, {}, '') == []


@pytest.mark.parametrize('first', ['the late one', 'the renewal'])
@pytest.mark.parametrize('item, said', [(dict(lesson(ASK), corrects='The earlier advice about who should be asked.'), 1),
                                        (SKILL, 0)])
def test_a_cut_between_the_write_and_its_note_leaves_one_write_of_the_first(nights, monkeypatch, first, item, said):
    s = nights
    rid, renewed = renewed_after(s)
    one, two = (rid, renewed) if first == 'the late one' else (renewed, rid)
    take(s, one, item)
    real = harvest.checkpoint

    def cut(path, value):
        if value.get('consolidated'):
            raise KeyboardInterrupt
        return real(path, value)
    with monkeypatch.context() as power:
        power.setattr(harvest, 'checkpoint', cut)
        with pytest.raises(KeyboardInterrupt):
            apply(s)
    assert (len(s.rows()), len(proposals(s))) == (said, 1 - said)  # written, and nobody noted it
    take(s, two, item)
    for _ in range(2):
        apply(s)
        assert (len(s.rows()), len(proposals(s))) == (said, 1 - said)
    assert saved(s)[one]['consolidated'] == [0] and saved(s)[two]['consolidated'] == []


def test_what_the_second_says_is_never_compared_with_the_first(nights):
    s = nights
    rid, renewed = renewed_after(s)
    declared = dict(lesson(ASK), corrects='The earlier advice about who should be asked.')
    take(s, renewed, dict(lesson(ASK), kind='first_idea'), declared)  # the first goes to a project note, for it has no context
    take(s, rid, lesson(ASK), dict(declared, why_durable='It applies across every project.'))
    apply(s)
    assert len(s.rows()) == 1 and saved(s)[rid]['consolidated'] == []
    assert len([e for e in apply(s) if e['action'] == 'hold' and 'were answered before' in e['reason']]) == 2


@pytest.mark.parametrize('how', ['broken', 'not read once', 'not listed once'])
@pytest.mark.parametrize('by', ['the sleep', 'hand'])
def test_an_answer_accepted_while_the_first_could_not_be_read_writes_nothing(nights, monkeypatch, how, by):
    s = nights
    rid, renewed = renewed_after(s)
    both = [dict(lesson(ASK), corrects='The earlier advice about who should be asked.'), SKILL]
    take(s, renewed, *both)
    apply(s)
    file = harvest.state_paths(s.profile)[2] / f'{renewed}.json'
    whole, read, listed = file.read_bytes(), Path.read_text, os.listdir
    failing = [True]

    def fails(path, *args, **kw):
        if path == file and failing:
            failing.clear()
            raise OSError(5, 'Input/output error')
        return read(path, *args, **kw)

    def not_listed(path='.'):
        if Path(path) == file.parent and failing:
            failing.clear()
            raise OSError(5, 'Input/output error')
        return listed(path)

    def accept():
        if by == 'hand':
            take(s, rid, *both)
        else:
            s.answer(rid, harvest_block(*both))
            s.night()
    with monkeypatch.context() as disk:
        if how == 'broken':
            file.write_text('{broken')
        elif how == 'not read once':
            disk.setattr(Path, 'read_text', fails)
        else:
            disk.setattr(os, 'listdir', not_listed)
        try:
            accept()
        except OSError:  # by hand, a folder that cannot be listed accepts nothing
            assert how == 'not listed once' and rid not in saved(s)
        if how == 'broken':
            [held] = [e for e in apply(s) if e['request_id'] == rid and e['item'] == 0]
            assert 'not known whether its turns were answered before' in held['reason']
    file.write_bytes(whole)
    for _ in range(2):
        if by == 'the sleep':
            s.night()
        elif rid not in saved(s):
            accept()
        apply(s)
        assert len(s.rows()) == 1 and len(proposals(s)) == 1
    assert saved(s)[rid]['consolidated'] == [] and len(saved(s)[rid]['items']) == 2


def test_an_answer_about_other_turns_is_written_once_what_could_not_be_read_is(nights):
    s = nights
    rid, renewed = renewed_after(s)
    other = harvest.state_paths(s.profile)[2] / '12345678-1234-5678-9abc-123456789abc.json'
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text('{broken')
    take(s, renewed, lesson(ASK))
    apply(s)
    assert s.rows() == [] and saved_broken(s, other)[renewed]['unread_before'] == [other.stem]
    [(_, line)] = harvest.not_applied(s.profile, {}, '')
    assert 'once that file is repaired, it is written by itself' in line and '--drop' not in line
    other.write_text(json.dumps(dict(request_id=other.stem, session_id='core:elsewhere:100:9~1', destination='100:9', items=[],
                                     through_turn=5, through_at=s.at.isoformat(), answered_at=s.at.isoformat())))
    apply(s)
    assert len(s.rows()) == 1


def saved_broken(s, broken):
    return {p.stem: json.loads(p.read_text()) for p in broken.parent.glob('*.json') if p != broken}


def test_a_clock_that_goes_back_does_not_change_which_is_the_first(nights):
    s = nights
    rid, renewed = renewed_after(s)
    take(s, renewed, lesson(ASK))
    s.at -= HOUR
    take(s, rid, lesson(ASK), SKILL)
    s.at += HOUR
    apply(s)
    assert len(s.rows()) == 1 and not proposals(s) and saved(s)[rid]['second_to'] == renewed


def test_an_answer_that_an_earlier_reader_refused_is_read_once_more(nights, monkeypatch):
    s = nights
    [rid] = s.night()
    s.answer(rid, harvest_block(lesson('Ask the person who lived it before rewriting their story.'),
                                dict(SKILL, kind='skill_change')))

    def refuses(raw):
        raise ValueError('harvest item has an unsupported kind or destination')
    with monkeypatch.context() as earlier:
        earlier.setattr(harvest, 'parse_answer', refuses)
        earlier.setattr(harvest, 'ANSWER_READER', 1)
        s.night()
    assert rid not in s.pending() and not (harvest.state_paths(s.profile)[2] / f'{rid}.json').exists()
    s.night()
    assert f'request {rid[:8]}: collected late, 2 item(s)' in s.report()
    apply(s)
    assert len(s.rows()) == 1 and len(proposals(s)) == 1


def test_an_answer_that_this_reader_refuses_is_not_read_again(nights, monkeypatch):
    s = nights
    [rid] = s.night()
    s.answer(rid, 'no block at all')
    s.night()
    path = harvest.state_paths(s.profile)[1]
    state = harvest.load_cursors(path)
    for entry in state['sessions'].values():
        for old in entry.get('expired_requests', []):
            old['unanswered'].pop('reader')  # as the version before kept it
    harvest.checkpoint(path, state)
    asked, read = [], harvest.collect_answer
    monkeypatch.setattr(harvest, 'collect_answer', lambda profile, request, **how: asked.append(request) or read(
        profile, request, **how))
    s.night()
    s.night()
    assert asked.count(rid) == 1
