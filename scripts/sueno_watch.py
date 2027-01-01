#!/usr/bin/env python3
"""Sueño silence watcher: starts a sleep when the owner's human turns stop.

Sleep starts once there have been no human turns for 2 to 3 hours, never at a
clock hour. This script has no model. A short polling timer runs it; it reads
timestamps, decides, and when the condition holds it writes a wake record and
starts the sleep pipeline unit (harvest_sueno.py). It never sends anything to a
conversation itself. Documented in docs/sueno.md.

  sueno_watch.py check  --config sueno.json [--dry-run]   decide once; wake if the condition holds
  sueno_watch.py status --config sueno.json               last human turn, silence, state
  sueno_watch.py rules                                    how this release reads sueno.json, for who has to know before it writes there

Where a human turn is read from (only originals authored by watch.human_id count;
session originals, timer wakes, harvest calls and daimon traffic never do):
- each new-core entry's core.sqlite: `original` documents with author
  {kind: human, id: <human_id>}, at receipts.reception;
- the Gateway store: Telegram updates from <human_id> (not a bot), at the
  original-ingress capture time. A Telegram relay of the new-core entries
  receives its updates through this same table (status `journaled`).
Any source that cannot be read holds the decision: an unread source could hide
a human turn, so the watcher never wakes on a partial view. Every check reads them all,
also while STOP or a sleep in progress holds it, and a source that stays unreadable for
UNREAD_TOLD_AFTER is told through the capture worker's alerts (`tell`), until a
check reads it. So is a person's turn that waits NO_SLEEP_TOLD_AFTER with no sleep ended
after it: that sleeps stopped happening is what no sleep can tell. A silent being has no
such turn, and tells nothing.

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
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

UTC = dt.timezone.utc


RULES = {'asleep': 'woke-by-turn/v1'}  # one that is in `asleep` woke only by a turn in its core since then (`turn_since`)
UNREAD_TOLD_AFTER = dt.timedelta(hours=1)  # a lock or a restart is over long before
NO_SLEEP_TOLD_AFTER = dt.timedelta(days=3)  # one number of the kit, the same for every being


class Unreadable(Exception):
    pass


class NoCoreStore(Unreadable):
    pass


class IncompleteWalPair(Unreadable):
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
    cfg['_config_path'] = str(path)  # for the orders that name it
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


def local_hour(cfg):
    """The hour of a moment where the being's person was, by its harvest profile: nothing else says it."""
    import local_time
    hours = local_time.hours(json.loads(Path(cfg['profile']).read_text())) if cfg.get('profile') else None
    return lambda at: at.astimezone(local_time.zone_at(at, hours)).hour


def open_ro(path):
    """Read a live SQLite store without writing beside it (DMK session_harvest.open_core_readonly)."""
    path = Path(absolute_path(str(path), 'store')).resolve()
    present = [path.with_name(path.name + s).exists() for s in ('-wal', '-shm')]
    if any(present) and not all(present):
        raise IncompleteWalPair(f'{path} has an incomplete WAL sidecar pair')
    uri = path.as_uri() + ('?mode=ro' if all(present) else '?mode=ro&immutable=1')
    return sqlite3.connect(uri, uri=True, timeout=5)


def core_events(entry_path, human, since_ms):
    """Human originals and running human turns in one new-core entry."""
    entry = json.loads(Path(absolute_path(entry_path, 'config watch.entries[]')).read_text())
    database = Path(absolute_path(entry.get('dir'), 'entry.json dir')) / 'core.sqlite'
    if not database.exists():
        raise NoCoreStore(f'{entry_path}: no core store')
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


def read_sources(cfg, since):
    """Each source in turn, from that moment, as it is read: (its key, its name, (events, running), None), or with None and
    the error when it cannot be. Whatever a source raises, it was not read; only a refused path goes up."""
    watch = cfg['watch']
    sources = [(entry, f'core:{Path(entry).parent.name}',
                lambda entry=entry: core_events(entry, watch['human_id'], since.timestamp() * 1000))
               for entry in watch['entries']]
    sources.append(('gateway', 'gateway', lambda: gateway_events(cfg['gateway_db'], watch['human_id'], since)))
    for key, name, read in sources:
        try:
            found, error = read(), None
        except PathRejected:
            raise  # refused, not an unreadable source
        except Exception as raised:  # noqa: BLE001 - kept with its source, and it holds the decision
            found, error = None, raised
        yield key, name, found, error


