"""The close of the day (scripts/day_close.py): when it is asked for, what it starts, and what its file may say.

The copies are the real periodic ones of a synthetic memory. The units are given: what each would do when it is started."""
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

import day_close
import harvest_sueno
import sueno_watch
from periodic_backups import Baselines
from tests.test_tribe_reading import NEW, OLIVE, Tribe, source

RUN = subprocess.run
ROOT = Path(__file__).resolve().parents[1]
UTC, MIN = dt.timezone.utc, dt.timedelta(minutes=1)
HARVEST = 'dmk-harvest-sueno.service'


class Being:
    """A being whose clock is the real one's, in a day that began six hours ago. `systemctl start` does what its units would."""

    def __init__(self, path, monkeypatch):
        self.path, self.file, self.started, self.now = path, path / 'closed.json', [], dt.datetime.now(UTC)
        monkeypatch.setattr(day_close, 'DAY_STARTS', dt.timedelta(hours=(self.now.hour - 6) % 24))
        monkeypatch.setattr(day_close, 'latest_of', lambda day: self.now + self.latest_in)
        self.latest_in = dt.timedelta(hours=5)
        with closing(sqlite3.connect(path / 'library.db')) as con, con:
            con.execute('create table chapters(text)')
        self.worker = dict(database=str(path / 'library.db'), state_dir=str(path / 'worker'), snapshots=dict(
            directory=str(path / 'operations'), max_count=5, database_copies=4, keep_latest=2, max_bytes=10**8, min_free_bytes=1,
            pins=[], retention_scope='database',
            routine_backup=dict(directory=str(path / 'periodic'), subject='being:test', interval_seconds=1)))
        self.we = dict(state_dir=str(path / 'we'), binding=str(path / 'b'), backup_config=str(path / 'b'),
                       bodies=dict(laptop=dict(memory=['true']), phone=dict(memory=['true'])))
        self.day = dict(file=str(self.file), worker_profile=str(path / 'worker.json'), we_config=str(path / 'we.json'))
        self.units = {day_close.EXCHANGE: self.exchanges, day_close.WORKER: self.copies, day_close.UNIT: lambda: 0,
                      HARVEST: lambda: 0}
        self.pool = Baselines(self.worker['database'], self.worker['snapshots'])
        self.save()
        monkeypatch.setattr(day_close.subprocess, 'run', self.systemctl)
        monkeypatch.setattr(sueno_watch, 'read_sources', lambda cfg, since: [])

    def save(self):
        for name, value in (('worker', self.worker), ('we', self.we), ('sueno', dict(
                gateway_db='/nowhere', outbox=str(self.path / 'outbox'), day=self.day,
                watch=dict(human_id=1, entries=[], state_dir=str(self.path / 'watch'))))):
            (self.path / f'{name}.json').write_text(json.dumps(value))
        self.cfg = sueno_watch.load(str(self.path / 'sueno.json'))

    def systemctl(self, command, check=False, **how):
        if command[0] == sys.executable:  # the step of the tribe is a process of its own
            return RUN(command, check=check, **how)
        assert command[:3] == ['systemctl', '--user', 'start']
        self.started.append(command[-1])
        code = self.units[command[-1]]()
        if check and code:
            raise subprocess.CalledProcessError(code, command)
        return subprocess.CompletedProcess(command, code)

    def exchanges(self, **bodies):
        self.lives()  # what it brings is written before the backup
        at = dt.datetime.now(UTC).isoformat()
        sueno_watch.write_json(self.path / 'we/we.json', dict(bodies={
            name: bodies.get(name, dict(tried_at=at, good_at=at)) for name in self.we['bodies']}))
        return 0

    def copies(self):
        """The backup phase of the worker (memory_runtime.refresh_backup)."""
        result = self.pool.refresh()
        sueno_watch.write_json(self.path / 'worker/worker-status.json', dict(
            updated_ns=time.time_ns(), phase=None, backup={k: v for k, v in result.items() if k not in ('snapshot', 'sha256')}))
        return 0

    def lives(self):
        with closing(sqlite3.connect(self.path / 'library.db')) as con, con:
            con.execute("insert into chapters values ('something')")

    def watch(self, ago=None, **more):
        sueno_watch.write_json(self.path / 'watch/watch.json', dict(
            {} if ago is None else dict(last_sleep_completed_at=(self.now - ago).isoformat()), **more))

    def sleeps(self, state='sleeping', **more):
        """A wake that the watcher has as active, with no person back since."""
        path = self.path / 'watch/wakes/w.json'
        at = (self.now - MIN).isoformat()
        sueno_watch.write_json(path, dict(id='w', state=state, trigger='silence', at=at, period='p',
                                          last_human_turn=dict(at=at), **more))
        self.watch(dt.timedelta(days=2), active=str(path))

    def check(self, dry_run=False):
        """The whole check of the watcher. Returns the units that it started."""
        self.started.clear()
        sueno_watch.run(self.cfg, SimpleNamespace(action='check', dry_run=dry_run))
        return list(self.started)

    def close(self):
        self.started.clear()
        return day_close.main(['run', '--config', str(self.path / 'sueno.json')])

    def said(self):
        return json.loads(self.file.read_text())

    def rows(self):
        """How many the copy that the file names has, and how many the memory has."""
        def count(path):
            with closing(sqlite3.connect(path)) as con:
                return con.execute('select count(*) from chapters').fetchone()[0]
        return count(self.path / 'periodic' / self.said()['backup']['name']), count(self.path / 'library.db')


