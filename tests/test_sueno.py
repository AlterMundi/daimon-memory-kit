"""Sueño (scripts/sueno_watch.py, scripts/harvest_sueno.py) through the installed service order.

The core, the Gateway store and the engine-flag CLI are synthetic; the planner, the ingest and
the writer are the real ones (session_harvest, memoryctl in a disposable pool). A crash is a
BaseException raised at one point, as if the process had died there."""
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
    harvest_rows, make_profile, profile, put_docs, real_pool, save_profile)

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
HUMAN = 4242
HOUR = dt.timedelta(hours=1)

FLAG_STUB = r'''#!{python}
import json, sqlite3, sys, time
from pathlib import Path
here = Path(__file__).parent
control = json.loads((here / 'flag-control.json').read_text())
store, cmd, *rest = sys.argv[1:]
with open(here / 'flag-calls.jsonl', 'a') as calls:
    calls.write(json.dumps([cmd] + rest) + '\n')
journal = here / 'flag-journal.json'
entries = json.loads(journal.read_text()) if journal.exists() else []

def side(act):
    if act == 'stop':
        Path(control['outbox']).mkdir(parents=True, exist_ok=True)
        (Path(control['outbox']) / 'STOP').write_text('{{"reason": "placed by hand"}}')
    elif act == 'human':
        with sqlite3.connect(control['gateway']) as con:
            con.execute('INSERT INTO incoming_updates VALUES (?,?,?,?)', (999, control['human_at'], 'done',
                        json.dumps(dict(message=dict(message_thread_id=1, **{{'from': dict(id={human}, is_bot=False)}})))))

if cmd == 'owner':
    side(control.get('on_owner'))
    print(json.dumps(dict(conversation=rest[0], engine=control.get('engine', 'new'))))
elif cmd == 'journal':
    print(json.dumps([e for e in entries if e['conversation'] == rest[0]]))
elif cmd == 'admit':
    mode = control.get('admit', 'journaled')
    if mode == 'timeout-before':
        time.sleep(30)
    if mode == 'refused':
        print(json.dumps(dict(admission='direct', owner='new')))
        sys.exit(0)
    entries.append(dict(seq=len(entries) + 1, conversation=rest[0], dedup=rest[4], payload=json.loads(rest[5])))
    journal.write_text(json.dumps(entries))
    if mode == 'timeout-after':
        time.sleep(30)
    print(json.dumps(dict(admission='journaled', owner='new')))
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
            dict(message={'message_thread_id': 1, 'from': dict(id=HUMAN, is_bot=False)}))))
        con.commit()


@pytest.fixture
def sueno(core_profile, tmp_path, monkeypatch):
    return build(core_profile, tmp_path, monkeypatch)


def build(core_profile, tmp_path, monkeypatch):
    monkeypatch.setenv('SUENO_NOW', NOW.isoformat())
    core_profile['budget']['max_sessions_per_night'] = 1
    db, memoryctl, run = real_pool(tmp_path)
    core_profile['routing']['dmk']['memoryctl'] = memoryctl
    monkeypatch.setattr(harvest_sueno, 'RUNNER', run, raising=False)
    gateway = make_gateway(tmp_path / 'gateway.sqlite')
    human_turn(gateway, NOW - 3 * HOUR)  # the silence began three hours ago
    stub_dir = tmp_path / 'flagcli'
    stub_dir.mkdir()
    stub = stub_dir / 'daimon-engine-flag'
    stub.write_text(FLAG_STUB.format(python=sys.executable, human=HUMAN))
    stub.chmod(0o755)
    outbox = tmp_path / 'outbox'
    states = tmp_path / 'state'
    cfg = dict(runtime=str(SCRIPTS), profile=save_profile(core_profile, tmp_path), gateway_db=str(gateway),
               flag_store=str(flag_path(tmp_path)), flag_cli=str(stub), outbox=str(outbox), carry_hours=6,
               max_requests_per_sleep=1, flag_timeout_seconds=2,
               watch=dict(human_id=HUMAN, silence_hours=2.5, canary_once=True, state_dir=str(tmp_path / 'watch'),
                          entries=[str(states / 'daimon-corecodex' / 'entry.json'),
                                   str(states / 'daimon-coreclaude' / 'entry.json')],
                          pipeline_unit='dmk-harvest-sueno.service'))
    config = tmp_path / 'sueno.json'
    config.write_text(json.dumps(cfg))
    starts = []
    monkeypatch.setattr(sueno_watch, 'start_pipeline',
                        lambda cfg, dry_run, what, wake: (starts.append(what), sueno_watch.report(what))[1])

    def control(**values):
        (stub_dir / 'flag-control.json').write_text(json.dumps(dict(
            outbox=str(outbox), gateway=str(gateway), human_at=(NOW - dt.timedelta(minutes=1)).isoformat(),
            **values)))
    control()

    def calls(cmd='admit'):
        path = stub_dir / 'flag-calls.jsonl'
        made = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [c for c in made if c[0] == cmd]

    def sh(action, *extra):
        monkeypatch.setattr(sys, 'argv', ['harvest_sueno.py', action, '--config', str(config), *extra])
        assert harvest_sueno.main() in (0, None)

    def service():  # the installed unit: collect, then night
        sh('collect')
        sh('night')

    def wake():
        return sueno_watch.check(sueno_watch.load(str(config)), dry_run=False)

    def the_item():
        [item] = [json.loads(p.read_text()) for p in sorted(outbox.glob('*.json'))]
        return item

    def current_wake():
        state = json.loads((tmp_path / 'watch' / 'watch.json').read_text())
        return json.loads(Path(state['active']).read_text()) if state.get('active') else None

    def answer(text='the practice', raw=None):
        rid = the_item()['request_id']
        put_docs(core_store(core_profile), harvest_original(rid),
                 *answering_turn(f'o-{rid[:12]}', raw if raw is not None else ONE_PRACTICE.format(text)))

    return SimpleNamespace(cfg=str(config), profile=core_profile, db=db, tmp=tmp_path, outbox=outbox,
                           gateway=gateway, control=control, calls=calls, sh=sh, service=service, wake=wake,
                           the_item=the_item, current_wake=current_wake, answer=answer, starts=starts,
                           stop=outbox / 'STOP', rows=lambda: harvest_rows(db))


def next_sleep(s, monkeypatch):
    """The human reviewed a stop, cleared the canary by hand, and a new silence period began."""
    assert s.wake() == 'sleep ended'
    path = s.tmp / 'watch' / 'watch.json'
    state = json.loads(path.read_text())
    state.pop('canary_woken')
    path.write_text(json.dumps(state))
    human_turn(s.gateway, NOW)
    monkeypatch.setenv('SUENO_NOW', (NOW + 3 * HOUR).isoformat())
    assert s.wake() == 'woke (silence)'


def journaled_with_answer(s, raw=None):
    assert s.wake() == 'woke (silence)'
    s.service()
    assert s.the_item()['phase'] == 'journaled'
    s.answer(raw=raw)


def last_report(capsys):
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('{')]
    return json.loads(lines[-1])


# Blocker 1: the installed order (collect, then night) never closes the sleep before the apply.

def test_the_service_order_keeps_the_sleep_open_until_the_apply_is_read_back(sueno, capsys):
    s = sueno
    journaled_with_answer(s)
    s.service()  # collect accepts; night sees an answer waiting for review
    assert s.the_item()['phase'] == 'ingested'
    assert last_report(capsys)['state'] == 'waiting'
    assert s.current_wake()['state'] == 'sleeping' and s.rows() == []
    assert s.wake() == 'sleep in progress'
    s.service()  # more polls change nothing
    assert s.current_wake()['state'] == 'sleeping'
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1
    item = s.the_item()
    assert item['phase'] == 'applied' and item['resolved'] is True
    assert item['source_instance'] == 'fixture.codex@host'
    s.sh('collect', '--apply')  # replay: nothing left, nothing written
    assert last_report(capsys)['state'] == 'apply-held'
    assert len(s.rows()) == 1
    assert s.wake() == 'sleep ended'
    state = json.loads((s.tmp / 'watch' / 'watch.json').read_text())
    [wake] = [json.loads(p.read_text()) for p in (s.tmp / 'watch' / 'wakes').glob('*.json')]
    assert wake['state'] == 'done' and wake['requests'] == [item['request_id']]
    assert s.wake().startswith('canary already woken')
    assert len(s.calls()) == 1 and not s.stop.exists()


# Blocker 2: STOP and the human's return are checked immediately before every effect.

def test_stop_holds_the_watcher_before_any_wake_is_spent(sueno):
    s = sueno
    s.outbox.mkdir()
    s.stop.write_text('{}')
    assert s.wake().startswith('hold: STOP')
    assert not (s.tmp / 'watch').exists() and s.starts == []


def test_stop_during_a_sleep_holds_acceptance_and_apply(sueno):
    s = sueno
    journaled_with_answer(s)
    s.stop.write_text('{"reason": "placed by hand"}')
    assert s.wake().startswith('hold: STOP')
    s.service()
    s.sh('collect', '--apply')
    assert s.the_item()['phase'] == 'journaled' and s.rows() == []  # not accepted, nothing written
    s.stop.unlink()
    s.service()
    assert s.the_item()['phase'] == 'ingested'
    s.stop.write_text('{"reason": "placed by hand"}')
    s.sh('collect', '--apply')
    assert s.rows() == [] and s.the_item()['phase'] == 'ingested'
    s.stop.unlink()
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1


def test_stop_placed_during_the_owner_lookup_admits_nothing(sueno):
    s = sueno
    s.control(on_owner='stop')
    assert s.wake() == 'woke (silence)'
    s.service()
    assert s.calls() == [] and s.the_item()['phase'] == 'planned'  # kept for reconciliation
    s.control()
    s.stop.unlink()
    s.service()
    assert len(s.calls()) == 1 and s.the_item()['phase'] == 'journaled'


def test_a_human_returning_during_the_owner_lookup_admits_nothing_and_the_next_silence_resumes(sueno, monkeypatch):
    s = sueno
    s.control(on_owner='human')
    assert s.wake() == 'woke (silence)'
    s.service()
    assert s.calls() == [] and s.the_item()['phase'] == 'planned'
    assert s.current_wake()['state'] == 'interrupted'
    assert s.wake() == 'sleep ended'  # an interrupted canary is not spent
    s.control()
    monkeypatch.setenv('SUENO_NOW', (NOW + 3 * HOUR).isoformat())  # the next silence period
    assert s.wake() == 'woke (silence)'
    s.service()
    assert len(s.calls()) == 1 and s.the_item()['phase'] == 'journaled'
    s.answer()
    s.service()
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1
    assert s.current_wake()['state'] == 'done'  # the resumed request counts for this wake
    assert s.current_wake()['resumed'] == [s.the_item()['request_id']]


def test_a_human_returning_before_acceptance_or_apply_performs_nothing_and_keeps_the_work(sueno):
    s = sueno
    journaled_with_answer(s)
    human_turn(s.gateway, NOW - dt.timedelta(minutes=1))
    s.service()
    assert s.the_item()['phase'] == 'journaled'  # not accepted
    assert s.current_wake()['state'] == 'interrupted'
    s.sh('collect', '--apply')
    assert s.rows() == []


def test_a_human_returning_before_the_apply_writes_nothing(sueno, capsys):
    s = sueno
    journaled_with_answer(s)
    s.service()
    human_turn(s.gateway, NOW - dt.timedelta(minutes=1))
    s.sh('collect', '--apply')
    assert last_report(capsys)['state'] == 'apply-held'
    assert s.rows() == [] and s.the_item()['phase'] == 'ingested'
    assert s.current_wake()['state'] == 'interrupted'


# Blocker 3: every crash point recovers to a resumable phase or to STOP with its reason.

def crash_when(monkeypatch, module, name, when, *, after=False):
    """Make module.name raise Crash once, before (or after) the real call, when when(*args, **kw)."""
    real = getattr(module, name)
    armed = [True]

    def wrapped(*args, **kwargs):
        if armed[0] and when(*args, **kwargs):
            armed[0] = False
            if after:
                real(*args, **kwargs)
            raise Crash(name)
        return real(*args, **kwargs)
    monkeypatch.setattr(module, name, wrapped)


def phase_is(phase):
    return lambda cfg, rid, **changes: changes.get('phase') == phase


def finish(s):
    """From wherever recovery left it: answer, accept, apply; exactly one row and one admission."""
    if s.the_item()['phase'] in ('planned', 'journaled') and not s.stop.exists():
        s.service()
    if s.the_item()['phase'] == 'journaled':
        s.answer()
        s.service()
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1 and s.the_item()['phase'] == 'applied'
    assert len(s.calls()) == 1
    assert s.current_wake()['state'] == 'done'


def test_crash_between_planning_and_the_record_is_adopted_by_the_wake_and_sent_once(sueno, monkeypatch):
    s = sueno
    crash_when(monkeypatch, harvest_sueno, 'record', phase_is('planned'))
    assert s.wake() == 'woke (silence)'
    with pytest.raises(Crash):
        s.sh('night')
    assert not s.outbox.exists() or not list(s.outbox.glob('*.json'))  # DMK holds it pending; no record
    s.service()
    assert s.the_item()['adopted'] is True and s.the_item()['phase'] == 'journaled'
    finish(s)


def test_crash_after_the_record_before_admission_resumes(sueno, monkeypatch):
    s = sueno
    crash_when(monkeypatch, harvest_sueno, 'flag', lambda cfg, *args: args[0] == 'owner')
    assert s.wake() == 'woke (silence)'
    with pytest.raises(Crash):
        s.sh('night')
    assert s.the_item()['phase'] == 'planned'
    finish(s)


def test_crash_while_admitting_without_a_receipt_stops_and_is_not_resent(sueno, monkeypatch):
    s = sueno
    crash_when(monkeypatch, harvest_sueno, 'flag', lambda cfg, *args: args[0] == 'admit')
    assert s.wake() == 'woke (silence)'
    with pytest.raises(Crash):
        s.sh('night')
    assert s.the_item()['phase'] == 'admitting'
    s.service()
    assert 'not sent again' in json.loads(s.stop.read_text())['reason']
    s.stop.unlink()
    s.service()  # still unknown: it stops again, it never resends
    assert s.stop.exists() and s.calls() == []


def test_crash_after_the_journal_took_the_question_resumes_from_the_journal(sueno, monkeypatch):
    s = sueno
    crash_when(monkeypatch, harvest_sueno, 'record', phase_is('journaled'))
    assert s.wake() == 'woke (silence)'
    with pytest.raises(Crash):
        s.sh('night')
    assert s.the_item()['phase'] == 'admitting'
    s.service()
    assert s.the_item()['phase'] == 'journaled'
    assert s.the_item()['admission'] == {'reconciled_from': 'journal'}
    finish(s)


def test_an_admission_timeout_before_the_journal_stops_and_is_not_resent(sueno):
    s = sueno
    s.control(admit='timeout-before')
    assert s.wake() == 'woke (silence)'
    s.service()
    assert 'not sent again' in json.loads(s.stop.read_text())['reason']
    assert s.the_item()['phase'] == 'admitting' and len(s.calls()) == 1
    s.stop.unlink()
    s.service()
    assert s.stop.exists() and len(s.calls()) == 1


def test_an_admission_timeout_after_the_journal_is_reconciled(sueno):
    s = sueno
    s.control(admit='timeout-after')
    assert s.wake() == 'woke (silence)'
    s.service()
    assert not s.stop.exists()
    assert s.the_item()['admission'] == {'reconciled_from': 'journal'}
    s.control()
    finish(s)


def test_a_refused_admission_stops_and_stays_stopped(sueno):
    s = sueno
    s.control(admit='refused')
    assert s.wake() == 'woke (silence)'
    s.service()
    assert s.the_item()['phase'] == 'refused' and 'direct admission' in json.loads(s.stop.read_text())['reason']
    s.stop.unlink()
    s.service()
    assert 'refused at admission' in json.loads(s.stop.read_text())['reason'] and len(s.calls()) == 1


def test_crash_before_acceptance_resumes(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    crash_when(monkeypatch, harvest, 'collect_answer', lambda *a, **k: True)
    with pytest.raises(Crash):
        s.sh('collect')
    assert s.the_item()['phase'] == 'accepting'
    finish(s)


def test_crash_just_after_acceptance_resumes_from_the_saved_answer(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    crash_when(monkeypatch, harvest_sueno, 'record', phase_is('ingested'))
    with pytest.raises(Crash):
        s.sh('collect')
    assert s.the_item()['phase'] == 'accepting'
    s.service()  # the reviewer's case: before, every retry failed with "unknown or already answered"
    assert s.the_item()['phase'] == 'ingested' and not s.stop.exists()
    finish(s)


@pytest.mark.parametrize('raw', ['no harvest block at all', '<harvest>{"items": "not a list"}</harvest>',
                                 '<harvest>[]</harvest>', '<harvest>{"items": [' + ','.join(
                                     ['{"kind":"practice","text":"x","destination":"dmk"}'] * 25) + ']}</harvest>',
                                 '<harvest>{"items": [</harvest>'],
                         ids=['no-block', 'items-not-a-list', 'top-level-list', 'oversized', 'malformed-json'])
def test_an_invalid_answer_stops_with_its_reason_on_every_retry(sueno, raw, monkeypatch):
    s = sueno
    assert s.wake() == 'woke (silence)'
    s.service()
    s.answer(raw=raw)
    s.service()
    assert 'was refused' in json.loads(s.stop.read_text())['reason']
    assert s.the_item()['phase'] == 'journaled' and s.rows() == []
    assert s.current_wake()['state'] == 'stopped'
    s.stop.unlink()
    s.service()  # no sleep: held, no exception
    assert not s.stop.exists() and s.the_item()['phase'] == 'journaled'
    next_sleep(s, monkeypatch)
    s.service()  # the next authorized sleep: it stops again, with the reason, never raising
    assert 'was refused' in json.loads(s.stop.read_text())['reason'] and s.rows() == []


def test_crash_before_the_apply_performs_resumes(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    s.service()
    crash_when(monkeypatch, harvest, 'consolidate', lambda *a, **k: k.get('apply'))
    with pytest.raises(Crash):
        s.sh('collect', '--apply')
    assert s.the_item()['phase'] == 'applying' and s.rows() == []
    finish(s)


def test_crash_after_the_apply_performed_resumes_with_one_row(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    s.service()
    crash_when(monkeypatch, harvest, 'consolidate', lambda *a, **k: k.get('apply'), after=True)
    with pytest.raises(Crash):
        s.sh('collect', '--apply')
    assert s.the_item()['phase'] == 'applying' and len(s.rows()) == 1
    finish(s)


def test_crash_after_the_read_back_before_the_record_resumes_with_one_row(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    s.service()
    crash_when(monkeypatch, harvest_sueno, 'record', phase_is('applied'))
    with pytest.raises(Crash):
        s.sh('collect', '--apply')
    assert s.the_item()['phase'] == 'applying' and len(s.rows()) == 1
    finish(s)


def test_a_write_the_pool_does_not_hold_stops_instead_of_closing_the_sleep(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    s.service()
    monkeypatch.setattr(harvest, 'committed_as_expected', lambda effect, runner: False)
    s.sh('collect', '--apply')
    assert 'read-back does not agree' in json.loads(s.stop.read_text())['reason']
    assert s.current_wake()['state'] == 'stopped' and s.the_item()['phase'] == 'applying'


# The rehearsals that lived beside the scratch copy, run here by CI.

def test_a_dry_check_writes_nothing_even_when_it_would_wake(sueno):
    s = sueno
    cfg = sueno_watch.load(s.cfg)
    assert sueno_watch.check(cfg, dry_run=True) == 'would wake (silence)'
    assert not (s.tmp / 'watch').exists() and s.starts == []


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


# SabioAstra on DMK #143 (sabioastra-dmk-143.md): her five repros.

TWO_ITEMS = ('<harvest>{"items":[{"kind":"practice","text":"the first practice","destination":"dmk"},'
             '{"kind":"practice","text":"the second practice","destination":"dmk"}]}</harvest>')
EMPTY = '<harvest>{"items":[]}</harvest>'


def at_ms(when):
    return int(when.timestamp() * 1000)


def test_r1_a_crash_right_after_planning_never_lets_the_wake_carry_a_second_request(sueno, monkeypatch):
    s = sueno
    crash_when(monkeypatch, harvest_sueno, 'record', phase_is('planned'), after=True)
    assert s.wake() == 'woke (silence)'
    with pytest.raises(Crash):
        s.sh('night')
    s.service()
    s.answer()
    s.service()
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1 and s.current_wake()['state'] == 'done'
    add_codex_turn(s.tmp, 9001, at_ms(NOW - HOUR))  # two more completed turns for the same pair
    add_codex_turn(s.tmp, 9002, at_ms(NOW - HOUR / 2))
    s.wake()
    s.service()
    assert len(s.calls()) == 1 and len(list(s.outbox.glob('*.json'))) == 1


def test_r2_an_acceptance_interrupted_before_its_cursor_move_is_completed_from_the_answer(sueno, monkeypatch):
    s = sueno
    journaled_with_answer(s)
    rid = s.the_item()['request_id']
    crash_when(monkeypatch, harvest, 'checkpoint', lambda path, value: path.parent.name == 'answers', after=True)
    with pytest.raises(Crash):
        s.sh('collect')
    s.service()
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1 and s.current_wake()['state'] == 'done'
    state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
    answer = json.loads((harvest.state_paths(s.profile)[2] / f'{rid}.json').read_text())
    assert harvest.find_request(state, rid) is None  # no longer waited for
    entry = state['sessions'][str(answer['session_id'])]
    assert entry['through_turn'] == answer['through_turn']  # the next delta starts after the answer's range
    assert not harvest.outstanding(state['sessions'], [])[0].get('100:2')


@pytest.mark.parametrize('arrives', ['stop', 'human'])
def test_r3_stop_or_a_human_between_two_writes_holds_the_second_and_never_closes(sueno, monkeypatch, arrives):
    s = sueno
    journaled_with_answer(s, raw=TWO_ITEMS)
    s.service()
    real = harvest_sueno.RUNNER

    def runner(argv, **kw):
        done = real(argv, **kw)
        if 'add-text' in argv:
            if arrives == 'stop':
                s.stop.write_text('{"reason": "placed by hand"}')
            else:
                human_turn(s.gateway, NOW - dt.timedelta(minutes=1))
        return done
    monkeypatch.setattr(harvest_sueno, 'RUNNER', runner)
    s.sh('collect', '--apply')
    assert len(s.rows()) == 1 and s.the_item()['phase'] == 'applying'
    assert s.current_wake()['state'] != 'done'
    monkeypatch.setattr(harvest_sueno, 'RUNNER', real)
    if arrives == 'stop':
        s.stop.unlink()
    else:
        assert s.current_wake()['state'] == 'interrupted' and s.wake() == 'sleep ended'
        monkeypatch.setenv('SUENO_NOW', (NOW + 3 * HOUR).isoformat())
        assert s.wake() == 'woke (silence)'
    s.sh('collect', '--apply')
    rows = s.rows()
    assert len(rows) == 2 and len({json.loads(r[4])['source_event_id'] for r in rows}) == 2
    assert s.current_wake()['state'] == 'done'


@pytest.mark.parametrize('reader', ['available', 'unavailable'])
def test_r4_a_read_back_that_disagrees_or_cannot_read_is_a_failure(sueno, monkeypatch, reader):
    s = sueno
    journaled_with_answer(s)
    s.service()
    crash_when(monkeypatch, harvest_sueno, 'readback', lambda *a: True)
    with pytest.raises(Crash):
        s.sh('collect', '--apply')
    assert len(s.rows()) == 1
    with closing(sqlite3.connect(s.db)) as con:
        con.execute("UPDATE chapters SET raw = 'altered by hand' WHERE tags_json LIKE '%session-harvest%'")
        con.commit()
    if reader == 'unavailable':
        s.profile['routing']['dmk']['memoryctl'] = str(s.tmp / 'gone' / 'memoryctl.py')
        save_profile(s.profile, s.tmp)
    s.sh('collect', '--apply')
    assert 'read-back does not agree' in json.loads(s.stop.read_text())['reason']
    assert s.the_item()['phase'] == 'applying' and s.current_wake()['state'] == 'stopped'


def test_r4_a_valid_empty_harvest_resolves_empty_with_no_receipt(sueno):
    s = sueno
    journaled_with_answer(s, raw=EMPTY)
    s.service()
    item = s.the_item()
    assert item['phase'] == 'empty' and item['receipt'] is None and s.rows() == []
    wake = s.current_wake()
    assert wake['state'] == 'done' and 'no receipt' in wake['end_reason']


def test_r5_follow_up_a_stop_made_with_touch_is_reported(sueno, capsys):
    s = sueno
    s.outbox.mkdir()
    s.stop.touch()
    s.sh('status')
    assert last_report(capsys)['stopped'] == {'present': True, 'reason': None}


# Crash injection at every persisted write boundary, enumerated from a clean run (never hand-picked).

class Boundaries:
    """Wraps every persisted write (Sueño records and STOP, watcher state and wakes, DMK checkpoints)
    and every external effect (admission, pool write). Records each in order; crashes once, before
    or after the n-th."""

    def __init__(self, crash_at=None):
        self.seen, self.crash_at = [], crash_at

    def cross(self, label, call):
        n = len(self.seen)
        self.seen.append(label)
        if self.crash_at == (n, 'before'):
            raise Crash(label)
        result = call()
        if self.crash_at == (n, 'after'):
            raise Crash(label)
        return result

    def install(self, mp, s):
        write, write_json, checkpoint, flag = (harvest_sueno.write, sueno_watch.write_json, harvest.checkpoint,
                                               harvest_sueno.flag)
        runner = harvest_sueno.RUNNER
        mp.setattr(harvest_sueno, 'write', lambda path, value: self.cross(
            f"record:{value.get('phase', path.name)}" if path.name != 'STOP' else 'STOP',
            lambda: write(path, value)))
        mp.setattr(sueno_watch, 'write_json', lambda path, value: self.cross(
            f"watch:{path.parent.name}/{value.get('state', path.name) if path.parent.name == 'wakes' else path.name}",
            lambda: write_json(path, value)))
        mp.setattr(harvest, 'checkpoint', lambda path, value: self.cross(
            f'dmk:{path.parent.name if path.parent.name == "answers" else path.name}',
            lambda: checkpoint(path, value)))
        mp.setattr(harvest_sueno, 'flag', lambda cfg, *args: self.cross('admit', lambda: flag(cfg, *args))
                   if args[0] == 'admit' else flag(cfg, *args))
        mp.setattr(harvest_sueno, 'RUNNER', lambda argv, **kw: self.cross('pool:add-text', lambda: runner(argv, **kw))
                   if 'add-text' in argv else runner(argv, **kw))


def drive(s):
    """The service as deployed, restarted after every crash, until the sleep is done or stopped."""
    answered = []
    for _ in range(20):
        try:
            if s.stop.exists():
                return 'stopped'
            if any(json.loads(p.read_text()).get('state') == 'done' for p in (s.tmp / 'watch' / 'wakes').glob('*.json')):
                return 'done'
            s.wake()
            s.service()
            records = [json.loads(p.read_text()) for p in sorted(s.outbox.glob('*.json'))]
            if any(r['phase'] == 'journaled' for r in records) and not answered:
                s.answer(raw=TWO_ITEMS)
                answered.append(True)
            if any(r['phase'] in ('ingested', 'applying') for r in records):
                s.sh('collect', '--apply')
        except Crash:
            continue
    return 'stuck'


def invariants(s, outcome):
    """At most one question per wake per Topic, one row per accepted item, the cursor consistent
    with the pool, no `done` while work is unapplied."""
    assert outcome in ('done', 'stopped'), outcome
    records = [json.loads(p.read_text()) for p in sorted(s.outbox.glob('*.json'))]
    admits = s.calls()
    assert len(admits) <= 1 and len({(r.get('wake') or {}).get('id') for r in records}) <= 1
    journal = s.tmp / 'flagcli' / 'flag-journal.json'
    assert len({e['dedup'] for e in json.loads(journal.read_text())} if journal.exists() else set()) <= 1
    events = [json.loads(r[4])['source_event_id'] for r in s.rows()]
    assert len(events) == len(set(events))  # never two rows for one item
    state = harvest.load_cursors(harvest.state_paths(s.profile)[1])
    answers = harvest.state_paths(s.profile)[2]
    for path in sorted(answers.glob('*.json')) if answers.exists() else []:
        answer = json.loads(path.read_text())
        assert harvest.find_request(state, answer['request_id']) is None
        assert state['sessions'][str(answer['session_id'])]['through_turn'] >= answer['through_turn']
    wakes = [json.loads(p.read_text()) for p in (s.tmp / 'watch' / 'wakes').glob('*.json')]
    if any(w.get('state') == 'done' for w in wakes):
        assert all(r['phase'] in getattr(harvest_sueno, 'TERMINAL', ('applied',)) for r in records)
        assert len(events) == 2  # exactly one row per accepted item
    if outcome == 'stopped':
        assert json.loads(s.stop.read_text())['reason']


def test_every_persisted_write_boundary_recovers_to_the_invariants(tmp_path):
    def scenario(name, crash_at):
        root = tmp_path / name
        root.mkdir()
        with pytest.MonkeyPatch.context() as mp:
            s = build(make_profile(root), root, mp)
            boundaries = Boundaries(crash_at)
            boundaries.install(mp, s)
            outcome = drive(s)
            invariants(s, outcome)
            return boundaries.seen, outcome
    clean, outcome = scenario('clean', None)
    assert len(clean) >= 20  # every write of a full cycle, enumerated, not chosen
    assert outcome == 'done'
    assert {'admit', 'pool:add-text', 'dmk:answers', 'dmk:cursors.json', 'record:planned', 'record:admitting',
            'record:journaled', 'record:accepting', 'record:ingested', 'record:applying', 'record:applied'} <= set(clean)
    stopped = set()
    for n, label in enumerate(clean):
        for mode in ('before', 'after'):
            _, outcome = scenario(f'{n}-{mode}', (n, mode))
            if outcome == 'stopped':
                stopped.add((label, mode))
    # The only boundary that may stop: the admission's outcome is unknown and no receipt exists.
    assert stopped == {('record:admitting', 'after'), ('admit', 'before')}, stopped
