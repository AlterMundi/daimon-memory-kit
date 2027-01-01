#!/usr/bin/env python3
"""The close of a being's day: after the sleep, the exchange with its other bodies, what the tribe
shares, the backup, and one file that says so.

  day_close.py run    --config sueno.json    the steps, one after another, and the file (dmk-day-close.service)
  day_close.py status --config sueno.json    the file as it is, and what was asked today

Only the silence watcher asks for it (`ask`), when the first sleep of the day ends or at the latest hour. The steps are the units
that already do them: each is started, waited for, and judged by what that run left written. It has no model and copies nothing.
Documented in docs/day-close.md.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
import sueno_watch  # noqa: E402
from sueno_watch import absolute_path, iso_time, now, read_json, write_json  # noqa: E402

SCHEMA = 'dmk.day-close/v1'
UNIT, EXCHANGE, WORKER = 'dmk-day-close.service', 'dmk-we-exchange.service', 'hmk-memory-worker.service'
# The numbers of the day, the same for every being. The hours are UTC.
DAY_STARTS = dt.timedelta(hours=6)  # the sleep of the dawn, 03:00 in Argentina, is of the day that begins
LATEST = dt.timedelta(hours=17)     # the first sleep of a day has mostly ended by then: of nine mornings, all of them
SLEEP_WAITED = dt.timedelta(hours=3)  # after the latest hour, for a sleep that does not end: a copy a day comes first
PIPELINE_SECONDS = 25 * 60  # for the turn: a run of the sleep pipeline lives 20 minutes at most, by its unit
STEP_SECONDS = 2.5 * 3600   # for a step: the exchange may take two hours, and says so by its own limit
KEPT = 14  # days of which it is kept how each asking went: what ended late is told by the next report of the day

# --- the day, and when it is asked for

def day_of(at):
    return (at.astimezone(dt.timezone.utc) - DAY_STARTS).date().isoformat()


def latest_of(day):
    return dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), dt.timezone.utc) + LATEST


def settings(cfg):
    """The `day` block of sueno.json, or None: then nothing of this runs."""
    day = cfg.get('day')
    if day is None:
        return None
    needed = {'file', 'worker_profile'}
    if not isinstance(day, dict) or not needed <= set(day) <= needed | {'we_config', 'tribe'}:
        raise ValueError('day takes file, worker_profile, we_config if it has other bodies, and tribe if it reads others')
    for key, value in day.items():
        if key != 'tribe':  # a wrong one turns off only its step (`tribe`)
            absolute_path(value, f'config day.{key}')
    return day


def closed(day):
    """The day that the file says is closed, or None."""
    return read_json(Path(day['file']), {}).get('day')


def asked_file(cfg):
    return Path(cfg['watch']['state_dir']) / 'day.json'


def every_day(cfg):
    kept = read_json(asked_file(cfg), {})
    return dict(kept.get('before', {}), **({kept['day']: kept['asked']} if 'day' in kept else {}))


def asked(cfg, today):
    """What was asked for in a day: {'sleep', 'latest' or 'by_hand': {asked_at, and how it went}}."""
    return every_day(cfg).get(today, {})


def note(cfg, today, trigger, **fields):
    """Keep how an asking went; with no fields it is taken back, so that it is asked again."""
    days = every_day(cfg)
    every = days.setdefault(today, {})
    every[trigger] = dict(every.get(trigger, {}), **fields)
    if not fields:
        del every[trigger]
    *before, last = sorted(days)[-KEPT:]
    write_json(asked_file(cfg), dict(day=last, asked=days[last], before={day: days[day] for day in before}))


def waits_its_turn(one, at):
    return (one.get('result') in (None, 'unknown') and 'began_at' not in one
            and at < iso_time(one['asked_at']) + dt.timedelta(seconds=PIPELINE_SECONDS + 60))


def outcomes(cfg, day):
    """How each asking of a day went: {trigger: {how, and what it kept}}. `how` is closed, not_closed, not_started, unknown
    (nobody knows whether it started), going, or cut: it began, or waited, and nobody runs it any more."""
    before, who = every_day(cfg), sueno_watch.whose_turn(cfg)
    after, at, found = asked(cfg, day), now(), {}  # one that ended between the two: how is in the second
    began = max((one['began_at'] for every in before.values() for one in every.values() if 'began_at' in one), default=None)
    for trigger, one in before.get(day, {}).items():
        ended = next((x for x in (one, after.get(trigger, {})) if x.get('result') not in (None, 'unknown')), None)
        if ended:
            one, how = ended, ended['result']
        elif 'began_at' in one:
            how = 'going' if who == sueno_watch.CLOSE and one['began_at'] == began else 'cut'
        else:
            how = 'going' if waits_its_turn(one, at) else one.get('result') or 'cut'
        found[trigger] = dict(one, how=how)
    file = read_json(Path(settings(cfg)['file']), {})  # written before it is kept here that it closed
    if file.get('day') == day:
        trigger = file.get('trigger', 'by_hand')
        found[trigger] = dict(found.get(trigger, {}), how='closed', **{
            k: file[k] for k in ('closed_at', 'we', 'tribe', 'backup') if k in file})
    return found


def sleep_now(cfg, state):
    """The record of the sleep that the watcher has as active, or None. One that ended may not be taken off there yet."""
    return read_json(Path(absolute_path(state['active'], 'state watch.json active')), {}) if state.get('active') else None


def waits(cfg, wake, at):
    """Whether a sleep in progress is waited for. Under STOP it writes nothing more, and one that does not end is waited for
    until SLEEP_WAITED after the latest hour."""
    return (wake is not None and wake.get('state') == 'sleeping' and not sueno_watch.stop_present(cfg)
            and at < latest_of(day_of(at)) + SLEEP_WAITED)


def reserved(cfg):
    """Whether a close was asked for and has not ended, so that no run of the sleep takes the turn before it. One that waits for
    the turn is given the time that it has for that; one that began has it for as long as it holds the turn."""
    at = now()
    # Read before the turn is: the close keeps that it began after it has the turn, so one of the two always says it.
    waited = any(waits_its_turn(one, at) for every in every_day(cfg).values() for one in every.values())
    return waited or sueno_watch.whose_turn(cfg) == sueno_watch.CLOSE


def due(cfg, state):
    """(the day, why) that has to be closed now, or None: its first sleep ended, or the latest hour came. Each reason asks
    once in a day, whatever came of it: what the first did not close is left to the second."""
    day, at = settings(cfg), now()
    if day is None:
        return None
    today, slept = day_of(at), sueno_watch.last_sleep(state)
    if closed(day) == today or waits(cfg, sleep_now(cfg, state), at):
        return None
    before = asked(cfg, today)
    if at >= latest_of(today):
        return None if 'latest' in before else (today, 'latest')
    return (today, 'sleep') if slept and day_of(slept) == today and 'sleep' not in before else None


def ask(cfg, state, dry_run=False):
    """What the watcher does at the end of each check. It is kept before the unit is started: one that was refused, or that
    nobody knows if it started, is not asked for again by the same reason."""
    found = due(cfg, state)
    if found is None or reserved(cfg):
        return None
    today, trigger = found
    said = dict(day=today, trigger=trigger, started=UNIT)
    if dry_run:
        return dict(said, dry_run=True)
    note(cfg, today, trigger, asked_at=now().isoformat())
    try:
        subprocess.run(['systemctl', '--user', 'start', '--no-block', UNIT], check=True, timeout=30, capture_output=True)
    except (OSError, subprocess.SubprocessError) as error:
        # Out of time, nobody knows whether it started; either way this reason does not ask again.
        note(cfg, today, trigger, result='unknown' if isinstance(error, subprocess.TimeoutExpired) else 'not_started')
        return dict(said, started=None, error=type(error).__name__)
    return said


# --- the steps

def step(unit):
    """Start a unit, wait for its end, and say whether systemd saw it end well. What it did is judged by what it left."""
    return subprocess.run(['systemctl', '--user', 'start', unit], capture_output=True, timeout=STEP_SECONDS).returncode == 0


def exchange(day):
    """What the exchange with the other bodies did now. Whatever goes wrong with it, or with reading it, holds nothing."""
    if 'we_config' not in day:
        return dict(state='no_other_bodies')
    began = now()
    try:
        well, ended = step(EXCHANGE), now()
        if not well:
            return dict(state='failed', ended_at=ended.isoformat())
        import we_exchange
        we = we_exchange.load(day['we_config'])
        kept = we_exchange.load_state(we)

        def now_(name, key):  # in this run: a try that was not whole keeps the good one of before
            at = kept['bodies'].get(name, {}).get(key)
            return at is not None and began <= iso_time(at) <= ended
        names = [name for name, body in we['bodies'].items() if not we_exchange.left(kept, body)]
        if not any(now_(name, 'tried_at') for name in names):  # a unit held by a condition also ends well
            return dict(state='not_run', ended_at=ended.isoformat())
        missing = [name for name in names if not (now_(name, 'tried_at') and now_(name, 'good_at'))]
        return dict(state='not_whole' if missing else 'whole', ended_at=ended.isoformat(), missing=missing)
    except Exception as error:  # noqa: BLE001 - said in the file, which is about the backup too
        return dict(state='unknown', ended_at=now().isoformat(), error=type(error).__name__)


def tribe_block(day):
    """(the block of who is read, or None; why it is not, when it is there and wrong)."""
    import tribe_reading
    try:
        tribe_reading.check(day['tribe'])
    except Exception as error:  # noqa: BLE001 - whatever it has, it is only this step's
        return None, said(error)
    return day['tribe'], None


def tribe(cfg, day, today):
    """What the others of the tribe published, read now by a process of its own, which is ended when its time is over, whatever
    it waits for: nothing of it holds the backup. What came is in its ledger (tribe_reading.py); here is only how it went."""
    if 'tribe' not in day:
        return dict(state='no_automatic_step')
    try:
        import tribe_reading
        import we_exchange
        block, wrong = tribe_block(day)
        if wrong:
            return dict(state='wrong', reason=wrong)
        given = dict(state_dir=cfg['watch']['state_dir'], tribe=block, day=today)
        return we_exchange.run_json([sys.executable, '-B', '-I', tribe_reading.__file__, 'read'],
                                    timeout=tribe_reading.READING_SECONDS, input=json.dumps(given).encode())
    except Exception as error:  # noqa: BLE001 - said in the file, which is about the backup too
        return dict(state='unknown', reason=said(error))


def backup(day):
    """The copy that has all that was written before this step, proved by what the worker's run left; or ValueError."""
    from periodic_backups import Baselines
    profile = json.loads(Path(day['worker_profile']).read_text())
    began = int(now().timestamp() * 1e6) * 1000
    step(WORKER)  # its unit can fail for another of its phases: the backup's own word is the one read
    status = json.loads((Path(profile['state_dir']) / 'worker-status.json').read_text())
    done = status.get('backup') or {}
    if status['updated_ns'] < began:
        raise ValueError('the backup did not run')
    if status.get('phase') is not None or done.get('state') != 'current':
        raise ValueError(f"the backup did not end well ({done.get('reason_code') or done.get('state') or 'nothing said'})")
    pool = Baselines(profile['database'], profile['snapshots'])
    kept = pool.read()
    if kept.get('attempt') or kept.get('failure'):
        raise ValueError('the backup has an attempt that did not end')
    newest = max((entry for entry in kept['entries'].values() if entry['state'] == 'ready'),
                 key=lambda entry: entry['created_ns'], default=None)
    if newest is None or newest['created_ns'] != done.get('last_verified_ns') or not Path(newest['path']).is_file():
        raise ValueError('the copy that the backup names is not there')
    # `created_ns` is from before the copy is taken. One from before this step serves only if the memory is known to be as it
    # was then.
    known = newest.get('source_fingerprint')
    if newest['created_ns'] < began and (known is None or known != pool.fingerprint()):
        raise ValueError('no copy was made, and the memory may have changed since the newest one')
    return dict(state='verified', name=Path(newest['path']).name, sha256=newest['sha256'], bytes=newest['bytes'],
                created_at=dt.datetime.fromtimestamp(newest['created_ns'] / 1e9, dt.timezone.utc).isoformat())