@pytest.fixture
def being(tmp_path, monkeypatch):
    return Being(tmp_path, monkeypatch)


STEPS = [day_close.EXCHANGE, day_close.WORKER]


def test_a_day_with_everything(being):
    being.watch(30 * MIN)
    assert being.check() == [day_close.UNIT]
    assert being.close() == 0 and being.started == STEPS
    said = being.said()
    assert (said['state'], said['trigger'], said['sleep']['state'], said['we']['state'], said['we']['missing']) == (
        'closed', 'sleep', 'done', 'whole', [])
    assert said['backup']['state'] == 'verified' and being.rows() == (1, 1)
    assert said['tribe'] == dict(state='no_automatic_step')  # it is said that nothing did it
    # Closed: neither the later sleeps nor the latest hour start anything, and neither does the unit by hand.
    being.latest_in = -MIN
    assert being.check() == []
    assert being.close() == 0 and being.started == []


def reads_others(being):
    """This being reads one other, by a `daimon` that the test gives."""
    tribe = Tribe(being.path)
    being.day['tribe'] = tribe.block
    being.save()
    being.watch(30 * MIN)
    return tribe


def test_what_the_tribe_shares_is_read_between_the_exchange_and_the_backup(being):
    tribe = reads_others(being)
    tribe.says(source(('https://olive.example/one', NEW)))
    assert being.check() == [day_close.UNIT] and being.close() == 0
    assert [call['--member'] for call in tribe.calls()] == [OLIVE] and being.started == STEPS
    assert being.said()['tribe'] == dict(state='whole', members=dict(olive='read'))


@pytest.mark.parametrize('wrong, state, asked', [
    ('no answer', 'not_whole', 1), ('not as expected', 'not_whole', 1), ('a key that is not a file', 'not_whole', 0),
    ('a ledger that is not a file', 'unknown', 0), ('a ledger that is not one', 'unknown', 0),
    ('an answer that does not come', 'unknown', 1), ('a block that is not one', 'wrong', 0), ('an empty block', 'wrong', 0)])
