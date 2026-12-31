"""The close of the day (scripts/day_close.py): when it is asked for, and what its file may say.

The copies are the real periodic ones of a synthetic memory; what systemd says of the exchange is given."""
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path

import pytest

import day_close
import sueno_watch
from periodic_backups import Baselines

ROOT = Path(__file__).resolve().parents[1]
UTC, MIN = dt.timezone.utc, dt.timedelta(minutes=1)


@pytest.fixture
def being(tmp_path, monkeypatch):
    """A being whose clock is the real one's (the copies keep their real dates), in a day that began before now."""
    at = dt.datetime.now(UTC)
    monkeypatch.setattr(day_close, 'DAY_STARTS', dt.timedelta(hours=(at.hour - 6) % 24))
    database = tmp_path / 'library.db'
    with sqlite3.connect(database) as con:
        con.execute('create table chapters(text)')
    backups = dict(database=str(database), snapshots=dict(
        directory=str(tmp_path / 'operations'), max_count=5, database_copies=4, keep_latest=2, max_bytes=10**8,
        min_free_bytes=1, pins=[], retention_scope='database',
        routine_backup=dict(directory=str(tmp_path / 'periodic'), subject='being:test', interval_seconds=1)))
    (tmp_path / 'backup.json').write_text(json.dumps(backups))
    (tmp_path / 'we.json').write_text(json.dumps(dict(state_dir=str(tmp_path / 'we'), bodies={
        'laptop': dict(memory=['true'])}, binding=str(tmp_path / 'b'), backup_config=str(tmp_path / 'backup.json'))))
    cfg = dict(gateway_db='/nowhere', outbox=str(tmp_path / 'outbox'), day=dict(
        file=str(tmp_path / 'closed.json'), backup_config=str(tmp_path / 'backup.json'), we_config=str(tmp_path / 'we.json')),
        watch=dict(human_id=1, entries=[], state_dir=str(tmp_path / 'watch')))
    (tmp_path / 'sueno.json').write_text(json.dumps(cfg))
    given = dict(ran=(at - 9 * MIN, at - 8 * MIN, True))
    monkeypatch.setattr(day_close, 'ran', lambda unit: given['ran'])

    class Being:
        path, config, file, now, systemd = tmp_path, cfg, tmp_path / 'closed.json', at, given

        def slept(self, ago):
            sueno_watch.write_json(tmp_path / 'watch/watch.json', dict(last_sleep_completed_at=(at - ago).isoformat()))

        def exchanged(self, ago):
            sueno_watch.write_json(tmp_path / 'we/we.json', dict(bodies=dict(laptop=dict(good_at=(at - ago).isoformat()))))

        def lived(self):
            with sqlite3.connect(database) as con:
                con.execute("insert into chapters values ('something')")

        def copy(self):
            assert Baselines(backups['database'], backups['snapshots']).refresh()['state'] == 'current'

        def close(self):
            return day_close.main(['record', '--config', str(tmp_path / 'sueno.json')])

        def said(self):
            return json.loads(self.file.read_text())
    return Being()


def test_a_day_with_everything(being):
    being.slept(30 * MIN)
    being.exchanged(8 * MIN)
    being.copy()
    assert being.close() == 0
    said = being.said()
    assert (said['state'], said['sleep']['state'], said['we']['state'], said['backup']['state']) == (
        'closed', 'done', 'whole', 'verified')
    assert said['tribe'] == dict(state='no_automatic_step')  # it is said that nothing did it
    before = being.file.read_bytes()
    assert being.close() == 0 and being.file.read_bytes() == before  # the latest hour finds it closed


@pytest.mark.parametrize('ran, state', [
    (lambda at: (at - 9 * MIN, at - 8 * MIN, True), 'not_whole'),
    (lambda at: (at - 9 * MIN, at - 8 * MIN, False), 'failed'),
    (lambda at: (at - 500 * MIN, at - 499 * MIN, True), 'not_run'),
    (lambda at: (None, None, True), 'not_run')])
def test_an_exchange_that_failed_holds_no_backup_and_is_said(being, ran, state):
    being.exchanged(1000 * MIN)
    being.systemd['ran'] = ran(being.now)
    being.copy()
    assert being.close() == 0
    said = being.said()
    assert said['we']['state'] == state and said['sleep'] == dict(state='none_this_day', ended_at=None)
    if state == 'not_whole':
        assert said['we']['missing'] == ['laptop']


def test_without_a_copy_of_what_the_day_wrote_it_is_not_closed(being, monkeypatch, capsys):
    being.slept(30 * MIN)
    being.exchanged(8 * MIN)
    assert being.close() == 1 and not being.file.exists()  # no copy at all
    being.copy()
    being.lived()
    later = dt.datetime.now(UTC) + MIN
    being.systemd['ran'] = (later, later, True)
    monkeypatch.setenv('SUENO_NOW', (later + MIN).isoformat())
    assert being.close() == 1 and not being.file.exists()  # a copy from before the exchange ended
    assert 'before what this day wrote' in capsys.readouterr().err


