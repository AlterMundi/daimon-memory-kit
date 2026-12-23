#!/usr/bin/env python3
"""Sueño silence watcher: starts a sleep when the owner's human turns stop.

Sleep starts once there have been no human turns for 2 to 3 hours, never at a
clock hour. This script has no model. A short polling timer runs it; it reads
timestamps, decides, and when the condition holds it writes a wake record and
starts the sleep pipeline unit (harvest_sueno.py). It never sends anything to a
conversation itself. Documented in docs/sueno.md.

  sueno_watch.py check  --config sueno.json [--dry-run]   decide once; wake if the condition holds
  sueno_watch.py status --config sueno.json               last human turn, silence, state

Where a human turn is read from (only originals authored by watch.human_id count;
session originals, timer wakes, harvest calls and daimon traffic never do):
- each new-core entry's core.sqlite: `original` documents with author
  {kind: human, id: <human_id>}, at receipts.reception;
- the Gateway store: Telegram updates from <human_id> (not a bot), at the
  original-ingress capture time. A Telegram relay of the new-core entries
  receives its updates through this same table (status `journaled`).
Any source that cannot be read holds the decision: an unread source could hide
a human turn, so the watcher never wakes on a partial view.

Rules:
- wake when silence reaches watch.silence_hours (default 2.5, allowed 2 to 3);
- once per silence period: a period is named by the human turn that began it,
  and the watcher records the period it slept in;
- a STOP file in the pipeline's outbox holds the watcher: no wake is written,
  no canary is spent and no pipeline is started until a human removes it;
- interrupt: the pipeline checks human_since() immediately before each effect
  and ends the sleep there; its pending work resumes in the next silence period
  (with canary_once, an interrupted wake does not spend the canary);
- fallback (watch.fallback.enabled): with no silent window within after_hours
  (24) of the last completed sleep, wake at the next start of the local hour
  with the fewest human turns over histogram_days (14), provided no human turn
  arrived in the guard_minutes (30) before; at latest_hours (36), wake at the
  first moment no human turn is running;
- watch.canary_once: after one wake that is not interrupted the watcher never
  wakes again until the canary state is cleared by hand;
- --dry-run writes nothing: no wake record, no watcher state, no unit started.

The wake is attributed to this watcher (author: session/sueno-watch), never to a
human: no wake is presented as a human's request.
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ART = dt.timezone(dt.timedelta(hours=-3))  # the fallback's local hours (no daylight saving time)
UTC = dt.timezone.utc


class Unreadable(Exception):
    pass


def now():
    forced = os.environ.get('SUENO_NOW')  # rehearsal only: a fixed "now"
    return dt.datetime.fromisoformat(forced) if forced else dt.datetime.now(UTC)


def iso_time(text):
    """Gateway timestamps carry nanoseconds; keep microseconds."""
    text = re.sub(r'(\.\d{6})\d+', r'\1', text.replace('Z', '+00:00'))
    value = dt.datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class PathRejected(ValueError):
    """A path input that is not absolute: refused, never interpreted (exit 2)."""


def absolute_path(value, what):
    """The one path rule of the sleep component, the same as DMK session_harvest.absolute_path
    and the #142 launcher: a path is used only when it is a string starting with `/`. Relative
    paths, `.`, `~`, `~user` and empty values are refused before anything is read with them."""
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.startswith('/') or '\0' in value:
        raise PathRejected(f'{what} must be an absolute path; {value!r} is refused, not interpreted')
    return value


# Every path input of the sleep component (watcher and pipeline), each checked before first use.
PATH_INPUTS = ('cli --config', 'config runtime', 'config profile', 'config gateway_db', 'config flag_store',
               'config flag_cli', 'config outbox', 'config watch.state_dir', 'config watch.entries[]',
               'entry.json dir', 'state watch.json active')
CONFIG_PATHS = ('runtime', 'profile', 'gateway_db', 'flag_store', 'flag_cli', 'outbox')


def check_config_paths(cfg, keys):
    for key in keys:
        absolute_path(cfg.get(key), f'config {key}')
    watch = cfg.get('watch') or {}
    absolute_path(watch.get('state_dir'), 'config watch.state_dir')
    for entry in watch.get('entries') or []:
        absolute_path(entry, 'config watch.entries[]')


def load(path):
    cfg = json.loads(Path(absolute_path(path, 'cli --config')).read_text())
    check_config_paths(cfg, ('gateway_db', 'outbox'))
    watch = cfg['watch']
    hours = float(watch.get('silence_hours', 2.5))
    if not 2 <= hours <= 3:
        raise ValueError('watch.silence_hours must be between 2 and 3')
    watch['silence_hours'] = hours
    if type(watch.get('human_id')) is not int:
        raise ValueError('watch.human_id (int) is required')
    fb = watch.setdefault('fallback', {})
    fb.setdefault('enabled', False)
    fb.setdefault('after_hours', 24)
    fb.setdefault('latest_hours', 36)
    fb.setdefault('histogram_days', 14)
    fb.setdefault('guard_minutes', 30)
    return cfg


def open_ro(path):
    """Read a live SQLite store without writing beside it (DMK session_harvest.open_core_readonly)."""
    path = Path(absolute_path(str(path), 'store')).resolve()
    present = [path.with_name(path.name + s).exists() for s in ('-wal', '-shm')]
    if any(present) and not all(present):
        raise Unreadable(f'{path} has an incomplete WAL sidecar pair')
    uri = path.as_uri() + ('?mode=ro' if all(present) else '?mode=ro&immutable=1')
    return sqlite3.connect(uri, uri=True, timeout=5)


def core_events(entry_path, human, since_ms):
    """Human originals and running human turns in one new-core entry."""
    entry = json.loads(Path(absolute_path(entry_path, 'config watch.entries[]')).read_text())
    database = Path(absolute_path(entry.get('dir'), 'entry.json dir')) / 'core.sqlite'
    if not database.exists():
        raise Unreadable(f'{entry_path}: no core store')
    name = Path(entry_path).parent.name
    events, running = [], False
    with closing(open_ro(database)) as con:
        human_originals = set()
        for oid, conv, at in con.execute(
                """SELECT id, json_extract(body,'$.conversation'), json_extract(body,'$.receipts.reception')
                     FROM docs WHERE kind='original' AND json_extract(body,'$.author.kind')='human'
                      AND CAST(json_extract(body,'$.author.id') AS TEXT)=?""", (str(human),)):
            human_originals.add(oid)
            if isinstance(at, (int, float)) and at >= since_ms:
                events.append(dict(at=dt.datetime.fromtimestamp(at / 1000, UTC), source=f'core:{name}',
                                   id=oid, conversation=conv))
        for (originals,) in con.execute(
                """SELECT json_extract(body,'$.originals') FROM docs
                    WHERE kind='turn' AND json_extract(body,'$.state.state')='running'"""):
            if human_originals.intersection(json.loads(originals or '[]')):
                running = True
    return events, running


def gateway_events(path, human, since):
    events = []
    with closing(open_ro(path)) as con:
        rows = con.execute(
            """SELECT u.update_id, COALESCE(o.captured_at, u.updated_at), u.status,
                      COALESCE(json_extract(u.payload_json,'$.message.message_thread_id'),
                               json_extract(u.payload_json,'$.edited_message.message_thread_id'),
                               json_extract(u.payload_json,'$.callback_query.message.message_thread_id')),
                      COALESCE(json_extract(u.payload_json,'$.message.chat.id'),
                               json_extract(u.payload_json,'$.edited_message.chat.id'),
                               json_extract(u.payload_json,'$.callback_query.message.chat.id'))
                 FROM incoming_updates u
                 LEFT JOIN original_ingress_order o ON o.channel='telegram' AND o.event_id=CAST(u.update_id AS TEXT)
                WHERE COALESCE(json_extract(u.payload_json,'$.message.from.id'),
                               json_extract(u.payload_json,'$.edited_message.from.id'),
                               json_extract(u.payload_json,'$.callback_query.from.id'))=?
                  AND COALESCE(json_extract(u.payload_json,'$.message.from.is_bot'),
                               json_extract(u.payload_json,'$.edited_message.from.is_bot'),
                               json_extract(u.payload_json,'$.callback_query.from.is_bot'), 0) IN (0, 'false')
                  AND COALESCE(o.captured_at, u.updated_at) >= ?""",
            (human, since.isoformat())).fetchall()
        running = con.execute("SELECT EXISTS(SELECT 1 FROM turns WHERE status='running' AND from_user_id=?)",
                              (human,)).fetchone()[0]
    for update_id, at, status, thread, chat in rows:
        events.append(dict(at=iso_time(at), source='gateway' if status != 'journaled' else 'gateway:relayed',
                           id=f'tg:{update_id}', conversation=thread, chat=chat))
    return events, bool(running)


def human_turns(cfg, days):
    """Every human turn since `days` ago across all sources, and whether one is running now."""
    watch, since = cfg['watch'], now() - dt.timedelta(days=days)
    events, running, read = [], False, []
    for entry in watch['entries']:
        try:
            ev, run = core_events(entry, watch['human_id'], since.timestamp() * 1000)
        except PathRejected:
            raise  # refused, not an unreadable source
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, Unreadable) as error:
            raise Unreadable(f'{entry}: {type(error).__name__}: {error}')
        events += ev
        running |= run
        read.append(f'core:{Path(entry).parent.name}')
    try:
        ev, run = gateway_events(cfg['gateway_db'], watch['human_id'], since)
    except PathRejected:
        raise
    except (OSError, sqlite3.Error, ValueError) as error:
        raise Unreadable(f"gateway: {type(error).__name__}: {error}")
    events += ev
    running |= run
    read.append('gateway')
    return sorted(events, key=lambda e: e['at']), running, read


def topic_key(chat, thread):
    """A Topic as the Gateway names it: (chat, thread), a message outside any thread being thread 0."""
    return (str(chat), str(thread or 0))


def topic_coverage(cfg, covered, arrived, hours=24):
    """One line for the night report: of the Topics with a human turn in the last `hours` (and not
    after now), from how many something has arrived, and which. `covered` maps each conversation the
    harvest names ("<chat>:<thread>") to its name, and `arrived` each one with an accepted answer to
    the latest one's date: being named is not being learned from, so the named Topics that never
    answered are listed apart. Derived from the stores the watcher already
    reads (the watched core entries and the Gateway store), each opened read-only and closed at once
    (an open reader delays the store's checkpoint). It is a statement, never a gate: anything that
    goes wrong while building it makes it say unknown, and the night goes on."""
    try:
        until = now()
        events, _, read = human_turns(cfg, hours / 24)
        events = [event for event in events if event['at'] <= until]
        with closing(open_ro(cfg['gateway_db'])) as con:
            rows = (con.execute('SELECT chat_id, thread_id, session_title FROM sessions').fetchall()
                    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()
                    else [])
        titles = {topic_key(chat, thread): str(title) if isinstance(title, str) else None
                  for chat, thread, title in rows}
        def key(event):
            if event['source'].startswith('core:'):  # "<chat>:<thread>"
                chat, _, thread = str(event['conversation']).partition(':')
                return topic_key(chat, thread)
            return topic_key(event.get('chat'), event['conversation'])
        names = {topic_key(*(conversation.partition(':')[::2])): name for conversation, name in covered.items()}
        active = {key(event) for event in events}
        for event in events:  # a core's own Topic is named by its entry when the Gateway has no title
            if event['source'].startswith('core:') and not titles.get(key(event)):
                titles[key(event)] = event['source'][5:].removeprefix('daimon-')
        dates = {topic_key(*(conversation.partition(':')[::2])): date for conversation, date in arrived.items()}
        have = sorted(f'{names[t]} {dates[t]}' for t in active if t in names and t in dates)
        silent = sorted(names[t] for t in active if t in names and t not in dates)
        lack = sorted(titles.get(t) or ('General' if t[1] == '0' else f'thread {t[1]}')
                      for t in active if t not in names)
        line = (f'Coverage: {len(have)} of {len(active)} Topics with human turns in the last {hours:g} h have '
                'an accepted harvest answer')
        if have:
            line += f" (latest: {', '.join(have)})"
        if silent:
            line += f"; named by the harvest, nothing arrived yet: {', '.join(silent)}"
        if lack:
            line += f"; no path: {', '.join(lack)}"
        return line + f". Read: {', '.join(read)}."
    except Exception as error:  # noqa: BLE001 - a report line never stops the night
        return f'Coverage: unknown, a source could not be read ({type(error).__name__}).'


def human_since(cfg, after):
    """The first human turn after `after` (an aware datetime), or None. Used at every safe point."""
    days = max(1.0, (now() - after).total_seconds() / 86400 + 1)
    events, _, _ = human_turns(cfg, days)
    later = [e for e in events if e['at'] > after]
    return public(later[0]) if later else None


def public(event):
    return dict(event, at=event['at'].isoformat())


def state_path(cfg):
    return Path(cfg['watch']['state_dir']) / 'watch.json'


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def active_wake(cfg):
    """The wake record of the sleep in progress, or None."""
    state = read_json(state_path(cfg), {})
    if state.get('active') is None:
        return None, None
    path = Path(absolute_path(state['active'], 'state watch.json active'))
    return path, read_json(path, None)


def stop_file(cfg):
    return Path(cfg['outbox']) / 'STOP'


def stop_present(cfg):
    return stop_file(cfg).exists()


def quiet_hour(events, at, days):
    """The Argentina hours with the fewest human turns over the last `days`, and their counts."""
    start = at - dt.timedelta(days=days)
    counts = [0] * 24
    for e in events:
        if e['at'] >= start:
            counts[e['at'].astimezone(ART).hour] += 1
    fewest = min(counts)
    return [h for h in range(24) if counts[h] == fewest], counts


def check(cfg, dry_run):
    watch, at = cfg['watch'], now()
    state = read_json(state_path(cfg), {'created_at': at.isoformat()})
    state.setdefault('created_at', at.isoformat())
    wake_path, wake = active_wake(cfg)
    if wake is not None and wake['state'] in ('done', 'interrupted', 'stopped'):
        if dry_run:
            return report('would end the sleep', wake=str(wake_path), outcome=wake['state'])
        state.update(active=None, slept_period=wake['period'],
                     **({'last_sleep_completed_at': wake.get('ended_at') or at.isoformat()}
                        if wake['state'] == 'done' else {}))
        if wake['state'] == 'interrupted' and state.get('canary_woken') == wake['id']:
            # The work it carried is kept; the next authorized silence finishes it.
            state.pop('canary_woken')
        write_json(state_path(cfg), state)
        return report('sleep ended', wake=str(wake_path), outcome=wake['state'])
    if stop_present(cfg):  # before a wake is spent or a pipeline started: STOP holds everything
        return report('hold: STOP is present; remove it after review', stop=str(stop_file(cfg)),
                      wake=str(wake_path) if wake else None)
    if wake is not None:
        return start_pipeline(cfg, dry_run, 'sleep in progress', wake_path)
    if watch.get('canary_once') and state.get('canary_woken'):
        return report('canary already woken once; clear canary_woken by hand to allow another wake')
    try:
        days = max(2, int(watch['fallback']['histogram_days']))
        events, running, read = human_turns(cfg, days)
    except Unreadable as error:
        return report('hold: a source is unreadable, so silence is unknown', error=str(error))
    if not events:
        return report(f'hold: no human turn in {days} days; the silence has no start')
    last = events[-1]
    period = f"{last['source']}:{last['id']}"
    silence = (at - last['at']).total_seconds() / 3600
    base = dict(last_human_turn=public(last), silence_hours=round(silence, 3), sources=read)
    if state.get('slept_period') == period:
        return report('already slept in this silence period', **base)
    if silence >= watch['silence_hours']:
        return wake_up(cfg, state, dry_run, 'silence', period, base)
    fb = watch['fallback']
    if fb['enabled']:
        since = iso_time(state.get('last_sleep_completed_at') or state['created_at'])
        waited = (at - since).total_seconds() / 3600
        if waited >= fb['latest_hours'] and not running:
            return wake_up(cfg, state, dry_run, 'fallback-latest', period,
                           dict(base, hours_since_last_sleep=round(waited, 2)))
        if waited >= fb['after_hours']:
            hours, counts = quiet_hour(events, at, fb['histogram_days'])
            guard = at - dt.timedelta(minutes=fb['guard_minutes'])
            hour = at.astimezone(ART).hour
            if hour in hours and last['at'] < guard and not running:
                return wake_up(cfg, state, dry_run, 'fallback-quiet-hour', period,
                               dict(base, hours_since_last_sleep=round(waited, 2), quiet_hour_art=hour,
                                    histogram_art=counts))
    return report('awake: silence below threshold', threshold_hours=watch['silence_hours'], **base)


def wake_up(cfg, state, dry_run, trigger, period, evidence):
    at = now()
    wake_id = 'w-' + at.strftime('%Y%m%dT%H%M%SZ')
    path = Path(cfg['watch']['state_dir']) / 'wakes' / f'{wake_id}.json'
    record = dict(id=wake_id, trigger=trigger, at=at.isoformat(), period=period,
                  threshold_hours=cfg['watch']['silence_hours'], state='sleeping',
                  author=dict(kind='session', name='sueno-watch',
                              note='woken by the silence watcher, not by a human request'),
                  requests=[], **evidence)
    if dry_run:  # a dry run writes nothing: no wake record, no active sleep, the canary not spent
        return report(f'would wake ({trigger})', would_write=str(path), record=record,
                      would_run=['systemctl', '--user', 'start', '--no-block',
                                 cfg['watch'].get('pipeline_unit', 'dmk-harvest-sueno.service')])
    write_json(path, record)
    state.update(active=str(path))
    if cfg['watch'].get('canary_once'):
        state['canary_woken'] = wake_id
    write_json(state_path(cfg), state)
    return start_pipeline(cfg, dry_run, f'woke ({trigger})', path)


def start_pipeline(cfg, dry_run, what, wake_path):
    unit = cfg['watch'].get('pipeline_unit', 'dmk-harvest-sueno.service')
    command = ['systemctl', '--user', 'start', '--no-block', unit]
    if dry_run:
        return report(what, wake=str(wake_path), would_run=command)
    subprocess.run(command, check=True)
    return report(what, wake=str(wake_path), started=unit)


def report(state, **fields):
    print(json.dumps(dict(at=now().isoformat(), state=state, **fields), ensure_ascii=False, default=str))
    return state


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('check', 'status'))
    p.add_argument('--config', required=True)
    p.add_argument('--dry-run', action='store_true', help='never start the pipeline unit')
    a = p.parse_args()
    os.umask(0o077)
    try:
        cfg = load(a.config)
        return run(cfg, a)
    except PathRejected as refused:
        print(f'sueno_watch: {refused}', file=sys.stderr)
        return 2


def run(cfg, a):
    if a.action == 'check':
        check(cfg, a.dry_run)
    else:
        try:
            events, running, read = human_turns(cfg, 2)
            last = public(events[-1]) if events else None
        except Unreadable as error:
            last, running, read = dict(error=str(error)), None, []
        _, wake = active_wake(cfg)
        report('status', last_human_turn=last, human_turn_running=running, sources=read,
               watch=read_json(state_path(cfg), {}), active_wake=wake)


if __name__ == '__main__':
    sys.exit(main())