def test_a_reading_that_goes_wrong_holds_no_backup_and_loses_no_exchange(being, monkeypatch, wrong, state, asked):
    import tribe_reading
    tribe, ledger = reads_others(being), tribe_reading.ledger_file(being.path / 'watch')
    if wrong == 'not as expected':
        tribe.says(1, 'a memory')
    elif 'key' in wrong:
        (being.path / 'key').unlink()
        os.mkfifo(being.path / 'key')
    elif wrong == 'a ledger that is not a file':
        os.mkfifo(ledger)
    elif 'ledger' in wrong:
        ledger.write_text('["a memory"]')
    elif wrong == 'an answer that does not come':
        monkeypatch.setattr(tribe_reading, 'READING_SECONDS', 3)
        os.mkfifo(being.path / 'O')
    elif 'block' in wrong:
        being.day['tribe'] = None if 'empty' in wrong else dict(tribe.block, members=dict(a=OLIVE, b=OLIVE))
        being.save()
    assert being.check() == [day_close.UNIT] and being.close() == 0
    said = being.said()
    assert said['backup']['state'] == 'verified' and said['we']['state'] == 'whole' and being.started == STEPS
    assert said['tribe']['state'] == state and 'a memory' not in json.dumps(said) and len(tribe.calls()) == asked
    if wrong == 'an answer that does not come':
        assert said['tribe']['reason'] == 'it did not answer in time'
        [row] = tribe_reading.ledger(being.path / 'watch')['rows']  # kept before it was asked, so it is not asked again
        assert row['troubles'] == dict(unknown=dict(times=1, reasons=['cut'])) and row['asked'] is True
        os.close(os.open(being.path / 'O', os.O_RDWR | os.O_NONBLOCK))  # its client ends


@pytest.mark.parametrize('answers', [True, False])
def test_the_second_try_of_a_day_asks_nobody_again(being, answers):
    tribe = reads_others(being)
    if answers:
        tribe.says(source(('https://olive.example/one', NEW)))
    good, being.units[day_close.WORKER] = being.units[day_close.WORKER], lambda: 1
    assert being.check() == [day_close.UNIT] and being.close() == 1
    tried = day_close.asked(being.cfg, day_close.day_of(being.now))['sleep']
    assert tried['result'] == 'not_closed' and tried['tribe']['state'] == ('whole' if answers else 'not_whole')
    being.units[day_close.WORKER], being.latest_in = good, -MIN
    assert being.check() == [day_close.UNIT] and being.close() == 0
    assert len(tribe.calls()) == 1 and being.said()['tribe']['members'] == dict(olive='read' if answers else 'unknown')


def test_the_steps_fit_in_the_time_of_their_unit():
    import tribe_reading
    unit = (ROOT / 'templates/systemd/dmk-day-close.service').read_text()
    hours = int(re.search(r'^TimeoutStartSec=(\d+)h$', unit, re.M)[1])
    assert day_close.PIPELINE_SECONDS + 2 * day_close.STEP_SECONDS + tribe_reading.READING_SECONDS < hours * 3600


def test_a_day_with_no_sleep_is_closed_at_the_latest_hour(being):
    being.watch(dt.timedelta(days=2))
    assert being.check() == []
    being.latest_in = -MIN
    assert being.check() == [day_close.UNIT]
    assert being.close() == 0
    assert being.said()['trigger'] == 'latest' and being.said()['sleep']['state'] == 'none_this_day'


def test_the_latest_hour_waits_for_a_sleep_in_progress(being):
    being.latest_in = -MIN
    being.sleeps()
    assert being.check() == [HARVEST]
    being.watch(dt.timedelta(days=2))
    assert being.check() == [day_close.UNIT]
    being.sleeps()  # one that begins before the unit does
    assert being.close() == 0 and being.started == [] and not being.file.exists()
    being.sleeps('done', ended_at=being.now.isoformat())
    assert being.check() == [day_close.UNIT]  # it was not spent
    assert being.close() == 0 and being.said()['sleep']['state'] == 'done'