def joined(sources):
    """What the sources say together; Unreadable at the first that could not be read."""
    events, running, read = [], False, []
    for key, name, found, error in sources:
        if error is not None:
            raise Unreadable(f'{key}: {type(error).__name__}: {error}')
        events += found[0]
        running |= found[1]
        read.append(name)
    return sorted(events, key=lambda e: e['at']), running, read


def human_turns(cfg, days):
    """Every human turn since `days` ago across all sources, and whether one is running now."""
    return joined(read_sources(cfg, now() - dt.timedelta(days=days)))


def last_sleep(state):
    """When the last sleep that did its whole work ended (an interrupted or a stopped one is none), or None."""
    at = state.get('last_sleep_completed_at')
    return iso_time(at) if at else None


def first_waiting(state, sources):
    """When the first turn was written that no sleep ended after, or None. Before the first sleep that ends, it is the oldest
    one that the watcher sees: nobody here knows who learned from it. All the sources are needed to say that nobody
    writes, and not to say that somebody waits: while one cannot be read, what was seen (`waiting_since`) still waits, and so
    does what the others have."""
    slept, seen = last_sleep(state), state.get('waiting_since')
    turns = [event['at'] for *_, found, error in sources if error is None for event in found[0]]
    if seen and any(error is not None for *_, error in sources):
        turns.append(iso_time(seen))
    return min((at for at in turns if not slept or at > slept), default=None)


def reads_since(cfg, state, at):
    """From when a check reads: the days it always looks at, and as far back as the last sleep. Before the first one that
    ends, as far as the harvest can ask and as the oldest turn already seen (`waiting_since`): that moment is fixed, so no
    turn is lost because time passes."""
    starts = [at - dt.timedelta(days=max(2, int(cfg['watch']['fallback']['histogram_days'])))]
    slept, seen = last_sleep(state), state.get('waiting_since')
    if slept:
        starts.append(slept)  # what it has seen waiting is of after that
    else:
        with contextlib.suppress(*NO_PROFILE):
            starts.append(at - lookback(cfg)[0])
        if seen:
            starts.append(iso_time(seen))
    return min(starts) - dt.timedelta(seconds=1)  # a store may keep that moment rounded


# What reading the harvest's profile may raise; nobody knows then how long a turn can still be asked about.
NO_PROFILE = (OSError, ValueError, KeyError, TypeError, AttributeError)


def lookback(cfg):
    """(how long the harvest can still ask about a turn, how long before its end it is told): the harvest's own."""
    if str(Path(__file__).resolve().parent) not in sys.path:  # -I drops the script directory
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import session_harvest
    profile = json.loads(Path(absolute_path(cfg.get('profile'), 'config profile')).read_text())
    return dt.timedelta(days=session_harvest.lookback_days(profile)), session_harvest.edge_notice(profile)