def keep_file(cfg, file):
    """Keep what the file says of its day with how the day's askings went, before the next day writes it over. The run that
    wrote it does; one that was cut there leaves it to the next."""
    trigger = file.get('trigger', 'by_hand')
    if file and 'closed_at' not in asked(cfg, file['day']).get(trigger, {}):
        note(cfg, file['day'], trigger, result='closed', closed_at=file['closed_at'], we=file['we'],
             tribe=file['tribe'], backup={k: file['backup'][k] for k in ('created_at', 'bytes')})


def run(cfg):
    day = settings(cfg)
    if day is None:
        raise ValueError('sueno.json has no day block')
    with sueno_watch.turn(cfg, sueno_watch.CLOSE, wait=PIPELINE_SECONDS) as mine:
        at = now()  # and everything is read after the wait: a sleep may have ended in it
        today, state = day_of(at), read_json(sueno_watch.state_path(cfg), {})
        before = asked(cfg, today)  # one that is not waited for any more is not this run, and how it went stays
        trigger = next((why for why in ('latest', 'sleep') if why in before and waits_its_turn(before[why], at)), 'by_hand')
        if not mine:  # without the turn there is no copy and no file
            reason = 'a run of the sleep did not leave the turn'
            note(cfg, today, trigger, result='not_closed', reason=reason)
            raise ValueError(reason)
        keep_file(cfg, read_json(Path(day['file']), {}))
        if closed(day) == today:
            return f'{today} was closed already'
        wake = sleep_now(cfg, state)
        if waits(cfg, wake, at):  # it began after this was asked for: it is asked again when that ends
            note(cfg, today, trigger)
            return 'a sleep is in progress; the day is closed after it'
        slept = sueno_watch.last_sleep(state)
        if trigger == 'by_hand':
            note(cfg, today, trigger)  # of several by hand, the last
        if wake and wake.get('state') == 'done':
            slept = iso_time(wake['ended_at'])
        here = slept is not None and day_of(slept) == today
        note(cfg, today, trigger, began_at=at.isoformat())
        shared = None
        try:
            we = exchange(day)
            note(cfg, today, trigger, we=we)  # before the backup, which can fail
            shared = tribe(cfg, day, today)
            copy = backup(day)
        except Exception as error:
            note(cfg, today, trigger, result='not_closed', reason=said(error), **(dict(tribe=shared) if shared else {}))
            raise
        ended = now().isoformat()
        write_json(Path(day['file']), dict(
            schema=SCHEMA, day=today, state='closed', trigger=trigger, closed_at=ended,
            sleep=dict(state='in_progress' if wake and wake.get('state') == 'sleeping' else 'done' if here else 'none_this_day',
                       ended_at=slept.isoformat() if slept else None),
            we=we, tribe=shared, backup=copy, **skills(cfg, today)))
        keep_file(cfg, read_json(Path(day['file']), {}))
        return f"{today} is closed ({trigger}): /we {we['state']}, backup {copy['created_at'][:16]}"


def skills(cfg, today):
    """What the day did with the skills is of the sleep (sleep_skills.py); here it is only said, and holds nothing."""
    try:
        import sleep_skills
        state = sleep_skills.at_close(cfg, today)
    except Exception as error:  # noqa: BLE001
        state = dict(state='unknown', reason=type(error).__name__)
    return dict(skills=state) if state else {}


def said(error):
    """What went wrong, with nothing that a memory or a private path could be in."""
    return str(error) if type(error) is ValueError else type(error).__name__


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('run', 'status'))
    p.add_argument('--config', required=True)
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = sueno_watch.load(a.config)
        if a.action == 'run':
            print(run(cfg))
        else:
            day = settings(cfg)
            print(json.dumps(day and dict(file=read_json(Path(day['file']), None), asked=read_json(asked_file(cfg), None))))
        return 0
    except Exception as error:  # noqa: BLE001 - said by its kind, and the unit fails
        print(f'day_close: not closed: {said(error)}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