def test_after_the_wait_only_the_close_is_started_and_the_sleep_goes_on_later(being):
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    being.sleeps()
    assert being.check() == [day_close.UNIT]
    assert being.close() == 0 and being.said()['sleep']['state'] == 'in_progress'
    assert being.check() == [HARVEST]


def test_a_sleep_that_cannot_be_started_keeps_no_due_close_from_being_asked(being):
    being.units[HARVEST] = lambda: 1
    being.sleeps()
    being.latest_in = -MIN
    with pytest.raises(subprocess.CalledProcessError):
        being.check()  # waited for still
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    assert being.check() == [day_close.UNIT]


def test_under_stop_a_sleep_is_not_waited_for(being):
    being.sleeps()
    being.latest_in = -MIN
    (being.path / 'outbox').mkdir()
    (being.path / 'outbox/STOP').touch()
    assert being.check() == [day_close.UNIT]
    assert being.close() == 0 and being.said()['sleep']['state'] == 'in_progress'


def night(being, monkeypatch, does):
    """A run of the sleep pipeline, that does this when it is its turn."""
    ran = []
    monkeypatch.setattr(harvest_sueno, 'load', lambda path: (being.cfg, None, None))
    monkeypatch.setattr(harvest_sueno, 'night', lambda *_: ran.append(does()))
    assert harvest_sueno.main(['night', '--config', '/x']) == 0
    return len(ran)


def test_a_run_of_the_sleep_writes_nothing_while_the_day_is_closed(being, monkeypatch):
    """One already admitted, when the wait is over: with both at once the file named a copy without the last writing."""
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    being.sleeps()
    monkeypatch.setattr(sueno_watch.time, 'monotonic', lambda clock=iter(range(0, 10**6, 3)): next(clock))
    monkeypatch.setattr(sueno_watch.time, 'sleep', lambda _: None)
    tried = []

    def copies():
        code = being.copies()
        tried.append((night(being, monkeypatch, being.lives), sueno_watch.whose_turn(being.cfg)))
        assert sueno_watch.check(being.cfg, False) == 'hold: the day is being closed'
        return code
    being.units[day_close.WORKER] = copies
    assert being.close() == 0
    assert tried == [(0, 'close')] and HARVEST not in being.started and being.rows() == (1, 1)
    assert night(being, monkeypatch, being.lives) == 1  # and its sleep is not lost


def test_the_close_waits_for_the_run_that_is_writing(being, monkeypatch):
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    being.sleeps()
    holds = sueno_watch.turn(being.cfg, sueno_watch.SLEEP)
    assert holds.__enter__()
    assert sueno_watch.whose_turn(being.cfg) == 'sleep'
    assert being.check() == [day_close.UNIT]  # asked all the same

    def ends(_):  # the run writes its last, ends its sleep, and its process ends
        being.lives()
        being.sleeps('done', ended_at=dt.datetime.now(UTC).isoformat())
        holds.__exit__(None, None, None)
    monkeypatch.setattr(sueno_watch.time, 'sleep', ends)
    assert being.close() == 0
    assert being.said()['sleep']['state'] == 'done' and being.rows() == (2, 2)


def test_a_run_that_never_ends_leaves_the_day_open(being, monkeypatch, capsys):
    being.sleeps()
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    assert being.check() == [day_close.UNIT]
    monkeypatch.setattr(day_close, 'PIPELINE_SECONDS', 0)
    with sueno_watch.turn(being.cfg, sueno_watch.SLEEP):
        assert being.close() == 1 and being.started == [] and not being.file.exists()
    assert 'did not leave the turn' in capsys.readouterr().err
    assert being.check() == [HARVEST]  # it ended, not well: the sleep goes on


def test_the_checks_after_the_asking_start_no_sleep_until_the_close_ends(being, monkeypatch):
    being.sleeps()
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    assert being.check() == [day_close.UNIT]
    assert being.check() == [] and being.check() == []  # it is waiting for its turn
    being.watch(dt.timedelta(days=2))
    monkeypatch.setattr(sueno_watch, 'read_sources', lambda cfg, since: [  # nor one that would begin now
        ('core', 'core', ([dict(at=being.now - dt.timedelta(hours=4), source='core', id='1', conversation='c')], False), None)])
    assert being.check() == []
    assert being.close() == 0
    assert being.check() == [HARVEST]