def no_sleep(cfg, state, at):
    """The notice of a person's turn that no sleep ended after, since too long; None when there is none. It is told at
    NO_SLEEP_TOLD_AFTER, or before if by then the turn is about to leave what the harvest can ask, which no sleep says then
    either. Under STOP a being may want no sleep, and only the second counts. Once told it stays until a sleep ends after that
    turn, whatever is done with STOP or cannot be read."""
    slept, told = last_sleep(state), state.get('no_sleep')
    if told and slept and iso_time(told['since']) <= slept:
        told = None  # it was of a turn that a sleep ended after: a later one waits as any other
    first = iso_time(state['waiting_since']) if state.get('waiting_since') else None
    if first is None:
        return None
    if not told:
        try:
            reach, notice = lookback(cfg)
            after = reach - notice if stop_present(cfg) else min(NO_SLEEP_TOLD_AFTER, reach - notice)
        except NO_PROFILE:
            after = NO_SLEEP_TOLD_AFTER
        if at - first < after:
            return None
    return dict(state='no_sleep', request=str(uuid.uuid5(uuid.NAMESPACE_URL, f"sueno-watch:no-sleep:{cfg['watch']['state_dir']}")),
                count=0, since=first.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'))


def tell(cfg, state, sources, at):
    """Keep since when each source cannot be read, and make the alerts say exactly those that have been
    so for UNREAD_TOLD_AFTER, and `no_sleep`. The outbox is opened only when that changes. `told_unread` is what it
    was last known to say: None from before it is written until it is confirmed, so a check that was cut, or
    an outbox that failed, is tried again by the next one. Returns the check's fields about it."""
    before, unread, notices = state.get('unread', {}), {}, []
    for place, (key, name, _, error) in enumerate(sources, 1):
        if error is None:
            continue
        since = before.get(key, at.isoformat())
        unread[key] = since
        if at - iso_time(since) >= UNREAD_TOLD_AFTER:
            safe = re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', name)
            notices.append(dict(
                state='unread', request=str(uuid.uuid5(uuid.NAMESPACE_URL, f'sueno-watch:{key}')), count=0,
                since=iso_time(since).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
                source=name if safe else f'watch.entries:{place}',
                error=getattr(error, 'sqlite_errorname', None) or type(error).__name__))
    state['no_sleep'] = no_sleep(cfg, state, at)
    if state['no_sleep']:
        notices.append(state['no_sleep'])
    changed = state.get('told_unread', []) != notices
    if not changed and unread == before:
        return {}
    state.update(unread=unread, **({'told_unread': None} if changed else {}))
    write_json(state_path(cfg), state)
    if not changed:
        return {}
    try:
        if not cfg.get('alerts_worker_profile'):
            raise ValueError('sueno.json names no alerts_worker_profile')
        if str(Path(__file__).resolve().parent) not in sys.path:  # -I drops the script directory
            sys.path.insert(0, str(Path(__file__).resolve().parent))
        from provider_status import tell_worker
        tell_worker(cfg['alerts_worker_profile'], f"sueno-watch:{Path(cfg['watch']['state_dir']).resolve()}", notices)
    except Exception as error:  # noqa: BLE001 - said here, and the check goes on
        return dict(notices=f'could not be told ({type(error).__name__}: {error})')
    state['told_unread'] = notices
    write_json(state_path(cfg), state)
    return dict(notices=f'{len(notices)} open')


def topic_key(chat, thread):
    """A Topic as the Gateway names it: (chat, thread), a message outside any thread being thread 0."""
    return (str(chat), str(thread or 0))


def moved_at(said):
    """The moment that `asleep` keeps of one conversation. ValueError: it is none."""
    try:
        if type(said) not in (int, float) or not said > 0:
            raise ValueError
        return dt.datetime.fromtimestamp(said, UTC)
    except (ValueError, OverflowError, OSError):  # a date that no calendar has, too
        raise ValueError('asleep is {"<chat>:<thread>": epoch seconds}') from None


def moved_asleep(cfg):
    """{"<chat>:<thread>": when} of `asleep` in sueno.json: the conversations that moved to the new core with nobody writing
    to them. The key stays once one wakes: `turn_since` says it each time, and nothing else does."""
    said = cfg.get('asleep', {})
    if not isinstance(said, dict) or not all(re.fullmatch(r'-?\d+:\d+', key) for key in said):
        raise ValueError('asleep is {"<chat>:<thread>": epoch seconds}')
    return {key: moved_at(at) for key, at in said.items()}


def turn_since(entry_path, conversation, moment):
    """Whether one that moved asleep woke: its core has a turn of it that began since, whoever or whatever it came from, and
    however it ended. One that was never committed (`preparing`, `withdrawn`) reached nobody. It is read each time and kept
    nowhere; that the harvest's profile names it says nothing. Whatever it raises, nobody knows whether it woke."""
    path = Path(absolute_path(entry_path, 'entry'))
    entry = json.loads((path if path.name == 'entry.json' else path / 'entry.json').read_text())
    if entry['conversation']['id'] != conversation:
        raise ValueError('the entry is of another conversation')
    with closing(open_ro(Path(absolute_path(entry.get('dir'), 'entry.json dir')) / 'core.sqlite')) as con:
        began = [at for at, in con.execute(
            "SELECT json_extract(body, '$.started_at') FROM docs WHERE kind='turn' AND json_extract(body, '$.conversation')=? "
            "AND COALESCE(json_extract(body, '$.state.state'), '') NOT IN ('preparing', 'withdrawn')", (conversation,))]
    if not all(type(at) in (int, float) for at in began):
        raise ValueError('a turn does not say when it began')
    return any(at >= moment.timestamp() * 1000 for at in began)


def who_woke(cfg, entries):
    """{conversation: True, False, or why nobody can tell} of each one in `asleep` whose core is known: `entries`
    ({conversation: its entry}, of the harvest's profile), or the watcher's own."""
    asleep, known = moved_asleep(cfg), dict(entries)
    for path in cfg['watch']['entries'] if asleep.keys() - known.keys() else []:
        try:
            known.setdefault(json.loads(Path(path).read_text())['conversation']['id'], path)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # it names nobody: the watch says by itself what it cannot read
    said = {}
    for key in asleep.keys() & known.keys():
        try:
            said[key] = turn_since(known[key], key, asleep[key])
        except Exception as error:  # noqa: BLE001 - it is neither asleep nor awake, and the others go on
            said[key] = f'{type(error).__name__}: {error}'
    return said


def topic_coverage(cfg, covered, arrived, hours=24, asleep=(), woke=()):
    """One line for the night report: of the Topics with a human turn in the last `hours` (and not
    after now), from how many something has arrived, and which. `covered` maps each conversation the
    harvest names ("<chat>:<thread>") to its name, and `arrived` each one with an accepted answer to
    the latest one's date: being named is not being learned from, so the named Topics that never
    answered are listed apart. So are those of `asleep` that no turn came to since they moved, whether the harvest names them
    or not, and those of which nobody can tell (`woke`, of `who_woke`). Derived from the stores the watcher already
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
        # Being asleep excuses a silence, never a turn: one that woke and that the profile does not name has no path. Of one
        # whose core nobody names, only what its person wrote since it moved can say it.
        moved = {topic_key(*(conversation.partition(':')[::2])): at for conversation, at in dict(asleep).items()}
        wrote = {key(event) for event in events if key(event) in moved and event['at'] >= moved[key(event)]}
        said = {**{t: t in wrote for t in moved}, **{topic_key(*(c.partition(':')[::2])): was for c, was in dict(woke).items()}}
        resting, unsure = ({t for t, was in said.items() if test(was)} for test in (lambda was: was is False, lambda was: isinstance(was, str)))
        names = {t: name for t, name in names.items() if t not in resting | unsure}
        for event in events:  # a core's own Topic is named by its entry when the Gateway has no title
            if event['source'].startswith('core:') and not titles.get(key(event)):
                titles[key(event)] = event['source'][5:].removeprefix('daimon-')
        dates = {topic_key(*(conversation.partition(':')[::2])): date for conversation, date in arrived.items()}
        have = sorted(f'{names[t]} {dates[t]}' for t in active if t in names and t in dates)
        silent = sorted(names[t] for t in active if t in names and t not in dates)
        lack = sorted(titles.get(t) or ('General' if t[1] == '0' else f'thread {t[1]}')
                      for t in active if t not in names and t not in resting | unsure)
        # One that a commission or a result woke has no human turn to be counted by.
        for path in cfg['watch']['entries'] if any(was is True for was in dict(woke).values()) else []:
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):  # only a name
                t = topic_key(*(json.loads(Path(path).read_text())['conversation']['id'].partition(':')[::2]))
                titles[t] = titles.get(t) or Path(path).parent.name.removeprefix('daimon-')
        out = {topic_key(*(c.partition(':')[::2])) for c in cfg.get('not_harvested') or {}}
        alone = sorted(titles.get(t) or f'thread {t[1]}' for t, was in said.items() if was is True and t not in names.keys() | active | out)
        quiet, unknown = (sorted(titles.get(t) or f'thread {t[1]}' for t in active & these) for these in (resting, unsure))
        line = (f'Coverage: {len(have)} of {len(active)} Topics with human turns in the last {hours:g} h have '
                'an accepted harvest answer')
        if have:
            line += f" (latest: {', '.join(have)})"
        if silent:
            line += f"; named by the harvest, nothing arrived yet: {', '.join(silent)}"
        if quiet:
            line += f"; moved asleep, not asked: {', '.join(quiet)}"
        if unknown:
            line += f"; not asked, nobody can tell whether they woke: {', '.join(unknown)}"
        if lack:
            line += f"; no path: {', '.join(lack)}"
        if alone:
            line += f"; woke with no human turn in those hours, and nobody enrolled them: {', '.join(alone)}"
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


def quiet_hour(events, at, days, local):
    """The hours of the person (`local_hour`) with the fewest human turns over the last `days`, and their counts."""
    start = at - dt.timedelta(days=days)
    counts = [0] * 24
    for e in events:
        if e['at'] >= start:
            counts[local(e['at'])] += 1
    fewest = min(counts)
    return [h for h in range(24) if counts[h] == fewest], counts


def check(cfg, dry_run, close_asked=False):
    watch, at = cfg['watch'], now()
    state = read_json(state_path(cfg), {})
    if 'created_at' not in state:  # kept from the first check: it says since when a sleep could have ended
        state['created_at'] = at.isoformat()
        if not dry_run:
            write_json(state_path(cfg), state)
    wake_path, wake = active_wake(cfg)
    ended = wake is not None and wake['state'] in ('done', 'interrupted', 'stopped')
    if ended and dry_run:
        return report('would end the sleep', wake=str(wake_path), outcome=wake['state'])
    if ended:  # before anything is told: what this sleep did is no longer waiting
        state.update(active=None, slept_period=wake['period'],
                     **({'last_sleep_completed_at': wake.get('ended_at') or at.isoformat()}
                        if wake['state'] == 'done' else {}))
        if wake['state'] == 'interrupted' and state.get('canary_woken') == wake['id']:
            # The work it carried is kept; the next authorized silence finishes it.
            state.pop('canary_woken')
        write_json(state_path(cfg), state)
    # Read before anything can hold the check: what keeps a sleep from ending is told as well.
    start = reads_since(cfg, state, at)
    sources, days = list(read_sources(cfg, start)), (at - start).days
    first = first_waiting(state, sources)
    waiting = first.isoformat() if first else None
    if not dry_run and waiting != state.get('waiting_since'):
        state['waiting_since'] = waiting
        write_json(state_path(cfg), state)
    told = {} if dry_run else tell(cfg, state, sources, at)
    if ended:
        return report('sleep ended', wake=str(wake_path), outcome=wake['state'], **told)
    if stop_present(cfg):  # before a wake is spent or a pipeline started: STOP holds everything
        return report('hold: STOP is present; remove it after review', stop=str(stop_file(cfg)),
                      wake=str(wake_path) if wake else None, **told)
    if close_asked or close_reserved(cfg):
        return report('hold: the day is being closed', wake=str(wake_path) if wake else None, **told)
    if wake is not None:
        return start_pipeline(cfg, dry_run, 'sleep in progress', wake_path, **told)
    if watch.get('canary_once') and state.get('canary_woken'):
        return report('canary already woken once; clear canary_woken by hand to allow another wake', **told)
    try:
        events, running, read = joined(sources)
    except Unreadable as error:
        return report('hold: a source is unreadable, so silence is unknown', error=str(error), **told)
    if not events:
        return report(f'hold: no human turn in {days} days; the silence has no start', **told)
    last = events[-1]
    period = f"{last['source']}:{last['id']}"
    silence = (at - last['at']).total_seconds() / 3600
    base = dict(last_human_turn=public(last), silence_hours=round(silence, 3), sources=read, **told)
    if state.get('slept_period') == period:
        return report('already slept in this silence period', **base)
    if silence >= watch['silence_hours']:
        return wake_up(cfg, state, dry_run, 'silence', period, base)
    fb = watch['fallback']
    if fb['enabled']:
        waited = (at - (last_sleep(state) or iso_time(state['created_at']))).total_seconds() / 3600
        if waited >= fb['latest_hours'] and not running:
            return wake_up(cfg, state, dry_run, 'fallback-latest', period,
                           dict(base, hours_since_last_sleep=round(waited, 2)))
        if waited >= fb['after_hours']:
            local = local_hour(cfg)
            hours, counts = quiet_hour(events, at, fb['histogram_days'], local)
            guard = at - dt.timedelta(minutes=fb['guard_minutes'])
            hour = local(at)
            if hour in hours and last['at'] < guard and not running:
                return wake_up(cfg, state, dry_run, 'fallback-quiet-hour', period,
                               dict(base, hours_since_last_sleep=round(waited, 2), quiet_hour=hour,
                                    histogram=counts))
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


def start_pipeline(cfg, dry_run, what, wake_path, **fields):
    unit = cfg['watch'].get('pipeline_unit', 'dmk-harvest-sueno.service')
    command = ['systemctl', '--user', 'start', '--no-block', unit]
    if dry_run:
        return report(what, wake=str(wake_path), would_run=command, **fields)
    subprocess.run(command, check=True)
    return report(what, wake=str(wake_path), started=unit, **fields)


SLEEP, CLOSE = 'sleep', 'close'


@contextlib.contextmanager
def turn(cfg, who, wait=5):
    """The one turn to write that a run of the sleep pipeline and the close of the day share, held for as long as that run
    lives. True for who has it; False when the other did not leave it in `wait` seconds. A sleep with no run holds nothing."""
    path = Path(cfg['watch']['state_dir']) / 'turn.lock'
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    limit = time.monotonic() + wait
    with open(path, 'a+') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= limit:
                    yield False
                    return
                time.sleep(min(1, max(0, limit - time.monotonic())))
        lock.truncate(0)
        lock.write(who)
        lock.flush()
        yield True


def whose_turn(cfg):
    """SLEEP or CLOSE while one of them runs, or None. It writes nothing, not even the lock's file."""
    try:
        with open(Path(cfg['watch']['state_dir']) / 'turn.lock') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return lock.read() or None
    except FileNotFoundError:
        pass
    return None


def close_reserved(cfg):
    """Whether the close of the day was asked for and has not ended: no sleep starts or goes on until then."""
    if cfg.get('day') is None:
        return False
    try:
        return day_close().reserved(cfg)
    except Exception:  # noqa: BLE001 - what is wrong with it is told by `close_day`, and holds no sleep
        return False


def day_close():
    if str(Path(__file__).resolve().parent) not in sys.path:  # -I drops the script directory
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import day_close
    return day_close


def close_day(cfg, dry_run):
    """Ask for the close of the day (docs/day-close.md) when it is due, and say whether it was. Nothing that goes wrong with
    it is of the sleep."""
    if cfg.get('day') is None:
        return False
    try:
        asked = day_close().ask(cfg, read_json(state_path(cfg), {}), dry_run)
    except Exception as error:  # noqa: BLE001
        report('the close of the day could not be asked for', error=type(error).__name__)
        return False
    if asked:
        report('the day is asked to be closed', **asked)
    return bool(asked and asked['started'])


def report_day(cfg, dry_run):
    """Send the one report of the day (docs/daily-report.md) when it is due. Nothing that goes wrong with it is of the sleep."""
    if cfg.get('report') is None:
        return
    try:
        day_close()  # the place of the scripts, for -I
        import daily_report
        sent = daily_report.send_due(cfg, dry_run)
    except Exception as error:  # noqa: BLE001
        report('the report of the day could not be sent', error=str(error) if type(error) is ValueError else type(error).__name__)
        return
    if sent:
        report('the report of the day', **sent)


def report(state, **fields):
    print(json.dumps(dict(at=now().isoformat(), state=state, **fields), ensure_ascii=False, default=str))
    return state


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('action', choices=('check', 'status', 'rules'))
    p.add_argument('--config')
    p.add_argument('--dry-run', action='store_true', help='never start the pipeline unit')
    a = p.parse_args()
    if a.action == 'rules':
        print(json.dumps(RULES))
        return 0
    if a.config is None:
        p.error('--config is required')
    os.umask(0o077)
    try:
        cfg = load(a.config)
        return run(cfg, a)
    except PathRejected as refused:
        print(f'sueno_watch: {refused}', file=sys.stderr)
        return 2


def run(cfg, a):
    if a.action == 'check':
        asked = close_day(cfg, a.dry_run)  # first: what goes wrong with a sleep keeps no due close from being asked
        try:
            check(cfg, a.dry_run, close_asked=asked)
        finally:
            if not asked:  # a sleep that this check saw ending
                close_day(cfg, a.dry_run)
            report_day(cfg, a.dry_run)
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
