#!/usr/bin/env python3
"""The close of a being's day: what the sleep wrote, the exchange with its other bodies, the backup, and one file that says so.

  day_close.py record --config sueno.json    after the steps ran: write the file, or say why the day is not closed (exit 1)
  day_close.py status --config sueno.json    the file as it is

The steps are the units that already do them. dmk-day-close.service pulls them in and waits for each in its order, and then
runs `record`. It has no model and copies nothing. Two things start that unit: the silence watcher, when the first sleep of the
day ends (`due`), and its own timer, at the latest hour. Documented in docs/day-close.md.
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
UNIT, EXCHANGE = 'dmk-day-close.service', 'dmk-we-exchange.service'
DAY_STARTS = dt.timedelta(hours=6)  # UTC. One number of the kit: a sleep that ends before is of the day before
RAN_WITHIN = dt.timedelta(hours=3)  # the exchange may take two hours; one that ended before that is not of this run


def day_of(at):
    return (at.astimezone(dt.timezone.utc) - DAY_STARTS).date().isoformat()


def settings(cfg):
    """The `day` block of sueno.json, or None: then nothing of this runs."""
    day = cfg.get('day')
    if day is None:
        return None
    if not isinstance(day, dict) or not {'file', 'backup_config'} <= set(day) <= {'file', 'backup_config', 'we_config'}:
        raise ValueError('day takes file, backup_config and, if it has other bodies, we_config')
    for key, value in day.items():
        absolute_path(value, f'config day.{key}')
    return day


def closed(day):
    """The day that the file says is closed, or None."""
    return read_json(Path(day['file']), {}).get('day')


def due(cfg, state):
    """The day that has to be closed now because its first sleep ended, or None. It is asked for once in a day: if that
    did not close it, the timer does at the latest hour."""
    day, slept, today = settings(cfg), sueno_watch.last_sleep(state), day_of(now())
    if day is None or state.get('active') or slept is None or day_of(slept) != today:
        return None
    return None if today in (state.get('day_asked'), closed(day)) else today


def ran(unit):
    """(when the last run of a unit began, when it ended, whether it ended well); None in what it does not have."""
    shown = subprocess.run(['systemctl', '--user', 'show', unit, '--timestamp=unix', '-p',
                            'ExecMainStartTimestamp,ExecMainExitTimestamp,Result'],
                           capture_output=True, text=True, timeout=10, check=True).stdout
    values = dict(line.split('=', 1) for line in shown.splitlines() if '=' in line)
    began, ended = (dt.datetime.fromtimestamp(int(text[1:]), dt.timezone.utc) if text.startswith('@') else None
                    for text in (values.get('ExecMainStartTimestamp', ''), values.get('ExecMainExitTimestamp', '')))
    return began, ended, values.get('Result') == 'success'


def exchange(day, at):
    """What the exchange with the other bodies did in this run, and when it ended."""
    if 'we_config' not in day:
        return dict(state='no_other_bodies'), None
    began, ended, well = ran(EXCHANGE)
    if not began or not ended or ended < began or at - ended > RAN_WITHIN:
        return dict(state='not_run'), None
    import we_exchange
    we = we_exchange.load(day['we_config'])
    kept = we_exchange.load_state(we)
    missing = [name for name, body in we['bodies'].items() if not we_exchange.left(kept, body)
               and iso_time(kept['bodies'].get(name, {}).get('good_at', '1970-01-01T00:00:00+00:00')) < began]
    return dict(state='failed' if not well else 'not_whole' if missing else 'whole', ended_at=ended.isoformat(),
                missing=missing), ended


def backup(day, after):
    """The newest verified copy, if it has what was written until `after`; otherwise ValueError."""
    from periodic_backups import Baselines
    profile = json.loads(Path(day['backup_config']).read_text())
    pool = Baselines(profile['database'], profile['snapshots'])
    if pool.status()['state'] == 'failed':
        raise ValueError('the backup failed')
    ready = [entry for entry in pool.read()['entries'].values() if entry['state'] == 'ready']
    if not ready:
        raise ValueError('there is no verified backup')
    newest = max(ready, key=lambda entry: entry['created_ns'])
    made = dt.datetime.fromtimestamp(newest['created_ns'] / 1e9, dt.timezone.utc)
    unchanged = newest.get('source_fingerprint') is not None and newest['source_fingerprint'] == pool.fingerprint()
    if after and made < after and not unchanged:
        raise ValueError(f'the newest backup is of {made:%Y-%m-%d %H:%M} UTC, before what this day wrote')
    return dict(state='verified', name=Path(newest['path']).name, sha256=newest['sha256'], bytes=newest['bytes'],
                created_at=made.isoformat())


def record(cfg):
    day, at = settings(cfg), now()
    if day is None:
        raise ValueError('sueno.json has no day block')
    today = day_of(at)
    if closed(day) == today:
        return f'{today} was closed already'
    slept = sueno_watch.last_sleep(read_json(sueno_watch.state_path(cfg), {}))
    here = slept is not None and day_of(slept) == today
    we, ended = exchange(day, at)
    copy = backup(day, max((moment for moment in (slept, ended) if moment), default=None))
    write_json(Path(day['file']), dict(
        schema=SCHEMA, day=today, state='closed', closed_at=at.isoformat(),
        sleep=dict(state='done' if here else 'none_this_day', ended_at=slept.isoformat() if slept else None),
        we=we, tribe=dict(state='no_automatic_step'), backup=copy))
    return f"{today} is closed: sleep {'done' if here else 'none'}, /we {we['state']}, backup {copy['created_at'][:16]}"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('record', 'status'))
    p.add_argument('--config', required=True)
    a = p.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = sueno_watch.load(a.config)
        print(record(cfg) if a.action == 'record' else json.dumps(read_json(Path((settings(cfg) or {})['file']), None)))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"day_close: not closed: {error if type(error) is ValueError else type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