@pytest.mark.parametrize('began', [False, True])
def test_a_close_that_died_does_not_hold_the_sleeps_for_ever(being, monkeypatch, began):
    being.sleeps()
    being.latest_in = -day_close.SLEEP_WAITED - MIN
    assert being.check() == [day_close.UNIT]
    if began:  # and its process is gone, and the turn with it
        being.units[day_close.EXCHANGE] = lambda: 0
        being.units[day_close.WORKER] = lambda: (_ for _ in ()).throw(KeyboardInterrupt)
        with pytest.raises(KeyboardInterrupt):
            being.close()
    else:
        assert being.check() == []
        monkeypatch.setenv('SUENO_NOW', (being.now + 30 * MIN).isoformat())
    assert being.check() == [HARVEST]


def old(being):
    return dict(tried_at=being.now.isoformat(), good_at=being.now.isoformat())


@pytest.mark.parametrize('how, state, missing', [
    (lambda b: 0, 'not_run', None),  # a condition of the unit held it: systemd says that it is well
    (lambda b: b.exchanges(laptop=old(b), phone=old(b)), 'not_run', None),  # one of before the sleep ended
    (lambda b: b.exchanges(phone=dict(old(b), tried_at=dt.datetime.now(UTC).isoformat())), 'not_whole', ['phone']),
    (lambda b: b.exchanges(phone=dict.fromkeys(('tried_at', 'good_at'), '2999-01-01T00:00:00+00:00')), 'not_whole', ['phone']),
    (lambda b: b.exchanges() + 1, 'failed', None),
    (lambda b: (b.path / 'we.json').unlink() or 0, 'unknown', None),
    (lambda b: (b.path / 'we.json').unlink() or 1, 'failed', None),
    (lambda b: (_ for _ in ()).throw(OSError('no systemd')), 'unknown', None)])
def test_an_exchange_is_whole_only_by_this_run_and_holds_no_backup(being, how, state, missing):
    being.watch(MIN)
    being.lives()
    being.units[day_close.EXCHANGE] = lambda: how(being)
    assert being.close() == 0
    said = being.said()['we']
    assert (said['state'], said.get('missing')) == (state, missing)
    assert being.rows()[0] == being.rows()[1] > 0


def test_a_being_with_no_other_bodies(being):
    del being.day['we_config']
    being.save()
    assert being.close() == 0 and being.started == [day_close.WORKER]
    assert being.said()['we'] == dict(state='no_other_bodies')