def test_a_copy_from_before_is_enough_when_nothing_was_written_since(being, monkeypatch):
    being.exchanged(-5 * MIN)
    being.copy()
    later = dt.datetime.now(UTC) + MIN
    being.systemd['ran'] = (later, later, True)
    monkeypatch.setenv('SUENO_NOW', (later + MIN).isoformat())
    assert being.close() == 0


def test_a_failed_backup_does_not_close_the_day(being):
    being.copy()
    manifest = being.path / 'periodic/manifest.json'
    kept = json.loads(manifest.read_text())
    manifest.write_text(json.dumps(dict(kept, failure=dict(episode='e', reason_code='backup_capacity'))))
    assert being.close() == 1 and not being.file.exists()


def test_a_being_with_no_other_bodies(being):
    del being.config['day']['we_config']
    (being.path / 'sueno.json').write_text(json.dumps(being.config))
    being.copy()
    assert being.close() == 0 and being.said()['we'] == dict(state='no_other_bodies')


def day(hour, minute=0, of=30):
    return dt.datetime(2026, 12, of, hour, minute, tzinfo=UTC)


def test_it_is_asked_for_once_a_day_after_the_first_sleep_that_ends(tmp_path, monkeypatch):
    cfg = dict(day=dict(file=str(tmp_path / 'closed.json'), backup_config='/b'), outbox=str(tmp_path),
               watch=dict(state_dir=str(tmp_path)))
    started, clock = [], {}
    monkeypatch.setattr(sueno_watch, 'now', lambda: clock['at'])
    monkeypatch.setattr(day_close, 'now', lambda: clock['at'])
    monkeypatch.setattr(sueno_watch.subprocess, 'run', lambda command, check: started.append(command[-1]))

    def check(at, slept, dry_run=False, **more):
        clock['at'] = at
        kept = sueno_watch.read_json(tmp_path / 'watch.json', {})
        sueno_watch.write_json(tmp_path / 'watch.json', dict(kept, last_sleep_completed_at=slept.isoformat(), **more))
        sueno_watch.close_day(cfg, dry_run)
        return len(started)

    assert check(day(5, 55), day(5, 50, of=29)) == 0  # the sleep of another day
    assert check(day(6, 10), day(5, 50)) == 0         # one that ended before the day began
    assert check(day(12, 5), day(12), active='/wake.json') == 0  # another sleep is writing
    assert check(day(12, 6), day(12), dry_run=True, active=None) == 0
    (tmp_path / 'STOP').touch()
    assert check(day(12, 6), day(12)) == 1 and started == ['dmk-day-close.service']
    assert check(day(12, 11), day(12)) == 1           # asked for already, closed or not
    assert check(day(22, 30), day(22, 25)) == 1       # the second sleep of the day
    assert check(day(2, 30, of=31), day(2, 25, of=31)) == 1  # still the same day
    (tmp_path / 'closed.json').write_text(json.dumps(dict(day='2026-12-31')))
    assert check(day(10, of=31), day(9, of=31)) == 1  # it was closed by the timer
    (tmp_path / 'closed.json').unlink()
    assert check(day(10, 5, of=31), day(9, of=31)) == 2
    cfg.pop('day')
    assert check(day(10, of=28), day(9, of=28)) == 2  # not configured


def test_what_systemd_says_is_read(monkeypatch):
    def answer(text):
        monkeypatch.setattr(day_close.subprocess, 'run', lambda *a, **k: type('R', (), dict(stdout=text)))
        return day_close.ran('x.service')
    assert answer('ExecMainStartTimestamp=@1798700000\nExecMainExitTimestamp=@1798700060\nResult=success\n') == (
        dt.datetime.fromtimestamp(1798700000, UTC), dt.datetime.fromtimestamp(1798700060, UTC), True)
    assert answer('ExecMainStartTimestamp=\nExecMainExitTimestamp=\nResult=exit-code\n') == (None, None, False)


def test_the_units_keep_the_order():
    def unit(name):
        return (ROOT / 'templates/systemd' / name).read_text()
    service, timer = unit('dmk-day-close.service'), unit('dmk-day-close.timer')
    steps = {day_close.EXCHANGE, 'hmk-memory-worker.service'}
    for key in ('Wants', 'After'):
        assert set(re.search(f'^{key}=(.*)$', service, re.M)[1].split()) == steps
    assert 'Before=hmk-memory-worker.service' in unit(day_close.EXCHANGE)
    hour = re.search(r'^OnCalendar=\*-\*-\* (\d\d):00:00 UTC$', timer, re.M)[1]
    # From one close to the next there are more than the 12 hours that docs/day-close.md gives to the backup's interval.
    assert 24 - int(hour) + day_close.DAY_STARTS.total_seconds() / 3600 > 12