def interrupted(being, monkeypatch):
    """A verified copy, something lived, and a refresh that was cut after its attempt was kept."""
    being.pool.refresh()
    being.lives()
    with monkeypatch.context() as cut:
        cut.setattr('periodic_backups.verified_snapshot', lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
        cut.setattr(being.pool, 'status', lambda: dict(state='due'))
        with pytest.raises(KeyboardInterrupt):
            being.pool.refresh()


@pytest.mark.parametrize('interval', [1, 43200])
def test_a_backup_that_was_cut_does_not_pass_for_the_one_of_before(being, monkeypatch, capsys, interval):
    del being.day['we_config']
    being.worker['snapshots']['routine_backup']['interval_seconds'] = interval
    being.save()
    being.pool = Baselines(being.worker['database'], being.worker['snapshots'])
    interrupted(being, monkeypatch)
    time.sleep(1.1 if interval == 1 else 0)
    assert being.close() == 1 and not being.file.exists()
    assert 'not closed' in capsys.readouterr().err


def test_a_copy_inside_the_interval_serves_only_if_nothing_changed(being, capsys):
    del being.day['we_config']
    being.worker['snapshots']['routine_backup']['interval_seconds'] = 43200
    being.save()
    being.pool = Baselines(being.worker['database'], being.worker['snapshots'])
    being.pool.refresh()
    being.lives()  # in the same second as the copy
    assert being.close() == 1 and not being.file.exists()
    assert 'may have changed' in capsys.readouterr().err


def test_the_same_copy_serves_when_nothing_changed(being):
    del being.day['we_config']
    being.save()
    being.lives()
    being.pool.refresh()
    assert being.close() == 0 and being.rows() == (1, 1)


@pytest.mark.parametrize('worker', [
    lambda b: 0,  # it did nothing
    lambda b: 1,
    lambda b: sueno_watch.write_json(b.path / 'worker/worker-status.json', dict(
        updated_ns=time.time_ns(), phase='backup', backup=dict(state='current'))) or 0,  # still at it
    lambda b: sueno_watch.write_json(b.path / 'worker/worker-status.json', dict(updated_ns=time.time_ns(), phase=None)) or 0])
def test_without_the_backups_own_word_the_day_is_not_closed(being, worker):
    being.copies()
    being.units[day_close.WORKER] = lambda: worker(being)
    assert being.close() == 1 and not being.file.exists()


def test_what_the_first_sleep_did_not_close_is_left_to_the_latest_hour(being):
    being.watch(MIN)
    being.units[day_close.WORKER] = lambda: 1
    assert being.check() == [day_close.UNIT]
    assert being.close() == 1
    assert being.check() == [] and being.check() == []
    being.latest_in = -MIN
    assert being.check() == [day_close.UNIT]
    assert being.close() == 1
    assert being.check() == []  # and it is not tried for ever
    assert set(sueno_watch.read_json(being.path / 'watch/day.json', {})['asked']) == {'sleep', 'latest'}
    # By hand it closes, and how each of the two went stays, with the exchange that each did before its backup failed.
    being.units[day_close.WORKER] = being.copies
    assert being.close() == 0 and being.said()['trigger'] == 'by_hand'
    tries = day_close.outcomes(being.cfg, being.said()['day'])
    assert {when: (one['how'], one['we']['state']) for when, one in tries.items()} == dict(
        sleep=('not_closed', 'whole'), latest=('not_closed', 'whole'), by_hand=('closed', 'whole'))


def test_a_close_that_was_cut_after_its_file_is_kept_before_the_next_day_writes_it_over(being, monkeypatch):
    being.watch(MIN)
    assert being.check() == [day_close.UNIT]
    with monkeypatch.context() as cut:
        real = sueno_watch.write_json
        cut.setattr(day_close, 'write_json', lambda path, value: (
            real(path, value), (_ for _ in ()).throw(KeyboardInterrupt) if path == being.file else None))
        with pytest.raises(KeyboardInterrupt):
            being.close()
    first = being.said()
    assert 'closed_at' not in day_close.asked(being.cfg, first['day'])['sleep']
    monkeypatch.setattr(day_close, 'DAY_STARTS', day_close.DAY_STARTS - dt.timedelta(days=1))  # the next day
    time.sleep(1.1)  # the interval of the copies
    assert being.close() == 0 and being.said()['day'] != first['day']
    kept = day_close.outcomes(being.cfg, first['day'])['sleep']
    assert (kept['how'], kept['closed_at'], kept['backup']['bytes']) == (
        'closed', first['closed_at'], first['backup']['bytes'])


def test_a_close_by_hand_does_not_say_how_an_older_asking_went(being, monkeypatch):
    today = day_close.day_of(being.now)
    day_close.note(being.cfg, today, 'latest', asked_at=(being.now - 60 * MIN).isoformat(), result='unknown')
    assert being.close() == 0
    assert {when: one['how'] for when, one in day_close.outcomes(being.cfg, today).items()} == dict(
        latest='unknown', by_hand='closed')


def test_how_the_days_went_is_kept_for_some_and_no_more(being):
    for n in range(20):
        day_close.note(being.cfg, f'2026-01-{n + 1:02}', 'latest', result='closed')
    assert list(day_close.every_day(being.cfg)) == [f'2026-01-{n + 1:02}' for n in range(20 - day_close.KEPT, 20)]
    day_close.note(being.cfg, '2026-01-10', 'latest', result='not_closed')  # one that ends when its day did is still of its day
    assert day_close.asked(being.cfg, '2026-01-10')['latest']['result'] == 'not_closed'
    assert day_close.asked(being.cfg, '2026-01-20')['latest']['result'] == 'closed'


@pytest.mark.parametrize('cut', [False, True])
def test_a_start_that_was_refused_or_cut_is_asked_once_and_is_not_of_the_sleep(being, capsys, monkeypatch, cut):
    being.watch(MIN)

    def refused():
        if cut:
            raise KeyboardInterrupt  # the watcher dies there: nobody knows if the unit started
        return 1
    being.units[day_close.UNIT] = refused
    if cut:
        with pytest.raises(KeyboardInterrupt):
            being.check()
    else:
        assert being.check() == [day_close.UNIT]
        assert '"error": "CalledProcessError"' in capsys.readouterr().out
    assert being.check() == []
    being.latest_in = -MIN
    being.units[day_close.UNIT] = lambda: 0
    if cut:  # it may be waiting for its turn: the latest hour asks when that cannot be any more
        assert being.check() == []
        monkeypatch.setenv('SUENO_NOW', (being.now + 30 * MIN).isoformat())
    assert being.check() == [day_close.UNIT]


def test_a_start_out_of_time_is_not_said_to_have_failed(being):
    being.watch(MIN)
    being.units[day_close.UNIT] = lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired('systemctl', 30))
    being.check()
    assert being.check() == []
    assert sueno_watch.read_json(being.path / 'watch/day.json', {})['asked']['sleep']['result'] == 'unknown'


def test_a_wrong_configuration_is_said_and_holds_no_sleep(being, capsys):
    being.sleeps()
    being.cfg['day'] = dict(file='/x')
    assert being.check() == [HARVEST]
    assert 'could not be asked for' in capsys.readouterr().out
    being.cfg.pop('day')
    assert being.check() == [HARVEST] and 'could not' not in capsys.readouterr().out


def tree(path):
    return {str(p): p.read_bytes() if p.is_file() else None for p in sorted(path.rglob('*'))}


@pytest.mark.parametrize('how', ['nothing yet', 'due', 'in progress', 'being closed'])
def test_a_dry_check_writes_and_starts_nothing(being, how):
    {'nothing yet': lambda: None, 'due': lambda: being.watch(MIN), 'in progress': being.sleeps,
     'being closed': lambda: being.watch(MIN)}[how]()
    if how == 'being closed':
        with sueno_watch.turn(being.cfg, sueno_watch.CLOSE):
            before = tree(being.path)
            assert being.check(dry_run=True) == [] and tree(being.path) == before
        return
    before = tree(being.path)
    assert being.check(dry_run=True) == [] and tree(being.path) == before


def test_the_day_and_its_latest_hour():
    def at(hour, minute=0, of=30):
        return dt.datetime(2026, 12, of, hour, minute, tzinfo=UTC)
    assert [day_close.day_of(moment) for moment in (at(5, 59), at(6), at(23), at(5, of=31))] == [
        '2026-12-29', '2026-12-30', '2026-12-30', '2026-12-30']
    assert day_close.latest_of('2026-12-30') == at(17)


def test_only_the_watcher_starts_it_and_it_starts_the_steps():
    unit = (ROOT / 'templates/systemd/dmk-day-close.service').read_text()
    assert not re.search('^(Wants|Requires|After|WantedBy)=', unit, re.M)
    assert not (ROOT / 'templates/systemd/dmk-day-close.timer').exists()
